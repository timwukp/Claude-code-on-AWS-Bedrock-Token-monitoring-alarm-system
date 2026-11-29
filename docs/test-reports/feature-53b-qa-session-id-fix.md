# Feature 53b — a QA session id the harness accepts, refused early when it doesn't, and a call refused before sending is not held

- **Chain:** `intent/qa-session-id-fix/` · **Branch:** `fix/qa-session-id` off `main@e061cbe` · **Issue:** #137 · **PR:** #138
- **Origin:** the first live window of [feature-53](./feature-53-qa-run-lock-and-rotation.md) (#136), run 46251365307, 2026-11-29
- **Date:** 2026-11-29
- **Verdict:** PASS offline. The live window is this PR's own ui-qa-agent run (its workflow comes from this PR, its agents from main)

## What this report has to say plainly
- **The live window stopped before the harness was called.** `QA_SESSION_ID` was `qa-ci-<run>-<attempt>`, 19 characters.
  InvokeHarness's `runtimeSessionId` must be 33-100 characters of `[a-zA-Z0-9][a-zA-Z0-9-_]*`. botocore refused the call
  before sending it (`ParamValidationError`). By then the run had rotated both QA passwords and taken the lease, and the
  hold kept the lease 61 minutes for an invocation that never started.
- **What worked:** the lease and its `holdUntil`, the busy refusal (a local `--wait 0` probe), keeping the lease for an
  invocation not known to have ended, both rotations, and the shared demo admin's secret unchanged.
- **Why 208 tests and 57 mutants missed it:** the fake `invoke_harness` accepted any parameters. It now checks every call
  as botocore and the service split it.
- **botocore checks less than its model says.** Probed with botocore 1.43.120's own `ParamValidator`: it refuses a missing
  required member, an unknown member, a wrong type and a too-short string; it sends a 101-character id, an id starting
  with `-` and an invalid harness ARN, which the service then refuses. So only `ParamValidationError` from the call means
  "not started"; a service ValidationException still means "may have started".

## Changes
| File | Change |
|---|---|
| `ci-agent/fixtures/invoke_harness_shape.json` (new) | InvokeHarness's input shape from botocore 1.43.120 (wheel sha256 `7f54674f…`, model sha256 `b10487be…`), and which checks botocore makes before sending |
| `ci-agent/harness_shape.py` (new) | `problems(params)`: `(side, message)` for each broken constraint, side `client` or `server` |
| `.github/workflows/ui-qa-agent.yml` | `QA_SESSION_ID: qa-ci-run-<run>-attempt-<n>-ui-harness-lease`: 48 characters today, 38 at the least, 64 at most with `-admin` |
| `ci-agent/qa_agent.py` | Before the lease and any rotation, every planned invocation's parameters are checked; a problem refuses the run (UNKNOWN). `ParamValidationError` (that exact type) from `invoke_harness` is recorded as "not started" |
| `ci-agent/qa_agent.py`, `.github/workflows/ui-qa-agent.yml` (exit codes) | A failed or never-started harness call writes an UNKNOWN report, the traceback and `harness_call` (labelled by what the guard recorded: `not-started` 3, `failed` 4, `error` 5); "Fail check if the harness call failed" (always()) turns the job red. Before, run #251's QA step showed green: it runs under `continue-on-error`, and the failure surfaced only later as "no parseable verdict" |
| `ci-agent/invoke_hold.py`, `ci-agent/harness_lock_cli.py` | The renewer keeps the lease's `owner`; the busy message no longer says the holder ended |
| `ci-agent/test_agents.py`, `ci-agent/test_invoke_hold.py` | The validating fake; valid ARN and ids throughout; the new tests |

**An independent review before the push** found no lease bug, and two reporting problems, both fixed red-first:
1. "not started" was judged by the exception's type, so a `ParamValidationError` raised elsewhere (say, by the hold
   write) would have read "the harness was never invoked". It is now judged by origin: only the exception `invoke()`
   marked as refused before sending.
2. The new catch-all printed one line and lost the traceback, and called every stage bug a harness failure. The
   traceback is printed again, and a failure with no invocation in doubt is `error` (exit 5).
Design limits it noted: only top-level parameters are preflighted (the messages are fixed literals);
`re.fullmatch` may be stricter than the service (it errs toward refusing); the default `--harness-arn` without its
`-xxxxxxxxxx` suffix is now refused up front (CI always passes `vars.UI_HARNESS`).

## Red (each new test fails before the change)
| Run | Result |
|---|---|
| The new tests on main `e061cbe`, with only `harness_shape.py` and the fixture added | 16 red of 230 (4 FAIL, 12 ERROR): the workflow id, both preflight refusals and the admin id, the service-side refusal, the three `ParamValidationError` tests, the exit codes, the new workflow check, a raising pass now reported as exit 4, the error's origin and the stage-error label, both owner tests, the busy wording |

## Green
| Gate | Result |
|---|---|
| `python3 -m unittest test_agents test_invoke_hold test_harness_lock test_broker`, Python 3.12.12 and 3.14.7 | 230 of 230 on both |
| The real botocore 1.43.120 client (dummy credentials, no network) | The old id raises exactly `ParamValidationError` before any request; the new id passes client-side validation |
| SDLC gate, `--require-active`, against `e061cbe` | Passes |

## Mutation
| Set | Result |
|---|---|
| 22 mutants: each check in `harness_shape` off (min, max, pattern, required, unknown, type), the pattern as `search`, every check on one side, the fixture's `min` lowered; no preflight, the admin id or the ARN not checked; (c) for any subclass, for every error, or off; the owner dropped in three places; the old wording; the old id; the id without its suffix | 35 of 35 killed (with 13 for the exit codes and labels: the label by type again, the refusal not marked, every leftover called failed, no traceback, the stage-error code or check gone; code 3 as 4, failures re-raised, a cancel caught, no `harness_call` on failure or on success, a subclass as not started, the workflow check never matching or not `always()`). The first pass of the 22 killed 15: the 7 survivors (6 in `harness_shape`, the admin id) each got a direct test |

## Live window
This PR's own ui-qa-agent run, with the commander's ACK. Pass means feature-53's 8 items.
