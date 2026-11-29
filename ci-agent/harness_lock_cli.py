#!/usr/bin/env python3
"""Hold the UI harness lease for a whole CI job (feature-53): from before the deploy, through the QA and Bug-Fix steps,
to rotate-after.

    harness_lock_cli.py acquire --run-id ID --state FILE [--wait S]   take the lease; start the detached renewer
    harness_lock_cli.py rotate  --state FILE --secrets viewer,admin [--sign-out]
    harness_lock_cli.py release --state FILE [--ended-marker M]       stop the renewer; delete our lease only, and only
                                                                      if no harness invocation may still be running

The renewer is the single holder of the latest ETag (harness_lock_spec.json: etagOwnership). It writes the ETag, its last
successful renewal and `lost` to FILE; qa_agent.py --lease-held FILE reads that and never writes to S3 itself. GitHub
ends a job's orphan processes only when the job ends, so the renewer lives across steps; `release` stops it first.

The renewer outlives the credentials it was started with: configure-aws-credentials gives a job one hour, and the job
may run 150 minutes. A later credentials step can't reach a process that is already running. So, with
QA_RENEWER_ROLE_ARN set and the job's OIDC request variables present (permissions: id-token: write), the renewer gets
its own credentials: a GitHub OIDC token, then STS AssumeRoleWithWebIdentity on that role, refreshed before they
expire. Without them (a manual run), it uses the credentials it inherited.

The hold (invoke_hold_spec.json): before each harness invocation qa_agent.py writes FILE.hold; the renewer applies it
within a second (expiresAt >= the invocation's start + the harness timeout + skew) and every later beat keeps it. Release
reads qa_agent.py's end marker: if an invocation may still be running it stops the renewer and leaves the lease to
lapse at the hold, so the next run can't sign in over a session that is still going.
"""
import argparse
import datetime
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request

from harness_lock import (SPEC, HarnessLock, LockBusy, fmt, lock_from_state, read_state, write_state)
from invoke_hold import busy_message, hold_state, holding_from_state, may_release, read_hold, read_marker


def _bucket(args_bucket: str) -> str:
    if args_bucket:
        return args_bucket
    acct = os.environ.get("AWS_ACCOUNT_ID") or ""
    return os.environ.get("QA_BUCKET") or f"token-monitor-qa-reports-{acct}"


def _state_of(lk: HarnessLock, pid: int) -> dict:
    return {"runId": lk.run_id, "etag": lk.etag, "acquiredAt": fmt(lk.acquired_at),
            "lastRenewedAt": fmt(lk.last_renewed_at), "lost": lk.lost, "pid": pid}


def acquire(s3, bucket: str, run_id: str, state_path: str, wait: float, owner: str, spawn: bool = True,
            clock=time.time, sleep=time.sleep) -> dict:
    """Take the lease (waiting up to `wait` s) and write the state file; with spawn, start the detached renewer."""
    lk = HarnessLock(s3, bucket, owner, run_id, clock=clock, sleep=sleep)
    lk.acquire(wait)
    write_state(state_path, _state_of(lk, 0))
    if spawn:
        log = open(f"{state_path}.renewer.log", "a")
        proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "hold", "--state", state_path,
                                 "--bucket", bucket], stdout=log, stderr=log, start_new_session=True)
        # Its own file: rewriting the state here could race the renewer's first beat and undo its ETag (review 3).
        with open(pid_path(state_path), "w", encoding="utf-8") as f:
            f.write(str(proc.pid))
    return {**read_state(state_path), "pid": renewer_pid(state_path)}


def pid_path(state_path: str) -> str:
    return f"{state_path}.pid"


def renewer_pid(state_path: str) -> int:
    try:
        with open(pid_path(state_path), encoding="utf-8") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return int(read_state(state_path).get("pid") or 0)


def lock_owner() -> str:
    """The lease's `owner`, the same in acquire and in the renewer: the CI run, or QA_LOCK_OWNER, or 'manual'."""
    run = os.environ.get("GITHUB_RUN_ID")
    return f"ci:{run}" if run else (os.environ.get("QA_LOCK_OWNER") or "manual")


def beat(s3, bucket: str, state_path: str, clock=time.time, owner: str = ""):
    """One renewer beat: renew with the latest ETag, keeping expiresAt >= the requested hold, and record the result.
    (alive, renewed): alive is False once the lease is lost; renewed says this beat's write reached S3."""
    st = read_state(state_path)
    lk = holding_from_state(s3, bucket, st, hold_until=read_hold(state_path) or 0.0, clock=clock, owner=owner)
    before = lk.last_renewed_at
    alive = lk.beat_once()
    write_state(state_path, _state_of(lk, st["pid"]))
    return alive, lk.last_renewed_at != before


def hold_step(s3, bucket: str, state_path: str, clock=time.time) -> bool:
    return beat(s3, bucket, state_path, clock=clock)[0]


REFRESH_MARGIN_SECONDS = 900   # refresh when less than this is left: three renewals' worth
SESSION_SECONDS = 3600          # the role's default MaxSessionDuration; no IAM change needed


def github_oidc_token(audience: str = "sts.amazonaws.com") -> str:
    """A fresh OIDC token for this job, the way configure-aws-credentials gets one (it expires within minutes)."""
    url, bearer = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"], os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    req = urllib.request.Request(f"{url}{'&' if '?' in url else '?'}audience={audience}",
                                 headers={"Authorization": f"bearer {bearer}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["value"]


class WebIdentityCredentials:
    """Credentials for the renewer for as long as the job runs: an OIDC token, then AssumeRoleWithWebIdentity on the
    job's own role. current() refreshes when fewer than `margin` seconds are left. A failed refresh keeps the old
    credentials until they expire, then raises."""
    def __init__(self, role_arn: str, session_name: str, fetch_token, sts, clock=time.time,
                 margin: float = REFRESH_MARGIN_SECONDS):
        self.role_arn, self.session_name, self.fetch_token, self.sts = role_arn, session_name, fetch_token, sts
        self.clock, self.margin = clock, margin
        self.creds, self.expires_at, self.refreshes = None, 0.0, 0

    def current(self) -> dict:
        now = self.clock()
        if self.creds is None or now >= self.expires_at - self.margin:
            try:
                c = self.sts.assume_role_with_web_identity(
                    RoleArn=self.role_arn, RoleSessionName=self.session_name, WebIdentityToken=self.fetch_token(),
                    DurationSeconds=SESSION_SECONDS)["Credentials"]
                exp = c["Expiration"]
                self.expires_at = exp.timestamp() if isinstance(exp, datetime.datetime) else float(exp)
                self.creds = {"aws_access_key_id": c["AccessKeyId"], "aws_secret_access_key": c["SecretAccessKey"],
                              "aws_session_token": c["SessionToken"]}
                self.refreshes += 1
                print(f"— renewer credentials refreshed via OIDC (#{self.refreshes}), valid for "
                      f"{self.expires_at - now:.0f} s", flush=True)
            except Exception as e:  # noqa: BLE001 — print the type only: an STS message may echo the token
                if self.creds is None or now >= self.expires_at:
                    raise RuntimeError(f"renewer credentials: refresh failed ({type(e).__name__})") from None
                print(f"— renewer credentials: refresh failed ({type(e).__name__}); "
                      f"the current ones last {self.expires_at - now:.0f} s more", flush=True)
        return self.creds


def session_name(run_id: str) -> str:
    """An STS RoleSessionName: [\\w+=,.@-], 2-64 characters."""
    safe = "".join(c if c.isalnum() or c in "+=,.@-_" else "-" for c in f"qa-lease-{run_id}")
    return safe[:64]


def s3_factory(region: str, run_id: str, env=os.environ, make_client=None, sts=None, fetch_token=github_oidc_token):
    """What the renewer calls before each beat. Web identity when the job provides it, else the inherited
    credentials. Returns (factory, how)."""
    if make_client is None:
        import boto3
        make_client = boto3.client
    role = env.get("QA_RENEWER_ROLE_ARN", "")
    if role and env.get("ACTIONS_ID_TOKEN_REQUEST_URL") and env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN"):
        creds = WebIdentityCredentials(role, session_name(run_id), fetch_token,
                                       sts or make_client("sts", region_name=region))
        return (lambda: make_client("s3", region_name=region, **creds.current())), "web identity"
    client = make_client("s3", region_name=region)
    return (lambda: client), "inherited credentials"


def hold(factory, bucket: str, state_path: str, clock=time.time, sleep=time.sleep, stop=None, owner: str = "") -> int:
    """The renewer loop: one beat every renewEverySeconds until SIGTERM or the lease is lost, and one at once when
    qa_agent.py asks for a longer hold (it checks every second). A beat whose client can't be built is skipped: the
    state file keeps its last renewal, so qa_agent.py sees the lease go stale on time, and an unapplied hold is tried
    again next second (qa_agent.py invokes nothing until it reads the hold back from S3)."""
    stop = stop if stop is not None else {"now": False}
    if not stop.get("installed"):
        signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__("now", True))
        signal.signal(signal.SIGINT, lambda *_: stop.__setitem__("now", True))
    deadline, applied = clock(), 0.0
    while not stop["now"]:
        want = read_hold(state_path) or 0.0
        if clock() >= deadline or want > applied:
            deadline = clock() + SPEC["renewEverySeconds"]
            try:
                s3 = factory()
            except Exception as e:  # noqa: BLE001
                print(f"— beat skipped: {e}", flush=True)
                s3 = None
            if s3 is not None:
                alive, renewed = beat(s3, bucket, state_path, clock=clock, owner=owner)
                if not alive:
                    print("lease lost; renewer stopping", flush=True)
                    return 1
                if renewed and want > applied:
                    applied = want
                    print(f"— hold applied: the lease is kept until at least {fmt(want)}", flush=True)
        sleep(1)
    return 0


def _stop_renewer(state_path: str) -> None:
    pid = renewer_pid(state_path)
    if pid <= 0:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    for _ in range(20):  # it checks every second; give it up to 10 s to write its last state
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.5)


def release(s3, bucket: str, state_path: str, clock=time.time) -> bool:
    """Stop the renewer, then delete the lease with the latest ETag only. Never deletes another run's lease."""
    _stop_renewer(state_path)
    lk = lock_from_state(s3, bucket, read_state(state_path), clock=clock)
    return lk.release()


def close(s3, bucket: str, state_path: str, marker_path: str = "", clock=time.time):
    """The release step: (released, message). Stops the renewer either way; deletes the lease only when may_release
    says no harness invocation can still be running (invoke_hold_spec.json: endRule)."""
    st = read_state(state_path)
    if marker_path:
        marker_ok, marker_why = read_marker(marker_path, st["runId"])
    else:
        marker_ok, marker_why = False, "no end marker given"
    kind, until = hold_state(state_path)
    if kind == "unreadable":
        _stop_renewer(state_path)
        return False, f"lease kept: the hold file can't be read, so an invocation may still be running ({marker_why})"
    ok, why = may_release(until, marker_ok, clock())
    if not ok:
        _stop_renewer(state_path)
        return False, f"lease kept: {why} ({marker_why})"
    done = release(s3, bucket, state_path, clock=clock)
    return done, f"UI harness lease {'released' if done else 'not ours any more; nothing deleted'} ({why})"


def rotate(lambda_client, function_name: str, state_path: str, names, sign_out: bool) -> bool:
    from qa_reset_broker import BrokerUnavailable, call_rotate
    run_id = read_state(state_path)["runId"]
    ok = True
    for name in names:
        try:
            reply = call_rotate(lambda_client, function_name, name, run_id, sign_out)
        except BrokerUnavailable as e:
            reply = {"ok": False, "error": f"broker unavailable: {e}"}
        print(f"— rotate {name} (signOut={sign_out}): {reply}", flush=True)
        ok = ok and reply["ok"]
    return ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("acquire", "hold", "release", "rotate"):
        p = sub.add_parser(name)
        p.add_argument("--state", required=True)
        p.add_argument("--bucket", default="")
        p.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
        if name == "acquire":
            p.add_argument("--run-id", required=True)
            p.add_argument("--wait", type=float, default=float(os.environ.get("QA_LOCK_WAIT", "1200")))
        if name == "release":
            p.add_argument("--ended-marker", default="")
        if name == "rotate":
            p.add_argument("--secrets", default="viewer,admin")
            p.add_argument("--sign-out", action="store_true")
            p.add_argument("--function", default=os.environ.get("QA_BROKER_FUNCTION", "qa-login-reset"))
    args = ap.parse_args(argv)
    import boto3
    bucket = _bucket(args.bucket)
    if args.cmd == "acquire":
        try:
            st = acquire(boto3.client("s3", region_name=args.region), bucket, args.run_id, args.state, args.wait, lock_owner())
        except LockBusy as e:
            print(f"::error::the UI harness is busy: {busy_message(e.holder)}; waited {args.wait:.0f} s", flush=True)
            return 2
        print(f"— took the UI harness lease for {st['runId']} (renewer pid {st['pid']})", flush=True)
        return 0
    if args.cmd == "hold":
        factory, how = s3_factory(args.region, read_state(args.state)["runId"])
        print(f"— renewer started ({how})", flush=True)
        return hold(factory, bucket, args.state, owner=lock_owner())
    if not os.path.exists(args.state):
        print(f"— no lease state at {args.state}: the lease was never taken, so nothing signed in; nothing to {args.cmd}",
              flush=True)
        return 0
    if args.cmd == "release":
        done, msg = close(boto3.client("s3", region_name=args.region), bucket, args.state, args.ended_marker)
        print(f"::warning::{msg}" if msg.startswith("lease kept") else f"— {msg}", flush=True)
        return 0
    if os.environ.get("QA_ROTATION", "broker") == "manual":
        print("::warning::QA_ROTATION=manual: the broker is skipped; rotate the QA passwords by hand", flush=True)
        return 0
    names = [n.strip() for n in args.secrets.split(",") if n.strip()]
    ok = rotate(boto3.client("lambda", region_name=args.region), args.function, args.state, names, args.sign_out)
    if not ok:
        print("::error::could not rotate the QA passwords; the last ones stay valid until the next run", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
