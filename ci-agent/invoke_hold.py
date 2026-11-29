"""Keep the UI harness lease while a harness invocation may still be running (feature-53 part 2).

The rules are in invoke_hold_spec.json. In short:
- before each invoke_harness, the lease's expiresAt is extended to the invocation's start + the harness timeout + skew,
  and qa_agent.py reads the lease back to confirm it before invoking (no confirmation, no invoke);
- every renewal keeps expiresAt >= that hold, so a later beat can't shorten it;
- release deletes the lease only when every invocation's stream ended normally (StreamEnd); otherwise the renewer is
  stopped and the lease lapses at the hold. A force-cancel or a lost runner can't shorten a hold set before the
  invocation started.
"""
import json
import math
import os
import threading
import time

from harness_lock import SPEC as LOCK_SPEC, HarnessLock, fmt, parse, valid_lease

SPEC = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "invoke_hold_spec.json"),
                      encoding="utf-8"))
TERMINAL = frozenset(SPEC["terminalStopReasons"])


class HoldNotConfirmed(Exception):
    """The lease could not be shown to cover the invocation; the harness must not be invoked."""


def hold_for(start: float) -> float:
    """The latest time an invocation started at `start` can still be running, rounded UP to a whole second: the
    lease stores whole seconds (harness_lock_spec.json timeFormat), and a fractional hold would never read back as
    covered."""
    return float(math.ceil(start + SPEC["harnessTimeoutSeconds"] + SPEC["skewSeconds"]))


class StreamEnd:
    """Watches one invocation's stream and says whether it ended normally (spec endRule)."""
    def __init__(self):
        self.last_stop, self.meta_after, self.tainted, self.error = None, False, False, None
        self.error_event = None  # an event whose key names an exception, at any point in the stream
        self._kinds = []  # [code, count]: what the stream carried, never its content

    def _note(self, code: str) -> None:
        if self._kinds and self._kinds[-1][0] == code:
            self._kinds[-1][1] += 1
        else:
            self._kinds.append([code, 1])

    def kinds(self) -> str:
        """The event kinds seen, run-length coded as in the spec's evidence ("S bs bd*5 be P:end_turn M")."""
        return " ".join(c if n == 1 else f"{c}*{n}" for c, n in self._kinds)

    def feed(self, event) -> None:
        if not isinstance(event, dict):
            self._note("?")
            if self.last_stop is not None:
                self.tainted = True
            return
        codes = {"messageStart": "S", "contentBlockStart": "bs", "contentBlockDelta": "bd", "contentBlockStop": "be",
                 "metadata": "M", "hookEvent": "H"}
        key = next(iter(event), "")
        stop = (event.get("messageStop") or {}).get("stopReason") if "messageStop" in event else None
        self._note(f"P:{stop}" if "messageStop" in event else codes.get(key, f"[{str(key)[:24]}]"))
        if any(str(k).endswith("Exception") for k in event):
            self.error_event = str(next(k for k in event if str(k).endswith("Exception")))[:40]
        if "messageStop" in event:
            self.last_stop = (event["messageStop"] or {}).get("stopReason")
            self.meta_after, self.tainted = False, False
        elif "metadata" in event:
            if self.last_stop is not None:
                self.meta_after = True
        elif "hookEvent" in event:
            pass  # an after_invocation hookEvent may follow the terminal messageStop
        elif self.last_stop is not None:
            self.tainted = True  # the model kept going after that stop, or something unexpected followed it

    def fail(self, error: Exception) -> None:
        self.error = error

    def result(self) -> dict:
        if self.error is not None:
            why = f"stream error ({type(self.error).__name__})"
        elif self.error_event is not None:
            why = f"error event in the stream ({self.error_event})"
        elif self.last_stop is None:
            why = "no messageStop"
        elif self.tainted:
            why = f"events after messageStop({self.last_stop})"
        elif self.last_stop not in TERMINAL:
            why = f"last messageStop is {self.last_stop!r}, not a terminal stop"
        elif not self.meta_after:
            why = f"no metadata after messageStop({self.last_stop})"
        else:
            return {"ended": True, "stopReason": self.last_stop, "why": "ended", "kinds": self.kinds()}
        return {"ended": False, "stopReason": self.last_stop, "why": why, "kinds": self.kinds()}


def write_marker(path: str, run_id: str, ends: list) -> dict:
    """{runId, ended, invocations, reasons}, written atomically. No invocation at all counts as ended."""
    marker = {"runId": run_id, "ended": all(e["ended"] for e in ends), "invocations": len(ends),
              "reasons": [e["why"] for e in ends]}
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(marker, f)
    os.replace(tmp, path)
    return marker


def read_marker(path: str, run_id: str):
    """(ended, why). Missing, unreadable or another run's marker -> (False, why): fail safe."""
    try:
        with open(path, encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError) as e:
        return False, f"no readable end marker ({type(e).__name__})"
    if not isinstance(m, dict) or m.get("runId") != run_id:
        return False, "the end marker is another run's"
    if m.get("ended") is not True:
        return False, "an invocation did not end normally: " + "; ".join(str(r) for r in m.get("reasons") or [])
    return True, f"all {m.get('invocations')} invocation(s) ended normally"


def hold_path(state_path: str) -> str:
    return f"{state_path}.hold"


def request_hold(state_path: str, until: float) -> None:
    """Ask the workflow's renewer to extend the lease to `until` (it re-reads this every second)."""
    cur = read_hold(state_path) or 0.0
    tmp = f"{hold_path(state_path)}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({SPEC["holdField"]: fmt(max(cur, until))}, f)
    os.replace(tmp, hold_path(state_path))


def hold_state(state_path: str):
    """("absent", None) when no hold was ever asked for; ("set", until); ("unreadable", None) when the file exists but
    can't be read. Only "absent" may mean "no invocation": a broken file is treated as a hold (review finding 5)."""
    if not os.path.exists(hold_path(state_path)):
        return "absent", None
    until = read_hold(state_path)
    return ("set", until) if until is not None else ("unreadable", None)


def read_hold(state_path: str):
    try:
        with open(hold_path(state_path), encoding="utf-8") as f:
            return parse(json.load(f)[SPEC["holdField"]])
    except (OSError, ValueError, KeyError, TypeError):
        return None


class HoldingLock(HarnessLock):
    """A HarnessLock whose every write keeps expiresAt >= hold_until, and names the hold in the lease. Its renewals
    are serialised: qa_agent.py's own-lock mode extends from the main thread while the heartbeat thread renews, and two
    writes on one ETag would make the second a 412 (lost)."""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.hold_until = 0.0
        self._mu = threading.RLock()

    def renew(self) -> bool:
        with self._mu:
            return super().renew()

    def extend_to(self, until: float) -> bool:
        """Raise the hold to `until` (never lower it) and write the lease now."""
        with self._mu:
            self.hold_until = max(self.hold_until, until)
            return self.renew()

    def _lease(self, acquired_at: float, now: float) -> bytes:
        exp = max(now + LOCK_SPEC["ttlSeconds"], self.hold_until)
        body = {"owner": self.owner, "runId": self.run_id, "acquiredAt": fmt(acquired_at), "expiresAt": fmt(exp)}
        if self.hold_until > now:
            body[SPEC["holdField"]] = fmt(self.hold_until)
        return json.dumps(body).encode()


def holding_from_state(s3, bucket: str, state: dict, hold_until: float = 0.0, clock=time.time, sleep=time.sleep,
                       owner: str = ""):
    """The renewer's HoldingLock for the lease the state file describes. `owner` is written into the lease (the state
    file doesn't carry it: its fields are harness_lock.py's, which ships in the broker's Lambda)."""
    lk = HoldingLock(s3, bucket, owner, state["runId"], clock=clock, sleep=sleep)
    lk.etag, lk.lost = state["etag"], bool(state["lost"])
    lk.acquired_at, lk.last_renewed_at = parse(state["acquiredAt"]), parse(state["lastRenewedAt"])
    lk.hold_until = hold_until or 0.0
    return lk


def lease_covers(s3, bucket: str, run_id: str, until: float):
    """(ok, why): the S3 lease is this run's and its expiresAt >= until."""
    try:
        lease = valid_lease(s3.get_object(Bucket=bucket, Key=LOCK_SPEC["key"])["Body"].read())
    except Exception as e:  # noqa: BLE001
        return False, f"lease unreadable ({type(e).__name__})"
    if lease is None:
        return False, "no lease"
    if lease["runId"] != run_id:
        return False, f"the lease is run {lease['runId']}'s"
    if parse(lease["expiresAt"]) < until:
        return False, f"the lease expires at {lease['expiresAt']}, before {fmt(until)}"
    return True, f"the lease covers until {lease['expiresAt']}"


def confirm_hold(s3, bucket: str, run_id: str, until: float, clock=time.time, sleep=time.sleep) -> str:
    """Wait (bounded) until the S3 lease covers `until`; HoldNotConfirmed if it doesn't in time."""
    deadline = clock() + SPEC["ackWaitSeconds"]
    while True:
        ok, why = lease_covers(s3, bucket, run_id, until)
        if ok:
            return why
        if clock() >= deadline:
            raise HoldNotConfirmed(f"{why} after {SPEC['ackWaitSeconds']} s")
        sleep(SPEC["ackPollSeconds"])


def busy_message(holder) -> str:
    """What a waiting run says about a lease another run still holds (review condition 4)."""
    if not holder:
        return "the UI harness is busy (the lease could not be read)"
    who = f"run {holder.get('runId')} ({holder.get('owner')})"
    if holder.get(SPEC["holdField"]):
        return (f"lease held until {holder.get('expiresAt')} by {who}, kept for a harness invocation that may still be "
                f"running")
    return f"lease held until {holder.get('expiresAt')} by {who}"


class InvokeGuard:
    """qa_agent.py's side of the hold. before() runs ahead of every invoke_harness: it asks for the hold (through the
    renewer's hold file when the workflow holds the lease, or on its own HoldingLock) and confirms it in S3, raising
    HoldNotConfirmed otherwise. record() keeps how each invocation's stream ended, for the end marker."""
    def __init__(self, s3, bucket: str, run_id: str, state_path: str = "", lock=None, clock=time.time,
                 sleep=time.sleep):
        self.s3, self.bucket, self.run_id, self.state_path, self.lock = s3, bucket, run_id, state_path, lock
        self.clock, self.sleep = clock, sleep
        self.ends = []

    def before(self) -> str:
        until = hold_for(self.clock())
        if self.state_path:
            request_hold(self.state_path, until)
        else:
            try:
                self.lock.extend_to(until)
            except Exception as e:  # noqa: BLE001 — confirm_hold below decides; it reads S3, not this write
                print(f"— hold write failed ({type(e).__name__}); confirming from S3", flush=True)
            if self.lock.is_lost():  # S3 said the lease is someone else's: no wait can change that
                raise HoldNotConfirmed("the lease is lost")
        return confirm_hold(self.s3, self.bucket, self.run_id, until, clock=self.clock, sleep=self.sleep)

    def start(self) -> int:
        """Record an invocation as started and not ended, BEFORE calling invoke_harness. finish() replaces it. A cancel
        (SIGINT -> KeyboardInterrupt) skips every `except Exception`, so the placeholder is what the marker then says
        (review finding 1)."""
        self.ends.append({"ended": False, "stopReason": None, "kinds": "",
                          "why": "started; its end was never seen (interrupted)"})
        return len(self.ends) - 1

    def finish(self, slot: int, end: dict) -> None:
        self.ends[slot] = end

    def record(self, end: dict) -> None:
        self.ends.append(end)

    def ended(self) -> bool:
        return all(e["ended"] for e in self.ends)

    def hold_until(self):
        """The hold this run asked for, or None if it never invoked."""
        if self.state_path:
            return read_hold(self.state_path)
        return (self.lock.hold_until or None) if self.lock is not None else None


def may_release(hold_until, marker_ok: bool, now: float):
    """(release?, why) for a run's closing step. Release when every invocation ended normally, or when none was ever
    asked for (no hold: before() writes the hold ahead of every invoke, so no hold means no invoke), or once the hold
    has passed (the harness has timed the invocation out by then). Otherwise keep the lease to lapse at the hold."""
    if hold_until is None:
        return True, "no harness invocation was asked for"
    if marker_ok:
        return True, "every harness invocation ended normally"
    if now >= hold_until:
        return True, f"the hold ({fmt(hold_until)}) has passed"
    return False, f"a harness invocation may still be running; the lease lapses at {fmt(hold_until)}"
