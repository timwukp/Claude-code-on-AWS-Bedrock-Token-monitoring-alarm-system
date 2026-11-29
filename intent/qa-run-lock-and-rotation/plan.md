# Plan: QA run lock and per-run passwords (feature-53, part 2 of 2)

- **Spec:** ./spec.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-28; re-accepted 2026-11-29 with the hold: "接受並核准", in the session that built it)
- **Accepted-for:** 0eca8fc36e3fc7f45bc991c0deb7e3f8201d7ccc
- **Status:** accepted

## Files changed
1. `ci-agent/harness_lock_cli.py`, and `scripts/verify-qa-broker.sh` (its header now names its one invoke, and it checks
   the function's pool; from the part-1 deploy review)
1b. The CI's own QA admin (owner, 2026-11-28): every CI run rotates the admin password, so CI uses
   `token-monitor-demo/login-creds-qa-admin` (the CI's own QA admin, created by the owner) and the shared
   demo admin login stays for people. The name is in `.github/workflows/ui-qa-agent.yml`,
   `ci-agent/qa_agent.py`'s default, `infra/lib/config/ci.json`, `infra/lib/config/example.env.json` and
   `scripts/verify-qa-broker.sh`. It matches the harness role's existing `login-creds-*` read grant.
2. `ci-agent/qa_agent.py`, `ci-agent/test_agents.py`
2b. The hold (owner, 2026-11-29): `ci-agent/invoke_hold_spec.json`, `ci-agent/invoke_hold.py`,
   `ci-agent/test_invoke_hold.py` (new), used by `ci-agent/qa_agent.py` and `ci-agent/harness_lock_cli.py`
3. CI: `.github/workflows/ui-qa-agent.yml`, `.github/workflows/ci.yml` (runs `test_invoke_hold`)
4. Docs: `CHANGELOG.md`, `docs/test-reports/feature-53-qa-run-lock-and-rotation.md` (new), `docs/test-reports/README.md`
5. SDLC:
   - `intent/qa-run-lock-and-rotation/intent.md`, `intent/qa-run-lock-and-rotation/spec.md`,
     `intent/qa-run-lock-and-rotation/plan.md`
   - `.sdlc/active` (handover from `qa-reset-broker-infra`)
   - `intent/qa-reset-broker-infra/intent.md`, `intent/qa-reset-broker-infra/spec.md`,
     `intent/qa-reset-broker-infra/plan.md` (→ shipped; landed as part 1)

## Order
1. Offline: spec → red → green → mutate.
2. Part 1 merged and deployed; `scripts/verify-qa-broker.sh` passed.
3. The owner accepts this chain against part 1's merge commit.
4. Issue → branch → push (Git Data API) → PR. This PR touches `ui-qa-agent.yml`, so its own `pull_request` run uses
   the base agent and signs in: cancel it before its `qa` job, as on #122 and #130.
5. Before this merges, the owner deploys ops-console main as it is then (now `ba7e346`: #13's lease and broker adoption plus #14's guard reader), with the commander's ACK. Run QA
   then takes the lease and calls the broker itself. `QA_RUN_ENABLED=false` is the console's fallback switch from
   that deploy on (the live console predates it).
6. The live window.

## Risks
- **A broker outage reddens every QA run.** Kill switch: `QA_ROTATION=manual`.
- **A cancelled job may skip the `always()` steps.** A new push no longer cancels a running job
  (`cancel-in-progress: false`); a person still can. Then the lease is not released: it lapses at its hold (after the
  harness timeout) or, with no invocation, after the TTL. The next run's rotate-before covers the password, and the
  optional EventBridge backstop rotates when no lease is held.
- **A held lease blocks the next run for up to 61 minutes** after an invocation that did not end normally. That is
  the point (the harness may still be signed in), and the waiting run says so. Stopping the session early, and
  confirming it stopped, needs a CI-role grant and is a follow-up.
- **A newer push waits instead of replacing the run.** GitHub keeps only the newest pending run per PR, so pushes
  don't pile up; the check reports on the newest commit once its run finishes.
- **The renewer is a background process.** GitHub ends a job's orphan processes only when the job ends, so it lives
  through the QA and Bug-Fix steps. Release stops it explicitly.
- **A lost lease leaves the run's password valid.** Rotate-after is refused then, by design. The report says so
  (UNKNOWN + "password still valid until the next rotation"), and the optional backstop is the safety net (the
  commander re-offers it to the owner).
- **Credentials outlived by the job.** The renewer refreshes its own through OIDC. The always() steps take fresh ones
  first. `qa_agent.py`'s own rotate-after at the end of a long QA step may fail on expired credentials; it only logs,
  and the always() step after it rotates again with fresh ones.
