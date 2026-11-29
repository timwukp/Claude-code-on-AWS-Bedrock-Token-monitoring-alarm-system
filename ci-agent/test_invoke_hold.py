"""Stdlib-only tests for invoke_hold.py (run: python3 -m unittest test_invoke_hold). The rules are in
invoke_hold_spec.json; the lease fakes come from test_harness_lock."""
import io
import json
import os
import tempfile
import unittest

import invoke_hold as ih
from harness_lock import SPEC as LOCK_SPEC, HarnessLock, fmt, parse, valid_lease
from test_harness_lock import Clock, FakeS3Lease

# The event-kind sequence of a REAL 166-event harness stream (a different project, captured 2026-08, before hooks),
# runs of text deltas compressed as bd*N. S messageStart, bs/bd/be content block start/delta/stop,
# P:<reason> messageStop, M metadata. Today's live event-kind log is the authority; this is the shape we had.
REAL_SEQ = "S bs bd*5 be P:tool_use M S bs bd*2 be P:tool_result S bs bd be bs bd be P:tool_use M S bs bd be bs bd be P:tool_result S bs bd be bs bd be P:tool_use M S bs bd be bs bd be P:tool_result S bs bd be bs bd be P:tool_use M S bs bd be bs bd be P:tool_result S bd*95 be P:end_turn M"


def expand(seq: str):
    """Kind codes -> botocore-shaped event dicts (content elided)."""
    out = []
    for tok in seq.split():
        k, _, n = tok.partition("*")
        for _ in range(int(n or 1)):
            if k == "S":
                out.append({"messageStart": {"role": "assistant"}})
            elif k.startswith("P:"):
                out.append({"messageStop": {"stopReason": k[2:]}})
            elif k == "M":
                out.append({"metadata": {"usage": {}}})
            elif k == "bs":
                out.append({"contentBlockStart": {"contentBlockIndex": 0, "start": {"toolUse": {"name": "t"}}}})
            elif k == "bd":
                out.append({"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "x"}}})
            elif k == "be":
                out.append({"contentBlockStop": {"contentBlockIndex": 0}})
            elif k == "H":
                out.append({"hookEvent": {"name": "qa_tool_guard", "type": "after_invocation"}})
    return out


def end_of(events, error=None):
    se = ih.StreamEnd()
    for e in events:
        se.feed(e)
    if error:
        se.fail(error)
    return se.result()


class SpecTest(unittest.TestCase):
    def test_the_spec(self):
        self.assertEqual((ih.SPEC["spec"], ih.SPEC["version"]), ("harness-invoke-hold", 1))
        self.assertEqual(set(ih.SPEC["terminalStopReasons"]), {"end_turn", "max_tokens", "stop_sequence", "hook_stopped"})
        self.assertNotIn("tool_use", ih.TERMINAL)
        self.assertNotIn("tool_result", ih.TERMINAL)

    def test_the_hold_covers_the_harness_timeout(self):
        # The Harness DESIRED timeoutSeconds is 3600 (tighten_harness_config.py); the hold must never be shorter.
        self.assertGreaterEqual(ih.SPEC["harnessTimeoutSeconds"], 3600)
        self.assertIn("tighten_harness_config.py", ih.SPEC["harnessTimeoutSource"])
        self.assertEqual(ih.hold_for(1000.0), 1000.0 + ih.SPEC["harnessTimeoutSeconds"] + ih.SPEC["skewSeconds"])
        self.assertEqual(ih.hold_for(1000.4), 1001.0 + ih.SPEC["harnessTimeoutSeconds"] + ih.SPEC["skewSeconds"])
        self.assertLess(ih.SPEC["ackWaitSeconds"], ih.SPEC["skewSeconds"])  # the confirm wait fits inside the skew
        self.assertGreater(ih.SPEC["harnessTimeoutSeconds"], LOCK_SPEC["ttlSeconds"])  # why a plain renewal isn't enough


class StreamEndTest(unittest.TestCase):
    def test_the_real_stream_ended_normally(self):
        r = end_of(expand(REAL_SEQ))
        self.assertEqual((r["ended"], r["stopReason"]), (True, "end_turn"))

    def test_the_kind_log_is_the_sequence_and_carries_no_content(self):
        self.assertEqual(end_of(expand(REAL_SEQ))["kinds"], REAL_SEQ)
        se = ih.StreamEnd()
        se.feed({"contentBlockDelta": {"delta": {"text": "hunter2-secret"}}})
        se.feed({"weirdEvent": {"x": "hunter2-secret"}})
        self.assertNotIn("hunter2", se.result()["kinds"])
        self.assertEqual(se.result()["kinds"], "bd [weirdEvent]")

    def test_every_cut_of_the_real_stream_before_its_end_is_not_ended(self):
        ev = expand(REAL_SEQ)
        self.assertEqual(sum(1 for i in range(1, len(ev)) if end_of(ev[:i])["ended"]), 0)

    def test_cut_right_after_tool_use_and_its_metadata(self):
        r = end_of(expand("S bs bd be P:tool_use M"))
        self.assertFalse(r["ended"])
        self.assertIn("tool_use", r["why"])

    def test_cut_after_a_tool_result(self):
        self.assertFalse(end_of(expand("S bs bd be P:tool_use M S bs bd be P:tool_result"))["ended"])

    def test_terminal_reasons_end_and_others_do_not(self):
        for reason in ih.TERMINAL:
            self.assertTrue(end_of(expand(f"S bd P:{reason} M"))["ended"], reason)
        for reason in ("tool_use", "tool_result", "something_new", "None"):
            self.assertFalse(end_of(expand(f"S bd P:{reason} M"))["ended"], reason)

    def test_no_metadata_after_the_terminal_stop(self):
        self.assertFalse(end_of(expand("S bd P:end_turn"))["ended"])

    def test_the_model_going_on_after_the_stop(self):
        self.assertFalse(end_of(expand("S bd P:end_turn M S bd"))["ended"])
        self.assertFalse(end_of(expand("S bd P:end_turn M bd"))["ended"])

    def test_an_after_invocation_hook_event_may_follow(self):
        self.assertTrue(end_of(expand("S bd P:end_turn M H"))["ended"])
        self.assertTrue(end_of(expand("S bd P:end_turn H M"))["ended"])

    def test_anything_unexpected_after_the_end_taints_it(self):
        # Review finding 2: only metadata and hookEvent may follow the terminal stop.
        for tail in ([{"internalServerException": {"message": "x"}}], [{}], ["junk"], [None]):
            self.assertFalse(end_of(expand("S bd P:end_turn M") + tail)["ended"], tail)

    def test_an_exception_event_earlier_in_the_stream_is_never_ended(self):
        ev = expand("S bd") + [{"modelStreamErrorException": {"message": "x"}}] + expand("S bd P:end_turn M")
        r = end_of(ev)
        self.assertFalse(r["ended"])
        self.assertIn("modelStreamErrorException", r["why"])

    def test_a_stream_error_is_never_ended(self):
        r = end_of(expand(REAL_SEQ), error=TimeoutError("read timed out"))
        self.assertFalse(r["ended"])
        self.assertIn("TimeoutError", r["why"])

    def test_no_message_stop_at_all(self):
        self.assertFalse(end_of(expand("S bs bd be"))["ended"])
        self.assertFalse(end_of([])["ended"])


class MarkerTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "ended.json")

    def test_all_ended(self):
        m = ih.write_marker(self.path, "run-1", [{"ended": True, "why": "ended"}, {"ended": True, "why": "ended"}])
        self.assertEqual((m["ended"], m["invocations"]), (True, 2))
        self.assertEqual(ih.read_marker(self.path, "run-1")[0], True)

    def test_one_not_ended(self):
        ih.write_marker(self.path, "run-1", [{"ended": True, "why": "ended"}, {"ended": False, "why": "no messageStop"}])
        ok, why = ih.read_marker(self.path, "run-1")
        self.assertFalse(ok)
        self.assertIn("no messageStop", why)

    def test_no_invocation_counts_as_ended(self):
        ih.write_marker(self.path, "run-1", [])
        self.assertTrue(ih.read_marker(self.path, "run-1")[0])

    def test_missing_unreadable_or_another_runs_marker_is_not_ended(self):
        self.assertFalse(ih.read_marker(self.path, "run-1")[0])
        with open(self.path, "w") as f:
            f.write("{")
        self.assertFalse(ih.read_marker(self.path, "run-1")[0])
        ih.write_marker(self.path, "run-2", [])
        ok, why = ih.read_marker(self.path, "run-1")
        self.assertFalse(ok)
        self.assertIn("another run", why)


class HoldFileStateTest(unittest.TestCase):
    def test_absent_unreadable_and_present_are_three_answers(self):
        # Review finding 5: a corrupt hold file must not read as "no invocation was asked for".
        state = os.path.join(tempfile.mkdtemp(), "lease.json")
        self.assertEqual(ih.hold_state(state), ("absent", None))
        with open(ih.hold_path(state), "w") as f:
            f.write("{")
        self.assertEqual(ih.hold_state(state)[0], "unreadable")
        ih.request_hold(state, 2000.0)
        self.assertEqual(ih.hold_state(state), ("set", 2000.0))


class HoldFileTest(unittest.TestCase):
    def test_a_request_only_ever_raises_the_hold(self):
        state = os.path.join(tempfile.mkdtemp(), "lease.json")
        self.assertIsNone(ih.read_hold(state))
        ih.request_hold(state, 2000.0)
        ih.request_hold(state, 1500.0)
        self.assertEqual(ih.read_hold(state), 2000.0)
        ih.request_hold(state, 2600.0)
        self.assertEqual(ih.read_hold(state), 2600.0)


class HoldingLockTest(unittest.TestCase):
    def setUp(self):
        self.s3, self.clock = FakeS3Lease(), Clock()

    def lock(self):
        return ih.HoldingLock(self.s3, "bucket", "ci:1", "run-1", clock=self.clock, sleep=self.clock.sleep)

    def test_without_a_hold_it_is_a_plain_lease(self):
        lk = self.lock(); lk.acquire(0)
        lease = self.s3.lease()
        self.assertNotIn(ih.SPEC["holdField"], lease)
        self.assertEqual(parse(lease["expiresAt"]), self.clock.t + LOCK_SPEC["ttlSeconds"])
        self.assertIsNotNone(valid_lease(json.dumps(lease)))

    def test_renewals_never_shorten_a_hold(self):
        lk = self.lock(); lk.acquire(0)
        lk.hold_until = ih.hold_for(self.clock.t)
        self.assertTrue(lk.renew())
        for _ in range(5):
            self.clock.t += LOCK_SPEC["renewEverySeconds"]
            self.assertTrue(lk.renew())
            self.assertGreaterEqual(parse(self.s3.lease()["expiresAt"]), lk.hold_until)
        self.assertEqual(self.s3.lease()[ih.SPEC["holdField"]], fmt(lk.hold_until))
        self.assertIsNotNone(valid_lease(json.dumps(self.s3.lease())))  # the deployed broker still reads it

    def test_a_later_shorter_extension_never_lowers_the_hold(self):
        # The admin pass's invocation starts after the viewer's; a retry's hold can come from an earlier clock read.
        lk = self.lock(); lk.acquire(0)
        far, near = ih.hold_for(self.clock.t + 600), ih.hold_for(self.clock.t)
        self.assertTrue(lk.extend_to(far))
        self.assertTrue(lk.extend_to(near))
        self.assertEqual((lk.hold_until, parse(self.s3.lease()["expiresAt"])), (far, far))

    def test_holding_from_state(self):
        lk = self.lock(); lk.acquire(0)
        st = {"runId": "run-1", "etag": lk.etag, "acquiredAt": fmt(lk.acquired_at), "lastRenewedAt": fmt(lk.last_renewed_at),
              "lost": False, "pid": 0}
        again = ih.holding_from_state(self.s3, "bucket", st, hold_until=9e9, clock=self.clock)
        self.assertEqual((again.etag, again.hold_until), (lk.etag, 9e9))


class ConfirmTest(unittest.TestCase):
    def setUp(self):
        self.s3, self.clock = FakeS3Lease(), Clock()
        self.lk = ih.HoldingLock(self.s3, "bucket", "ci:1", "run-1", clock=self.clock, sleep=self.clock.sleep)
        self.lk.acquire(0)

    def test_a_hold_from_a_fractional_clock_reads_back_as_covered(self):
        # Found by the main() tests: fmt() keeps whole seconds, so expiresAt < a fractional until, always.
        self.clock.t += 0.6
        until = ih.hold_for(self.clock.t)
        self.lk.extend_to(until)
        self.assertTrue(ih.lease_covers(self.s3, "bucket", "run-1", until)[0])

    def test_covers(self):
        until = ih.hold_for(self.clock.t)
        self.assertFalse(ih.lease_covers(self.s3, "bucket", "run-1", until)[0])
        self.lk.hold_until = until; self.lk.renew()
        self.assertTrue(ih.lease_covers(self.s3, "bucket", "run-1", until)[0])
        ok, why = ih.lease_covers(self.s3, "bucket", "run-2", until)
        self.assertFalse(ok)
        self.assertIn("run-1", why)

    def test_confirm_waits_for_the_renewer_then_succeeds(self):
        until = ih.hold_for(self.clock.t)
        calls = {"n": 0}
        real_sleep = self.clock.sleep
        def sleep_then_renewer_acts(s):
            calls["n"] += 1
            if calls["n"] == 3:  # the renewer applies the hold a few polls later
                self.lk.hold_until = until; self.lk.renew()
            real_sleep(s)
        ih.confirm_hold(self.s3, "bucket", "run-1", until, clock=self.clock, sleep=sleep_then_renewer_acts)
        self.assertEqual(calls["n"], 3)

    def test_confirm_fails_closed_when_nothing_extends(self):
        with self.assertRaises(ih.HoldNotConfirmed):
            ih.confirm_hold(self.s3, "bucket", "run-1", ih.hold_for(self.clock.t), clock=self.clock, sleep=self.clock.sleep)
        self.assertLessEqual(self.clock.sleeps, ih.SPEC["ackWaitSeconds"] / ih.SPEC["ackPollSeconds"] + 1)


class BusyMessageTest(unittest.TestCase):
    def test_a_held_lease_says_the_harness_may_still_be_running(self):
        msg = ih.busy_message({"owner": "ci:9", "runId": "qa-ci-9-1", "expiresAt": "2026-11-29T01:00:00Z",
                               ih.SPEC["holdField"]: "2026-11-29T01:00:00Z"})
        self.assertIn("qa-ci-9-1", msg)
        self.assertIn("2026-11-29T01:00:00Z", msg)
        self.assertIn("may still be running", msg)
        self.assertNotIn("ended or was cancelled", msg)  # live window: the holder was still running
        self.assertNotIn("may still be running", ih.busy_message({"owner": "ci:9", "runId": "r", "expiresAt": "t"}))
        self.assertIn("could not be read", ih.busy_message(None))


if __name__ == "__main__":
    unittest.main()
