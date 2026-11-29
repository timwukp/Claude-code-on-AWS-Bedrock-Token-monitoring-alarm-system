# Spec: the QA login handoff

- **Intent:** ./intent.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-29, relayed verbatim by the commander, the owner's team lead: "采用推荐方案", "agree all , pls do", "选 B")
- **Status:** signed-off

## Behaviour
1. `ci-agent/qa_login_handoff_spec.json` (v2): the one sign-in script (template, placeholder, sha256), the URL
   pattern (SigV4, `X-Amz-Expires` <= 300, `handoff/<32 hex>.json`), the user and password field selectors, and the
   forbidden strings. `ci-agent/login_handoff.py` builds and recognises the script.
2. The reset broker (`qa_reset_broker_spec.json` v2):
   - `handoff {secret, runId}` uses rotate's lease and secret checks. It never serves the shared demo admin's
     secret (`neverServe`). It reads AWSCURRENT, writes `{email, password}` tagged `runId`, and replies
     `{ok, url, key, versionId}`, never the password.
   - `release-handoff {key, runId}` deletes the object only if its `runId` tag matches; no lease needed; an absent
     object is a success.
   - Its S3 client is SigV4: botocore's default S3 presign is SigV2.
3. `ci-agent/handoff_store.py` holds the write/presign/release logic both functions use.
4. `qa_agent.py`:
   - STEP 0/1 name no secret store and carry the script.
   - One handoff per pass, deleted once its tool result has arrived and again in `finally`.
   - No handoff means no invocation for that pass (UNKNOWN).
   - It prints the secret versionId.
   - The audit flags: a typed password (password|passwd|pwd), a script naming a password field, any input naming
     secretsmanager/GetSecretValue/login-creds, and a presigned S3 URL outside the exact script. The exact script is
     allowed in both passes.
5. `qa-login-fixture` serves NAMED fixtures from its config (`{email, password}` each), through the same store. Its
   role has no secret or Cognito grant; it checks no lease; invocation is a resource policy for configured principals
   (none by default).
6. CDK (`Tums-<env>-QaBroker`):
   - the handoff bucket: BPA, SSE-S3, TLS-only, CORS GET from `qaBroker.handoffOrigins` only, a 1-day expiry, no
     versioning;
   - the broker role: Put/Get/Delete (+ tagging) on `handoff/*`;
   - the CI role: unchanged.

## Acceptance
- **Unit:** `python3 -m unittest test_agents test_broker test_harness_lock test_invoke_hold test_login_handoff test_login_fixture`
  on 3.12 and 3.14 (the handoff script runs under node with a DOM stub and a canary), and `npm test` in `infra/`.
  New tests are red on main `149083c`; every new guard has a killing mutant.
- **SDLC gate** against `149083c`.
- **Live:**
  - after the QaBroker deploy, `verify-qa-broker.sh`, then this PR's own ui-qa-agent run;
  - QA's `sink_check` on that run's rotate-before versionId: 0 hits in the runtime logs, Memory, evaluations,
    insights and spans;
  - the presigned URL 403 or 404 afterwards.
