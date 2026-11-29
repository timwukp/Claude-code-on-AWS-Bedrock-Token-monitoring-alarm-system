# Spec: a QA session id the harness accepts

- **Intent:** ./intent.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-29: "做 (a)(b)(c)", relayed verbatim by the commander, the owner's team lead)
- **Status:** signed-off

## Behaviour
1. `ci-agent/fixtures/invoke_harness_shape.json` holds InvokeHarness's input shape from botocore 1.43.120's
   `bedrock-agentcore` model (the wheel's sha256 and the model file's sha256 recorded), and which checks botocore makes
   before sending (`required`, `unknown`, `type`, `min`) and which only the service makes (`max`, `pattern`), as
   probed with botocore's own `ParamValidator`. A test ties it to the workflow's `boto3==` pin.
2. `ci-agent/harness_shape.py` (stdlib) checks a parameter dict against it: `problems(params)` returns
   `(side, message)` pairs, side `client` or `server`.
3. `.github/workflows/ui-qa-agent.yml`: `QA_SESSION_ID: qa-ci-run-${{ github.run_id }}-attempt-${{ github.run_attempt }}-ui-harness-lease`.
   With an 11-digit run id and attempt 1 that is 48 characters (38 with a 1-digit run id, 64 at most with `-admin`); the admin pass's id adds `-admin`.
4. `qa_agent.py`, before the lease and before any rotation: for each planned pass, the invocation's parameters
   (`harnessArn`, `runtimeSessionId`, `actorId`, `messages`) must have no problem on either side. Otherwise the run is
   refused (UNKNOWN), with the problem named.
5. `qa_agent.py`'s `invoke()`: when `client.invoke_harness` raises an exception whose type is exactly
   `botocore.exceptions.ParamValidationError`, that invocation is recorded as ended ("not started: rejected before
   sending"). Any other exception, from the call or the stream, stays not ended.
6. **Exit codes.** A harness call that raises (any `Exception`; a `KeyboardInterrupt` still propagates) ends the stage:
   an UNKNOWN report, the traceback in the log, `overall=UNKNOWN`, and `harness_call` by what the guard recorded, not by
   the exception's type: `not-started` (exit 3) only for the `ParamValidationError` that `invoke()` marked as refused
   before sending; `failed` (exit 4) when a recorded invocation didn't end; otherwise `error` (exit 5). A finished stage writes `harness_call=ok`. A new `if: always()` step, "Fail check if
   the harness call failed", reads it and fails the job, because the QA step itself runs under `continue-on-error`.
7. The renewer writes the lease's `owner` (the same `ci:<run>` / `QA_LOCK_OWNER` / `manual` as `acquire`). The busy
   message for a held lease says the holder's harness invocation may still be running, nothing about how the run ended.

## Acceptance
- **Unit:** `python3 -m unittest test_agents test_broker test_harness_lock test_invoke_hold` on Python 3.12 and 3.14.
  Each new test fails on main `e061cbe` (recorded). Every new guard has a killing mutant.
- **SDLC gate** against `e061cbe`.
- **Live:** this PR's own ui-qa-agent run is the feature-53 live window (its workflow comes from the PR, its agents
  from main): the 8 items of feature-53's report.
