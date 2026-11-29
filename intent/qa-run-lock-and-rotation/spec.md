# Spec: QA run lock and per-run passwords

- **Intent:** ./intent.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-28; re-accepted 2026-11-29 with the hold: "接受並核准", in the session that built it)
- **Status:** signed-off

## Behaviour
1. The lease module (`ci-agent/harness_lock.py`) and the broker (`ci-agent/qa_reset_broker.py`) are part 1's, used
   here unchanged.
2. `ci-agent/harness_lock_cli.py`:
   - `acquire --run-id --state` takes the lease and starts a detached renewer. The renewer is the single holder of the
     latest ETag and writes it, with `lastRenewedAt` and `lost`, to the state file.
   - `release --state` stops the renewer and deletes the lease with the latest ETag.
   - `rotate --state --secrets --sign-out` calls the broker.
   - **The renewer gets its own credentials.** A job's first credentials last one hour, the job may run 150 minutes,
     and a later credentials step can't reach a process already running. With `QA_RENEWER_ROLE_ARN` and the job's
     OIDC request variables set, the renewer uses a fresh OIDC token and AssumeRoleWithWebIdentity on that role.
     - It refreshes them when fewer than 900 s are left.
     - A failed refresh keeps the old credentials until they expire.
     - A beat without a client is skipped: the state file keeps its last renewal, so the lease goes stale on time.
     - Its first credentials come the same way, so the live window exercises this path.
3. `ci-agent/qa_agent.py`:
   - `--lease-held <state file>` adopts the workflow's lease: it checks the runId, checks `is_lost()` before every
     signed-in step, and never renews or releases.
   - Without it, it takes its own lease as before.
   - The admin pass signs in as the CI's own QA admin, `token-monitor-demo/login-creds-qa-admin`, never the shared
     demo admin login: every run rotates the admin password.
   - `QA_ROTATION` (default `broker`) rotates both logins after the lease and before the first pass; a failure
     refuses the run before any harness call.
   - It rotates again with sign-out in `finally`.
   - `manual` skips the broker and says so.
   - When rotate-after fails, the report records `rotation_after` and the note "password still valid until the next
     rotation". This covers the case where the lease was lost: the broker then refuses, correctly, because rotating
     would break the run that holds the lease now. A lost lease also makes the run UNKNOWN. Only the next run's
     rotate-before, or the optional EventBridge backstop, ends that password. With no next run, it stays valid.
4. `.github/workflows/ui-qa-agent.yml`:
   - "Take the UI harness lease" comes before "Deploy frontend for this branch".
   - The QA step passes `--lease-held`.
   - "Rotate QA passwords" and "Release the UI harness lease" are `if: always()` steps after the QA and Bug-Fix steps.
   - Right before them, an `if: always()` configure-aws-credentials step takes fresh credentials for the same role.
   - The job env sets `QA_RENEWER_ROLE_ARN` to that role.
5. **The hold** (`ci-agent/invoke_hold.py`, `ci-agent/invoke_hold_spec.json`; owner, 2026-11-29: "先加修正"):
   - Before every `invoke_harness`, `qa_agent.py` asks for a hold of start + `harnessTimeoutSeconds` (3600, the
     Harness's DESIRED `timeoutSeconds`) + `skewSeconds` (60), rounded up to a whole second. With `--lease-held` it
     writes the request to `<state>.hold`, and the renewer writes the lease within a second; without it, its own
     `HoldingLock` writes it. Either way it then reads the lease back from S3 and invokes only when the lease is this
     run's and `expiresAt` >= the hold. It waits up to `ackWaitSeconds` (20) for that; otherwise it does not invoke,
     and the run is UNKNOWN (or refused, before the first pass).
   - Every later renewal keeps `expiresAt` >= the hold, and the lease names it in `holdUntil`.
   - Each invocation's stream is judged by the spec's `endRule`: its last `messageStop` has a terminal stop reason
     (`end_turn`, `max_tokens`, `stop_sequence`, `hook_stopped`), a `metadata` event follows it, no model event follows
     it (an `after_invocation` `hookEvent` may), and the stream raised no error. `tool_use` and `tool_result` are
     never terminal. A call that raised counts as not ended.
   - `--ended-marker <file>` records `{runId, ended, invocations, reasons}`; it is written in `finally`, and the job
     output `harness_ended` says the same.
   - `release --ended-marker` deletes the lease only when no hold was asked for (no invocation), every invocation ended
     normally, or the hold has passed. Otherwise it stops the renewer and leaves the lease to lapse at the hold, with a
     warning. A missing, unreadable or other run's marker counts as not ended. `qa_agent.py`'s own lock uses the same
     rule.
   - A run that finds the lease held says who holds it and until when, and, when the lease carries `holdUntil`, that a
     harness invocation may still be running.
   - `ui-qa-agent.yml` sets `cancel-in-progress: false`: a newer push queues behind the running job instead of
     cancelling it.
6. A test pins the broker's name and logins to part 1's stack: the workflow default, `qa_agent.py` and the CDK
   constant all name `qa-login-reset`, and the configs' logins are `viewer` and `admin`.

## Acceptance
- **Unit:** `python3 -m unittest test_agents test_broker test_harness_lock test_invoke_hold` on Python 3.12 and 3.14.
  - The end rule is tested against the event-kind sequence of a real 166-event harness stream (another project,
    2026-08): it ends normally, and no cut of it before its last event does.
  - Each new test fails on `main@881ddb1` (recorded).
  - Every new guard has a killing mutant: remove each check, swap the write order, log the password, skip the
    `finally`, drop `always()`, drop the credentials refresh, ignore the refresh margin, reuse a token.
  - PR #122's 24 and PR #130's 12 mutants are still killed.
- **SDLC gate** against the merge base.
- **Live (one window the commander schedules, after the broker is deployed):**
  1. A run takes the lease.
  2. The secret version changes before and after.
  3. A concurrent run is refused as busy.
  4. The old password no longer authenticates (checked as a boolean).
  5. Registry and DORA snapshots are unchanged.
  6. The renewer's log shows its first OIDC refresh (`renewer credentials refreshed via OIDC (#1)`); this path has only
     run against a fake until then.
  7. The admin pass signs in as the CI's own QA admin, succeeds, and has
     `persona_check: ok`; that login has not been used before.
  8. The shared demo admin's secret is unchanged after the run.
  9. The run's log lists each invocation's stream event kinds, and `harness_ended=true`; the lease carried `holdUntil`
     while the harness ran, and the release step deleted it only after the marker said ended.
