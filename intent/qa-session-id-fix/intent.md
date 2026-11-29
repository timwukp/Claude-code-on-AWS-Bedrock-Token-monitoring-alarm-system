# Intent: a QA session id the harness accepts, refused early when it doesn't, and a rejection that never started is not held

- **Slug:** qa-session-id-fix
- **Author:** Claude (AI agent)
- **Date:** 2026-11-29
- **Accepted-by:** Tim WU (2026-11-29: "做 (a)(b)(c)", relayed verbatim by the commander, the owner's team lead)
- **Status:** accepted

## Problem
- **The live window of feature-53 part 2 (#136) never reached the harness.** Run 46251365307 set
  `QA_SESSION_ID: qa-ci-<run_id>-<attempt>`: 19 characters. InvokeHarness needs `runtimeSessionId` of 33-100
  characters matching `[a-zA-Z0-9][a-zA-Z0-9-_]*`. botocore raised `ParamValidationError` before sending anything.
- **The run had already rotated both QA passwords and taken the lease** before that call, and the hold then kept the
  lease for 61 minutes, though nothing had started.
- **The tests didn't see it.** The fake `invoke_harness` accepted any parameters, so 208 tests and 57 mutants were
  green over an id the real client refuses.

## Desired outcome
- **(a)** `QA_SESSION_ID` is a 48-character id (38 at the least). A test renders the workflow's value and checks it, and the admin
  pass's id, against the constraints of botocore 1.43.120 (the version the workflow pins). The fake checks every call
  against those constraints, split as botocore splits them: what it refuses before sending (required, unknown, type,
  `min`) raises `ParamValidationError`; what only the service refuses (`max`, `pattern`) raises a ValidationException.
- **(b)** `qa_agent.py` refuses a run whose invocation parameters break any of those constraints before it takes or
  adopts the lease, and before any rotation.
- **(c)** Exactly `botocore.exceptions.ParamValidationError` raised by the `invoke_harness` call itself counts as "not
  started", so the lease is released at once. Every other error still means "may have started".
- **A harness call that failed or never started turns the job red under its own name.** "Run UI QA Agent" runs under
  `continue-on-error`, so run #251 showed it green although nothing was invoked (the commander's review).
- The renewer keeps the lease's `owner`, and the busy message no longer says the holder ended.

## Non-goals
- Stopping and confirming a lingering session (needs a CI-role grant), the synth refusal of a map to the shared demo
  admin's secret, and features 54-56: separate changes.
