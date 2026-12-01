# Feature 58b — the broker's success lines reach its log group, so the backstop's stale alarm can clear

- **Chain:** `intent/qa-broker-log-level/` · **Branch:** `fix/qa-broker-log-level` off `main@34861da` · **Issue:** #153 · **PR:** #154
- **Follows:** feature 58 (#148, the backstop) and QA's 8c read of its first fire
- **Date:** 2026-12-01
- **Verdict:** PASS offline. After the owner's redeploy, verify, then QA's read after the next 18:30Z (below)

## What this report has to say plainly
- **The backstop rotated correctly on its first fire** (2026-11-30 18:30:36Z):
  - viewer and qa-admin were rotated;
  - the lease was released;
  - the shared demo admin's secret was unchanged;
  - the errors alarm stayed OK.
- **Its stale alarm stayed ALARM** (QA, 19:51Z). The "backstop rotated" line never reached the log group, so the
  BackstopRotated metric had no datapoint.
- **Cause:** `qa_reset_broker` logs every success line at INFO and set no level of its own. The Lambda LoggingConfig
  (Text, no ApplicationLogLevel) leaves the root logger at WARNING. QA measured 0 INFO lines in 30 h, against 6
  WARNING.
- **Why feature 58's tests missed it:** they used `assertLogs`, which lowers the logger's level while it runs. No test
  looked at the level the runtime actually leaves.
- **Why feature 58's verify missed it:** it checked that the metric filter existed, not that any line reached the
  group.

## Changes
| File | Change |
|---|---|
| `ci-agent/qa_reset_broker.py` | `LOG.setLevel(logging.INFO)` where the logger is made. Text logs kept, so the filter's pattern stays valid |
| `ci-agent/test_broker.py` | `BrokerLogLevelTest`: a real backstop in a fresh interpreter, root at WARNING, a NOTSET handler, no assertLogs. Requires `isEnabledFor(INFO)`, a "backstop rotated viewer,admin" record and a "rotated viewer" record |
| `scripts/verify-qa-broker.sh` | Step 5: the no-lease probe's `"lease read"` INFO line must arrive in the broker's log group within 2 minutes (summed over every page: the CLI prints one count per page), and exactly one metric filter counts `"backstop rotated"` |
| `infra/test/qa-broker-backstop.test.ts` | C7 pins step 5, including the per-page sum |

## Red
| Run | Result |
|---|---|
| `test_broker` with main's `qa_reset_broker.py` | 1 red of 48: `test_the_backstop_success_line_is_emitted_at_the_runtime_level` ("the broker logger drops INFO at the runtime's WARNING root level") |
| `qa-broker-backstop.test.ts` with main's verify script | 1 red of 13: C7 |
| Step 5's query against the LIVE broker (read-only, before the fix is deployed) | 0 `"lease read"` lines in 30 h: the check FAILS today, as it should. The control (`"refused"`) found 4 |

## Green
| Gate | Result |
|---|---|
| All ci-agent suites, 3.12.12 and 3.14.7 | 308 of 308 on both |
| `npm test` in `infra/` | 91 of 91 |
| Mutants | 3 of 3 killed: setLevel dropped; setLevel(WARNING); the backstop line demoted to debug |
| The verify pin | removing the per-page sum turns C7 red |
| SDLC gate, `--require-active`, against `34861da` | Passes: the approval is bound to base `34861da`; all 4 source files are named in the plan |

## Found on the way
- **My first version of step 5 had a pagination bug.** It compared the CLI's text output to `"0"`. Paginated, that
  output is `0 0 0 0 0`, so the check would have passed with nothing in the group. The dry run against live caught it;
  now it sums the pages, and C7 pins that.

## Deploy and verify (each step after the commander's ACK; the owner runs them)
1. **precheck:**
   - main has this PR's files;
   - no lease is held;
   - save the live broker CodeSha256 (`QkDNSR7r6k6O…`, from item 8's deploy) and the stack template;
   - the change must be exactly the broker function. Measured: `BrokerE1355FD6` is the only resource that differs.
     This deploy also carries #150's text-only `killSwitch` change in the broker spec.
2. **deploy:** `npx cdk deploy Tums-dev-QaBroker --exclusively --context env=dev`.
3. **verify:** `verify-qa-broker.sh dev`, whose step 5 now proves an INFO line arrives.
4. **rollback:** deploy item 8's tree, whose synthesized template equals the live one today (broker asset
   `3df6138c…`).
5. **QA after the next 18:30Z:** the "backstop rotated" line, a BackstopRotated datapoint, the stale alarm at OK.
