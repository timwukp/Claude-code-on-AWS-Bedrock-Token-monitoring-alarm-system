# Feature 58 (item 8) — demo@'s secret is out of the broker's reach, and a daily backstop rotates the QA logins

- **Chain:** `intent/qa-broker-backstop/` · **Branch:** `feat/qa-broker-backstop` off `main@209bcbe` · **Issue:** #147 · **PR:** #148
- **Origin:** convergence item 8 and its design proposal (option A); the owner: "目标全部收敛"
- **Date:** 2026-11-30
- **Verdict:** PASS offline. Deploying `Tums-dev-QaBroker` is the owner's call after the merge; 8a/8b/8c follow (below)

## What this report has to say plainly
- **Until now the per-run rotation was the only rotation.** A run that died before its after-run rotate left a live
  QA password, bounded by nothing. The backstop bounds it to 24 h, or 48 h if one night is skipped.
- **A schedule would have made one config mistake fire every night, so C5 comes first.**
  - If a login's secretName were demo@'s (`token-monitor-demo/login-creds`, the shared demo admin people sign in
    with), the broker would get IAM on it, and `rotate` would rotate it. Only `handoff` refused it.
  - Now synth refuses such a config, and so does `rotate`.
  - The live broker was already safe: its admin login is the qa-admin secret.
- **A guard the proposal suggested would have broken the real config.** The proposal's "name + `-` + 6 characters"
  rule (the shape of an ARN suffix) matches `token-monitor-demo/login-creds-viewer`, which is demo@'s name +
  `-viewer`. The grant `${secretName}-??????` reaches demo@'s ARN only when the name equals demo@'s, or is an ARN or a
  wildcard. So the guard refuses exactly those, and a test pins that the viewer name passes.
- **An ENABLED rule alone says nothing** (proposal F3): a rule with a constant input passes 8a and never rotates.
  - The CDK test and the verify script both require exactly one target, the broker, with no input.
  - The stale alarm fires if no "backstop rotated" line appears for 3 days.

## Changes
| File | Change |
|---|---|
| `ci-agent/qa_reset_broker_spec.json` | v3: `protectedSecretIds`; checkOrder gains "protected"; a `backstop` block (schedule, owner/runId, secrets `[viewer, admin]`, signOut, no wait, onBusy/onFailure, retries, alarms) |
| `ci-agent/harness_lock_spec.json` | `fieldRules.owner` names `backstop:<EventBridge event id>` (text only) |
| `ci-agent/qa_reset_broker.py` | `is_protected()` (a name, or a full ARN whose name is protected); `handle()` refuses one for rotate and handoff; `backstop()` (takes the lease, rotates with the unchanged `handle()`, stops on a lost lease, releases, skips a held lease, raises `BackstopFailed` with names and codes only); `lambda_handler` dispatch |
| `infra/lib/stacks/qa-broker-stack.ts` | `checkProtectedSecrets()` at synth; `HoldTheLeaseForTheBackstop` (Put/Delete on the lease key only); the rule `qa-login-reset-backstop`; async retries 0; the alarms `…-errors` and `…-stale` to `bedrock-security-alerts-<env>` |
| `scripts/verify-qa-broker.sh` | the lease write and delete allowed, `locks/other.json` denied, GetSecretValue on demo@ denied; the rule ENABLED on the cron, with one target (the broker) and no input |
| Tests | `test_broker.py` (`LeaseS3` with conditional writes; `ProtectedSecretTest`, `BackstopTest`); `infra/test/qa-broker-backstop.test.ts` (new, C1–C7); `qa-broker-stack.test.ts` (the role's new statement); `qa-login-fixture.test.ts` (its permission counts scoped to the fixture function) |

## Red (each new test fails before the change)
| Run | Result |
|---|---|
| `test_broker` with the new tests on main's broker and specs | 13 of 46 red (11 ERROR, 2 FAIL): the protected-secret tests (3), the backstop tests (9), the spec's version and checkOrder (1) |
| `qa-broker-backstop.test.ts` on main's stack | `TS2305`: no `BACKSTOP_RULE` export, no `brokerSpec` prop |
| `qa-broker-stack.test.ts` on main's stack | 1 of 13 red: the exact-role test (no `HoldTheLeaseForTheBackstop`). `qa-login-fixture.test.ts` passes on main too: its scoping is neutral there |

## Green
| Gate | Result |
|---|---|
| `python3 -m unittest` (all ci-agent suites), 3.12.12 and 3.14.7 | 305 of 305 on both |
| `npm test` in `infra/`, `tsc --noEmit` clean | 91 of 91 |
| The verify script's target query, checked with the real jmespath | one broker target with no input → `True True True True`; a constant input, another ARN, or two targets → refused |
| SDLC gate, `--require-active`, against `209bcbe` | Passes: the approval is bound to base `209bcbe`; all 7 source files are named in the plan |

## Mutation
| Set | Result |
|---|---|
| Python, 14 mutants on the broker: the protected check removed, or for handoff only; the ARN not resolved; the proposal's suffix rule (it refuses the viewer secret); a held lease raising; waiting for the lease; iterating the map; no lost-lease check; no release; stopping at the first failure; a failure not raised; no sign-out; no event-id check; dispatch on `source` alone | 14 of 14 killed by assertion |
| CDK and the verify script, 14 mutants: no synth guard; no neverServe gap check; wildcards allowed; a protected name allowed; backstop secrets unchecked; the lease grant on `locks/*`; the rule disabled; a constant input; target retries; async retries; the stale alarm not breaching on missing data; the wrong filter text; no errors-alarm action; verify expecting the lease write denied | 14 of 14 killed by assertion |
| How the 28 died | 28 by assertion, 0 by timeout. A first pass hung on "waiting for the lease": the frozen test clock made a waiting `acquire` loop forever. Now the backstop hands `HarnessLock` a sleep that raises (`_never_wait`), and a test pins the wait to 0, so that mutant fails in the suite's normal time (22.46 s; unmutated 22.29–22.40 s, n=3, measured during the mutation run) |

## After the merge (the owner deploys; each step with the commander's ACK)
1. `npx cdk deploy Tums-dev-QaBroker --exclusively --context env=dev`, then `./scripts/verify-qa-broker.sh dev` (run it only while no lease is held).
2. **8a:** `list-rule-names-by-target` on the broker finds `qa-login-reset-backstop`, ENABLED, `cron(30 18 * * ? *)`, with one target and no input.
3. **8b:** demo@'s secret's LastChangedDate is still 2026-11-28T01:46:17Z.
4. **8c, the morning after the first 18:30 UTC:** a `backstop rotated` line in the broker's log (or `backstop skipped` with a named holder, then wait a night), viewer's and qa-admin's LastChangedDate after the fire, and 8b still true. Until then, item 8 is "deployed, not yet observed firing".

## Still open
- **The broker role may now write the lease key.** The lock spec already says the lease is not a security boundary.
- **Copies of the specs:** the console implements the lock spec. Any copy of `qa_reset_broker_spec.json` or
  `harness_lock_spec.json` vendored elsewhere should be re-vendored. The request contract and the handoff spec are
  unchanged.
