# Intent: QA run lock and per-run passwords — one signed-in run at a time, and a password that dies with its run

Part 2 of feature-53. Part 1, `intent/qa-reset-broker-infra`, put the lease module, the broker and its CDK stack in
place; the owner deployed it before this chain merges.

- **Slug:** qa-run-lock-and-rotation
- **Author:** Claude (AI agent)
- **Date:** 2026-11-28
- **Accepted-by:** Tim WU (2026-11-28; re-accepted 2026-11-29 with the hold: "接受並核准", in the session that built it)
- **Status:** accepted

## Problem
- **Nothing stops two signed-in runs overlapping on the shared dev app.** Two PRs, or a PR and the Ops Console's Run
  QA, can deploy over each other and sign in at the same time. The `concurrency` group is per PR. On the one UI harness,
  overlapping runs misbehave (#64), and the Q6 evidence shows 5 pairs of PRs whose deploy overlapped another PR's QA.
- **The QA passwords live until a person rotates them.** The agent must see the password to type it, so every run
  leaves a valid password in the invocation log and the session's Memory events. On 2026-11-27/28 the owner rotated by
  hand twice, and each sign-in window had to wait for that.

## Desired outcome
- **One lease covers the deploy, the QA passes, and the password rotation.** It is an S3 object written with
  conditional writes (`ci-agent/harness_lock_spec.json`). A second run waits, then stops as "harness busy" before any
  harness call.
- **Every run gets passwords valid only for it.** A reset broker (`ci-agent/qa_reset_broker_spec.json`) rotates both
  QA logins after the lease is taken, and again (with sign-out) after the run, also when the run fails. The broker
  acts only for the lease's `runId`, and callers never hold Cognito or Secrets Manager grants.
- **A broker outage fails closed (red), with a documented kill switch:** `QA_ROTATION=manual`.
- **The lease outlasts every harness invocation it covers** (`ci-agent/invoke_hold_spec.json`). A harness invocation
  can run up to the harness timeout (3600 s) after the runner that started it is gone. Run QA batch `f85f2e78b221`
  showed it: the lease was released while the harness still ran, so the next run could have signed in over it.
  Before each invocation the lease is extended to cover it and read back; it is deleted only when every invocation's
  stream ended normally, and otherwise it lapses on its own after the harness timeout.

## Non-goals
- The lease module, the broker and its deploy path: part 1 (`intent/qa-reset-broker-infra`).
- The Ops Console's Run QA adopting the lease and broker (the commander's change in its own repo).
- Backend coverage of the loop (WS1b) and harness endpoints / skill pinning (WS3).
