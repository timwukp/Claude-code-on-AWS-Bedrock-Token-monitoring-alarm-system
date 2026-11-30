# Feature 57b (B4 v3) — the sign-in script submits and clears the field itself

- **Chain:** `intent/qa-login-handoff-v3/` · **Branch:** `feat/qa-login-handoff-v3` off `main@1208ab7` · **Issue:** #141 · **PR:** #142
- **Follows:** feature 57 (B4, #140), whose first live run failed check (f)
- **Date:** 2026-11-30
- **Verdict:** PASS, offline, on the 4a probe and live: run 46330665249 (`leak_probe=true`), QA's sink_check 0 hits in both passes, every sink. The result is in feature 57's report

## What this report has to say plainly
- **B4's first live run (46280511072) still leaked the admin password, through a read.**
  - The v2 script filled the form and left it there for the agent to click Sign in.
  - The admin pass ran `get_html` on the sign-in page first. The harness's `get_html` returns input values.
  - QA's sink check found 6 hits in the admin pass (runtime log 5, Memory events 1) and 0 in the viewer pass, which
    never read the page. Checks (a)–(e) of that run passed: versions logged, no typing, both early deletes, the objects
    gone, the lease released, the shared demo admin's secret unchanged.
  - The typing path is closed; a read of a filled form was not. The audit looked at the agent's inputs only, and a
    `get_html` input names no password.
- **v3 leaves nothing to read.** The script fills, submits, waits until the submit has been consumed, clears the
  password field, and only then returns. The prompt no longer asks the agent to click Sign in, and forbids reads of the
  sign-in page.
- **Why clearing doesn't break the sign-in:** the app's submit handler reads the field synchronously and starts the
  auth request. The script clears after it sees that request start (a temporary `fetch`/XHR wrapper, restored in
  `finally`), or after the form leaves the page. The wait is bounded at 5 s; past that it returns `submitted: false` and
  the agent stops.

## Changes
| File | Change |
|---|---|
| `ci-agent/qa_login_handoff_spec.json` | v3 template (templateSha256 `156d9d38…`), `returnKeys` `{filled, status, form, field, submitted, cleared}`, `submitWaitMs` 5000 |
| `ci-agent/qa_agent.py` | STEP 1: no read of the sign-in page, no click; one evaluate; STOP if `filled`, `submitted` or `cleared` is false. The admin step allows no click, and `get_text`/`get_html` on the admin pages only. `LEAK_PROBE` text and `build_prompt(..., leak_probe=)` |
| `.github/workflows/ui-qa-agent.yml` | `leak_probe` dispatch input (boolean, default false) → `QA_LEAK_PROBE=1` |
| Tests | `test_login_handoff.py`: a node DOM stub with an app-like handler, 6 modes; the prompt and audit tests. `test_agents.py`: the dispatch input is off by default |

## Red
| Run | Result |
|---|---|
| `test_login_handoff` and `test_agents` with main `1208ab7`'s spec, `qa_agent.py` and `ui-qa-agent.yml` | 21 red of 197 (13 test functions; `MainTwoPassTest`'s subclasses run the `run_stage` one 9 times): the 6 DOM-stub modes (v2 doesn't submit, returns no `submitted`/`cleared`, leaves the password in the DOM), the template pin (2), STEP 1 and the admin step (2), the leak probe in the prompt, in `run_stage` and in the workflow (3) |

## Green
| Gate | Result |
|---|---|
| `python3 -m unittest` (all ci-agent suites), 3.12.12 and 3.14.7 | 292 of 292 on both |
| `npm test` in `infra/` | 78 of 78 (unchanged) |
| SDLC gate, `--require-active`, against `1208ab7` | Passes |

## The 4a probe (2026-11-29 16:13:24–16:14:43Z, the commander's ACK)
- **One InvokeHarness** under the UI lease and hold, 4 sign-ins with the v3 script, no typing, no clicks. After each,
  the agent ran one `get_html` and reported only whether an input had a value.
- **Sign-ins 1–3** (viewer, admin, viewer) reached the app shell; nothing left to read. **Sign-in 4** (a fixed wrong
  password, written by the probe) was refused by the app. Its email field kept its value, which is why the live leak
  probe asks about password inputs only.
- **Cleanup, proved:** all 4 keys released, both QA logins rotated with sign-out, the bucket empty, the lease released,
  the shared demo admin's secret unchanged.
- **QA's sink check:** 0 hits in every sink for both secret versions, and 0 for the wrong-password literal. The positive
  control found its seeded values.

## Mutation
| Set | Result |
|---|---|
| 10 template mutants, each with its templateSha256 recomputed (so only behaviour can kill it), and 9 prompt and workflow mutants | 19 of 19 killed. The first pass left 2 survivors, each now killed by a direct test: no `requestSubmit` fallback (a form without a submit button, a new DOM-stub mode) and `run_stage` ignoring `QA_LEAK_PROBE` (both prompts carry the probe only for `1`) |

## The PR's own run is not the live check
- `ui-qa-agent` on this PR runs main's base `ci-agent`, which is still v2. Its admin pass may leak through `get_html`
  again. The value is rotated dead right after, but it lands in the runtime log and Memory. This is expected. QA's
  sink check on that run lists the purge candidates for the owner, and the run doesn't count toward v3.

## Live check (after the merge, the commander's ACK)
- One `ui-qa-agent` dispatch with `leak_probe=true`. Pass means:
  - both passes sign in with `submitted` and `cleared` true, and report `signin_read_has_value: false`;
  - QA's `sink_check` on the logged versions finds 0 hits in BOTH passes, every sink;
  - the lease, hold and handoff deletes as in feature 57.
- Only then does feature 57's report get its `B4 live check PASS` line, in a follow-up PR.

## Still open
- An app whose submit handler reads the field after an `await` would get the cleared value. The dev app reads it
  synchronously (the 4a's 3 sign-ins).
- QA re-pins its guard's A01 to the new templateSha256; the console re-vendors the spec.
