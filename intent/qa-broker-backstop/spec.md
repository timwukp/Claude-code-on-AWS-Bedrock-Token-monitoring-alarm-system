# Spec: item 8

- **Intent:** ./intent.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "目标全部收敛"; the commander: "do item 8 first … C5 … then the backstop, per item-8-backstop-proposal.md")
- **Status:** signed-off

## Behaviour
1. `qa_reset_broker_spec.json` v3:
   - `protectedSecretIds: ["token-monitor-demo/login-creds"]`;
   - checkOrder gains "protected" before the password policy;
   - a `backstop` block: trigger, schedule `cron(30 18 * * ? *)`, owner `backstop:<event id>`, runId
     `backstop-<event id>`, secrets `["viewer", "admin"]`, signOut, waitSeconds 0, onBusy, onFailure, retries,
     alarms.
2. **`qa_reset_broker.py`:**
   - `is_protected()` matches a name, or a full ARN whose name is protected. A plain name is compared whole, so
     `login-creds-viewer` is not demo@'s;
   - `handle()` refuses a protected secret for rotate and handoff with `forbidden-secret`;
   - `backstop()`:
     - acquires the lease with `HarnessLock` (no wait);
     - rotates the spec's secrets with the unchanged `handle()`, stopping before any rotation once the lease is lost;
     - releases with IfMatch;
     - a held lease is a skip, and any failure raises `BackstopFailed` with names and codes only;
   - `lambda_handler` sends a Scheduled Event to `backstop()`; every other event goes to `handle()`.
3. **`harness_lock_spec.json`:** `fieldRules.owner` names `backstop:<EventBridge event id>` (docs only).
4. **`qa-broker-stack.ts`:**
   - `checkProtectedSecrets()` at synth;
   - `HoldTheLeaseForTheBackstop`: s3:PutObject and s3:DeleteObject on the lease key only;
   - the rule `qa-login-reset-backstop` (the spec's cron, one target, no input, retries 0);
   - async invoke retries 0;
   - the alarms `…-errors` (Errors ≥ 1 in a day) and `…-stale` (no "backstop rotated" for 3 days, missing data
     breaching), both to `bedrock-security-alerts-<env>`.
5. **`verify-qa-broker.sh`:**
   - the lease write and delete are allowed, `locks/other.json` is denied, and GetSecretValue on demo@ is
     implicitDeny;
   - the rule is ENABLED on the cron, with exactly one target, the broker, and no input.

## Acceptance
- Python P1–P8 and the protected-secret tests, red on main and green here, on 3.12 and 3.14.
- CDK C1–C7, including the synth refusals and the real viewer name passing, red on main and green here; `tsc` clean.
- Mutants: every guard is shown to discriminate.
- **After the deploy (the owner's), read live:**
  - 8a: the rule is ENABLED, with one target and no input;
  - 8b: demo@'s LastChangedDate is still 2026-11-28T01:46:17Z;
  - 8c, the next morning: a "backstop rotated" log line, and viewer and qa-admin changed after the fire time.
