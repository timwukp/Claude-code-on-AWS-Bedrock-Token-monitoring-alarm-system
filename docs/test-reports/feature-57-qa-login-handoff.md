# Feature 57 (B4) — the QA login never enters the UI agent's context

- **Chain:** `intent/qa-login-handoff/` · **Branch:** `feat/qa-login-handoff` off `main@149083c` · **Issue:** #139 · **PR:** #140
- **Origin:** the password-exposure proposal (option 2, "采用推荐方案"), with the reset broker issuing the handoff ("选 B")
- **Date:** 2026-11-29
- **Verdict:** PASS, offline and live (run 46330665249, with v3 from feature 57b; below)

## What this report has to say plainly
- **Before this change every UI QA run put the plaintext QA password into the model's context.** The agent read it from
  Secrets Manager in `shell` and typed it. QA's sink check counted 18 hits per pass (runtime logs 15, Memory events 3),
  and Memory's long-term strategies had extracted it into facts (purged by the owner).
- **Now the agent signs in without seeing it.**
  - Before each pass the reset broker writes the current login to a dedicated bucket and returns a 300 s presigned GET.
  - The prompt carries one fixed script, which fetches it, fills the form and returns `{filled, status, form, field}`.
  - The object is deleted once the script's tool result has arrived, and again when the pass ends.
- **The CI role gets nothing new.** The broker (option B) holds every grant; the CI runner never holds the password.
- **Found on the way:**
  - The harness execution role's `login-creds-*` grant also matched the shared demo admin's secret. The commander has
    added an explicit Deny on it (`DenyDemoLoginSecret`, 13:42Z).
  - The role's whole secret read is removed later by a staged kit (`f53/b4/iam/owner-commands-b4.sh`), after the
    console uses the handoff too.
  - botocore's default S3 presign is **SigV2**: an absolute `Expires` and no `X-Amz-Expires`, so 300 s couldn't be
    enforced from the URL. Proven offline with the real botocore 1.43.120. Both functions now build their S3 client with
    `signature_version="s3v4"`, and a test pins it.
- **The 4a probe (13:13Z) settled the two open points:**
  - the harness browser's `evaluate` awaits a Promise (`{"awaited": 42}`);
  - a presigned S3 GET works by `fetch` from the dev app origin (`{"status": 200}`).
  - It used one invocation and a throwaway bucket, and cleaned up with proof.

## Changes
| File | Change |
|---|---|
| `ci-agent/qa_login_handoff_spec.json`, `login_handoff.py` (new) | v2 script: the user field from `email`, then `username` (the Harness demo page), then `type=email`; the URL pattern; `script_for` and `is_handoff_script` (hash after restoring the placeholder; no `\` or `"` in the URL) |
| `ci-agent/qa_reset_broker.py`, `qa_reset_broker_spec.json` (v2), `handoff_store.py` (new) | `handoff` (rotate's checks, `neverServe` = the shared demo admin's secret, AWSCURRENT, a run-tagged object, `{ok, url, key, versionId}`); `release-handoff` (by tag, no lease, an absent object is ok); SigV4 |
| `ci-agent/qa_login_fixture.py` (new) | Named non-secret fixtures for eval_runner, through the same store; no secret or Cognito grant; no lease |
| `ci-agent/qa_agent.py` | STEP 0/1 name no secret store and carry the script. One broker handoff per pass, deleted after its tool result and in `finally`. No handoff means no invocation (UNKNOWN). The versionId is printed. The audit's new rules (below) |
| `infra/lib/stacks/qa-broker-stack.ts`, config | The handoff bucket (BPA, SSE-S3, TLS-only, CORS GET from `handoffOrigins` only, 1-day expiry, no versioning); the broker's `handoff/*` grant; `qa-login-fixture` with a resource policy for `fixtureInvokers` (none by default); the CI policy unchanged |
| `scripts/verify-qa-broker.sh` | The handoff grants simulated, and a `handoff` no-lease probe |
| `.github/workflows/ci.yml` | Runs `test_login_handoff` (node DOM stub) and `test_login_fixture` |
| Tests | `test_login_handoff.py`, `test_login_fixture.py` (new); `test_broker.py` (handoff, release, leak, SigV4; its stale admin→demo@ fixture fixed); `test_agents.py` (the provider, the stream trigger, the login fixture now uses the handoff); infra `qa-handoff-bucket.test.ts`, `qa-login-fixture.test.ts` (new) |

**The audit's new rules** (the same ids as QA's guard draft):
- a typed password, `password|passwd|pwd` (B11);
- a non-handoff script naming a password field (B12);
- any tool input naming secretsmanager / GetSecretValue / login-creds (S03);
- the presigned URL in any input but the exact script, e.g. a shell `curl` (H01);
- the exact script is allowed in both passes (A01).

## Red (each new test fails before the change)
| Run | Result |
|---|---|
| The final tests on main `149083c`, with only the new modules and specs added | 130 red of 272 (7 FAIL, 123 ERROR). The semantic reds: the prompt (2), the audit (6), the broker's handoff (7), its leak and refusal tests (11), the provider (2), the stream trigger (2). The rest are the `main()` tests, which now inject a handoff provider that main's code lacks |
| `infra/` on main | `TS2305`: no `HANDOFF_PREFIX` / handoff bucket / fixture exports |
| The IAM kit's `verify` before removal (read-only) | Fails as expected: the exec role is allowed on viewer and qa-admin; demo@ is explicitDeny since 13:42Z |

## Green
| Gate | Result |
|---|---|
| `python3 -m unittest test_login_handoff test_login_fixture test_agents test_broker test_invoke_hold test_harness_lock`, 3.12.12 and 3.14.7 | 275 of 275 on both |
| `npm test` in `infra/` (`tsc --noEmit` clean) | 78 of 78 |
| The real botocore 1.43.120, offline | The default presign is SigV2 (rejected by the URL pattern); SigV4 matches; `ExpiresIn=301` is rejected |
| SDLC gate, `--require-active`, against `149083c` | Passes: the approval is bound to base `149083c`; all 15 source files are named in the plan |

## Mutation
| Set | Result |
|---|---|
| Python, 36 mutants: the script matcher (pattern, backslash, hash, fetch literal), the secret-store and password rules, each audit rule and the handoff exemption, the prompt, the per-pass delete and the no-handoff path, the early-delete trigger (never, or at tool use), the provider's refusal, the broker (lease, `neverServe`, AWSPENDING, a leaky reply, lease-gated release, the default signature), the store (tag, tag compare, absent object, key shape, run id, expiry), the fixture (caller content, config, signature) | 35 killed. 1 equivalent: "two fetches allowed", because a second `fetch` changes the text, so the template hash refuses it anyway. Three survivors of the first pass each got a direct test: `build_prompt`'s refusal, the store's key check (the fixture's only guard), the run-id check (tag injection) |
| CDK, 15 mutants: CORS `*`, the origin check, BPA, TLS-only, the expiry, versioning, the broker grant widened to the bucket, the broker env or asset missing, a CI-role bucket grant, a secret grant on the fixture role, unchecked invokers or fixtures, an open invoke permission, the fixture asset shipping everything | 15 of 15 killed |

## Deploy and live check (after the push, each with the commander's ACK)
1. The owner adds `qaBroker.handoffOrigins` (the dev app origin) to the untracked `dev.json`, and, for eval_runner,
   `fixtures` and `fixtureInvokers`. Then `npx cdk deploy Tums-dev-QaBroker --exclusively --context env=dev`, and
   `./scripts/verify-qa-broker.sh dev`.
2. After the merge: one CI QA run. Pass means:
   - each pass logs `secret version <id>` and signs in, `filled: true`;
   - QA's `sink_check` on those versions finds 0 hits in the runtime logs, Memory, evaluations, insights and spans;
   - the URL is 403/404 afterwards;
   - the lease and hold items as before.
3. Then the Ops Console (the commander's) adopts the handoff, then `owner-commands-b4.sh remove` and `verify`, then QA's
   guard.

## Live check result (2026-11-30)
B4 live check PASS: sink_check 0 hits — run 46330665249 (workflow_dispatch, leak_probe=true, main c42a206), viewer version 49873887-807f-474f-abfd-5fd72963187b, admin version 70adecb4-8cec-4fe2-ad06-b4100f8ffc25; QA per sink, each version: runtime logs 0, insights 0, Memory events 0, Memory records 0, spans 0; shape mode 0; positive control "get_html" viewer 376 + 5, admin 119 + 8

- **Two runs were needed.** The first, 46280511072 (v2), failed check (f): the admin pass's `get_html` read the filled
  form (6 hits). v3 (feature 57b, #142) submits and clears the field in the script. Run 46330665249 is the v3 check.
- **Each pass:**
  - logged its secret version;
  - the script returned `filled`, `submitted` and `cleared` all true;
  - the leak probe (one `get_html` right after the script) reported `signin_read_has_value: false`;
  - no typing, readonly ok, and the admin pass made no click.
- **Cleanup:**
  - both handoffs were deleted after the script ran, and the handoff bucket held 0 objects afterwards, so any URL from
    the run returns 403/404;
  - both logins were rotated with sign-out;
  - the lease was released, and the shared demo admin's secret is unchanged (2026-11-28T01:46:17Z).
- **QA read at end + 15 min:**
  - each pass's one `get_html` result was logged (1097 characters) and scanned;
  - spans: the 2 expected sessions, with nothing after the end.
- **The job itself is red on app findings only** (7 findings, no fix pushed). These are not part of B4.
- PR #142's own run (46285166725, still v2 on main) also scanned 0, because its admin pass ran no `get_html`. It is
  not counted.

## Still open
- The early delete waits for the stream's `tool_result` message, a shape seen in the August capture and in today's
  event-kind logs. `finally` deletes regardless, and the 1-day expiry is the backstop.
- With `QA_ROTATION=manual` a run can no longer sign in: the handoff needs the broker.
- Features 54–56 (not merged) need this merged into their trees.
