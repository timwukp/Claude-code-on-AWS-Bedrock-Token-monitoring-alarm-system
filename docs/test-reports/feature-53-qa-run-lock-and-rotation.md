# Feature 53 (part 2) — QA run lock and per-run passwords: one signed-in run at a time, and a password that dies with its run

- **Chain:** `intent/qa-run-lock-and-rotation/` · **Branch:** `feat/qa-run-lock-and-rotation` off part 1's merge (#134) · **Issue:** #135 · **PR:** #136
- **Part 1:** [feature-53a](./feature-53a-qa-reset-broker-infra.md), the lease module, the broker and its CDK stack, merged and deployed first
- **Origin:** WS1 of the approved plan "Spec + TDD plan: enforced, versioned and measured QA agents", 2026-11-28
- **Date:** 2026-11-28; the hold added 2026-11-29
- **Verdict:** PASS offline. The live window runs after this merges; its result goes in the follow-up

## What this report has to say plainly
- **Before this change, two things depended on people:**
  - Who could sign in to the shared dev app, and when, was coordinated by hand.
  - Every QA password stayed valid until someone rotated it.
- **Now one S3 lease covers each run end to end.** It is taken before the deploy and held through the QA and Bug-Fix
  steps by a renewer. A reset broker rotates both QA logins inside that lease, before the passes and again (with
  sign-out) after them, also when the run fails.
- **The password still passes through the model's context once:** STEP 0 prints it for the browser's `type` action.
  What changes is its lifetime. Every copy in the invocation log or the Memory events stops working when the run ends.
- **The broker exists before this merges.** Part 1 shipped and deployed it, so the default `QA_ROTATION=broker` has
  something to call. `QA_ROTATION=manual` remains the kill switch.
- **A run longer than its credentials (review must-fix 1).** `configure-aws-credentials` gives the job one hour; the
  job may run 150 minutes.
  - The renewer refreshes its own credentials through the job's OIDC token: AssumeRoleWithWebIdentity on the same
    role, so no IAM change is needed. Without that, its renewals would fail after an hour, the lease would expire,
    and the broker would refuse rotate-after (`lease-expired`), leaving the run's passwords valid.
  - The always() closing steps take fresh credentials first.
- **What a lost lease leaves behind.** Rotate-after is refused then, correctly, because rotating would break the run
  that holds the lease now. So this run's password stays valid until the next rotation; with no next run, that is
  indefinitely. The report says so (UNKNOWN, `rotation_after`, "password still valid until the next rotation"). The
  optional EventBridge backstop is what would close it.
- **The lease now outlasts the harness, not just the runner (the hold, owner 2026-11-29).** Run QA batch
  `f85f2e78b221` passed, but its lease was released while the harness was still running the invocation: a harness
  invocation can run up to its timeout (3600 s) after the caller's stream has gone. A run starting then could have
  signed in over it. Now:
  - before each `invoke_harness`, the lease is extended to start + 3600 + 60 s and **read back from S3**; with no
    confirmation within 20 s, nothing is invoked and the run is UNKNOWN (refused, before the first pass);
  - every renewal keeps that hold;
  - the release step deletes the lease only if every invocation's stream **ended normally** (a terminal
    `messageStop`, then `metadata`, nothing from the model after it, no stream error), or none was invoked, or the hold
    has passed. Otherwise the lease lapses at the hold and the next run waits, saying why;
  - a newer push no longer cancels a running QA job (`cancel-in-progress: false`); it queues.
- **What the hold costs.** After an invocation that did not end normally, the shared harness stays locked for up to
  61 minutes. That is deliberate: until the harness times the invocation out, it may still be signed in. Stopping the
  session early, and confirming it stopped, needs a new CI-role grant; it is a follow-up, not in this PR.
- **The end rule is tested against a real stream's shape**, not just the fakes. That is the event-kind sequence of a
  166-event harness stream from another project (2026-08): four tool cycles, then `messageStop(end_turn)` and
  `metadata`. It ends normally, and no cut of it before its last event does. Today's harness may differ (hooks now add
  `hookEvent`s), so the live window logs each invocation's event kinds (never content) and checks the rule against
  them.

## Changes
| File | Change |
|---|---|
| `ci-agent/harness_lock_cli.py` | `acquire` (takes the lease, starts a detached renewer), `rotate`, `release`; the renewer's `WebIdentityCredentials` (refresh within 900 s of expiry; a failed refresh keeps the old credentials until they expire; a beat without a client is skipped) |
| `ci-agent/qa_agent.py` | `--lease-held` adopts the workflow's lease; `QA_ROTATION` (default `broker`) rotates before the passes, and again with sign-out in `finally`; a broker failure refuses before any harness call; a failed rotate-after is written into the report |
| `.github/workflows/ui-qa-agent.yml` | "Take the UI harness lease" before the deploy; the QA step passes `--session-id` and `--lease-held`; `QA_RENEWER_ROLE_ARN` in the job env; an always() credentials refresh, then "Rotate QA passwords" and "Release the UI harness lease", all after Bug-Fix |
| `ci-agent/invoke_hold_spec.json`, `ci-agent/invoke_hold.py`, `ci-agent/test_invoke_hold.py` (new) | The hold: its constants, `StreamEnd` (the end rule), the end marker, `HoldingLock` (renewals never shorten the hold; serialised with the heartbeat), `confirm_hold`, `may_release`, the busy message |
| `ci-agent/qa_agent.py` (hold) | Every invocation goes through one `invoke()` helper: hold, read back, invoke, judge the stream, log its event kinds; `--ended-marker`; `harness_ended` in the job outputs; its own lock releases only by `may_release` |
| `ci-agent/harness_lock_cli.py` (hold) | The renewer applies a requested hold within a second; `release --ended-marker` keeps the lease unless `may_release`; `acquire` says when the held lease is kept for a running invocation |
| `.github/workflows/ui-qa-agent.yml`, `ci.yml` (hold) | `cancel-in-progress: false`; `QA_ENDED_MARKER` passed to the QA and release steps; CI runs `test_invoke_hold` |
| `ci-agent/test_agents.py` | The wiring, renewer and workflow tests; the lease fakes now come from part 1's `test_harness_lock.py`; one test pins the broker's name and logins to part 1's CDK stack |

**A deviation from the plan's wording.** `--lease-held` takes the lease **state file**, not an ETag. The renewer renews
every 300 s and every renewal changes the ETag, so an ETag passed on the command line would be stale within minutes.
The renewer is the single holder of the latest ETag (spec: `etagOwnership`) and writes it to the state file.

## Red (each new test fails before the change)
| Run | Result |
|---|---|
| Part 2's `test_agents.py` (99 tests) on part 1's tree | 42 red (12 FAIL, 30 ERROR): every lease-held, CLI, rotation, renewer, workflow and unrotated-note test; the 57 that pass are the earlier `qa_agent.py` / `bugfix_agent.py` tests |
| The hold's tests on part 2 as accepted (before the hold) | `test_invoke_hold` and `test_agents` both fail to import (`invoke_hold` doesn't exist) |
| The same, with only `invoke_hold.py` + its spec added | `test_invoke_hold` 27 of 27 pass (the module's own); `test_agents` 26 red of 125 (12 FAIL, 14 ERROR): the 18 new hold, close, renewer-hold and workflow tests, and 8 existing tests whose expectation the hold changes (a raising pass now keeps the lease; the own lock is a `HoldingLock` and writes the hold before each invoke; CI also runs `test_invoke_hold`) |

## Green
| Gate | Result |
|---|---|
| `python3 -m unittest test_agents test_broker test_harness_lock test_invoke_hold`, Python 3.12.12 and 3.14.7 | 208 of 208 on both (148 before the hold). The levels above it, with the hold merged in: feature-54 224, feature-55 251, feature-56 285, all green on both |
| `npm run build && npm test` in `infra/`, and `npx cdk synth --context env=ci` | 68 of 68; 12 stacks |
| SDLC gate, `--require-active` | Refuses as drafted; passes with the acceptance simulated (Accepted-for = part 1's merge, unknown until it lands) |

## Mutation
| Set | Result |
|---|---|
| The earlier WS1 set, re-run on this part's tree (broker 20, `qa_agent.py` 7, held lease + CLI 5, workflow 6) | 38 of 38 killed |
| The review fixes: refresh margin ignored or never refreshing; no `DurationSeconds`; a reused token; a failed refresh that always or never raises; the error text printed; the session token dropped; the factory ignoring web identity, needing only the role, or building S3 without the credentials; a wrong audience, separator or bearer; the session name uncapped or unsanitised; a factory error fatal; a lost lease ignored; no beat period; `main` bypassing the factory; the refresh step without `always()` or removed; the renewer role env removed or another role; the broker default renamed; the lease tests not run in CI; the unrotated note never written, empty, without `rotation_after`, or on every run | 30 of 30 killed |
| The lease module | Part 1's 28 (feature-53a) |
| PR #122 (24), PR #130 (12), feature-52 (3) | Not re-run in this round: `qa_agent.py` and the tests those sets target are unchanged since their full-layout run |

| The hold: hold length and rounding; each clause of the end rule; the marker (any-ended, runId, missing); the hold request, the lock and its extension (lowering, not writing); `lease_covers` and `confirm_hold` (no wait, no limit); the guard skipped, not fed, a raise counted as ended, no marker; the own lock plain or released unconditionally; the hold failure swallowed or keeping the verdict; `harness_ended` always true; the renewer ignoring the hold, not beating at once, or marking it applied without a write; `close` ignoring the marker or ungated; the release flag missing; `cancel-in-progress: true`; the marker dropped from either step; `tool_use` terminal; the timeout lowered; CI not running the tests | 57 of 57 killed after the review fixes (7 new mutants for them; 2 of those survived first and got a test each: a corrupt hold file in `close()`, an exception event before the final stop). Before the review: 50 of 50: the 47 below, plus 3 that put content into the event-kind log line (an unknown event's payload, a delta's text, the transcript), each killed by a test that the line holds kinds only. The first run killed 43; the 4 survivors (a stream error after a complete end not fed to the end rule; a hold failure on the second pass keeping the verdict; the renewer marking a hold applied after a failed write; `release --ended-marker` not parsed) each got a test and are killed |

**An independent review before the push found one real bug, and four smaller gaps.** A reader who had not seen the
design's reasoning was given the code and the guarantee.
1. **A cancelled job could delete the lease while the harness ran.** GitHub cancels with SIGINT, which Python raises
   as `KeyboardInterrupt` mid-stream. That skips every `except Exception`, so the running invocation was never
   recorded. The marker said ended (0 invocations), and the always() release step deleted the lease. Reproduced red (4 review tests red on the code before the fix)
   in both modes. Now each invocation is recorded as not ended *before* `invoke_harness`, and only its stream's end
   replaces that.
2. **Anything unexpected after the final stop** (an unknown event, an empty or non-dict event) didn't count. Now only
   `metadata` and `hookEvent` may follow it, and an event whose key names an exception means not ended wherever it
   appears.
3. **A corrupt hold file read as "no invocation was asked for".** Now absent, set and unreadable are three answers,
   and unreadable keeps the lease.
4. **The renewer's pid was written into the state file by a second process,** which could race the renewer's first
   beat. It has its own file now.
5. Left as is (liveness only): a release racing an in-flight beat gets a 412 and leaves the lease to lapse.

**A bug the main() tests found before any mutant ran.** The lease keeps whole seconds, so a hold computed from a
fractional clock never read back as covered: every confirmation failed (closed, so safely, but no run could invoke).
The hold is now rounded up to a whole second, with a test.

One review-fix mutant survived the first pass ("`main` bypasses the factory"). It is killed after a test was added
for `main hold`'s wiring.

## Live verification
Part 1 is live (TUMS #134, `0eca8fc`):
- `Tums-dev-QaBroker` is CREATE_COMPLETE;
- `verify-qa-broker.sh` passes, including no grant on the shared demo admin's secret;
- the harness execution role denies writes to `locks/*`;
- the CI's own QA admin the CI's own QA admin exists.

The Ops Console's Run QA already exercised the lease and the broker live (batch `f85f2e78b221`): the viewer secret gained
exactly 2 versions, and the QA admin's and the shared demo admin's were unchanged.

**The window for this part, after the merge** (one CI QA run). Pass means all of these:
1. The run takes the lease; the renewer's log shows `renewer credentials refreshed via OIDC (#1)`.
2. Each QA secret's `AWSCURRENT` version changes before the passes and again after them.
3. A second run started meanwhile stops as `harness busy` before any harness call.
4. The admin pass signs in as the CI's own QA admin and has `persona_check: ok`.
5. The run's first password no longer signs in (checked as a boolean).
6. the shared demo admin's secret is unchanged; the registry and DORA snapshots are unchanged.
7. Afterwards the lease is gone and the renewer has exited.
8. The log lists each invocation's stream event kinds ending `P:end_turn M` (or with an `H` after it), and
   `harness_ended=true`. While the harness ran, the lease carried `holdUntil` of at least start + 3660 s.

## Still open
- The hold uses the spec's 3600 s, not the harness's live `timeoutSeconds`: the CI role has no `bedrock-agentcore:GetHarness` (simulated: implicitDeny). Two offline pins hold it (the spec >= 3600; Harness H1 bounds the DESIRED value <= 3600), and live it is 3600 today (READY). **The hold assumes every writer of the UI harness's `timeoutSeconds` is capped at 3600.** There are two writers: Harness `tighten_harness_config.py` (capped by H1's check) and the Ops Console's `update_limits()` (`POST /api/limits`, a signed-in admin), which today writes any integer. Capping the console at 3600 is the commander's proposal to the owner (a convergence item); until it lands, a timeout raised there is not caught at invoke time. The alternative, reading the live value at invoke time, needs that grant.
- Stopping a session that didn't end, and confirming it stopped (StopRuntimeSession, then the browser session's
  status), so the harness isn't locked for the full hold: it needs a CI-role grant, so a separate change.
- The Ops Console's Run QA adopting the lease and the broker, or staying disabled until it does (the commander's repo).
- The optional EventBridge backstop rotation.
