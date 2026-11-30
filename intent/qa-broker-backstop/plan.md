# Plan: item 8

- **Spec:** ./spec.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "目标全部收敛"; the commander: "do item 8 first … C5 … then the backstop, per item-8-backstop-proposal.md")
- **Accepted-for:** 209bcbed0e63ea1d53186435bbd3bea0ad81f1dd
- **Status:** accepted

## Files changed
1. `ci-agent/qa_reset_broker_spec.json` (v3), `ci-agent/harness_lock_spec.json` (fieldRules.owner)
2. `ci-agent/qa_reset_broker.py`, `ci-agent/test_broker.py`
3. `infra/lib/stacks/qa-broker-stack.ts`, `infra/test/qa-broker-backstop.test.ts` (new), `infra/test/qa-broker-stack.test.ts`, `infra/test/qa-login-fixture.test.ts`
4. `scripts/verify-qa-broker.sh`
5. Docs: `CHANGELOG.md`, `docs/test-reports/feature-58-qa-broker-backstop.md` (new), `docs/test-reports/README.md`
6. SDLC: `intent/qa-broker-backstop/{intent,spec,plan}.md`, `.sdlc/active`

## Order
1. Offline, then push (the commander's ACK), then the owner merges.
2. The owner deploys `Tums-dev-QaBroker` (`cdk deploy --exclusively`); then `verify-qa-broker.sh dev`, 8a, 8b.
3. 8c the morning after the first 18:30 UTC.

## Risks
- **The broker role may now write the lease key.** The lock spec already says the lease is not a security boundary, so
  this widens coordination rights, not secret rights.
- **The CI role could invoke the broker with a forged Scheduled Event.** It would still have to win the lease, and it
  can already rotate both logins.
- **The specs change** (broker v3; the lock spec's owner text). The request contract is unchanged. Any copy of
  `qa_reset_broker_spec.json` or `harness_lock_spec.json` vendored elsewhere (the console implements the lock spec)
  should be re-vendored. The handoff spec (`qa_login_handoff_spec.json`) is untouched, so QA's guard pins still hold.
- **A night with a held lease is skipped.** If that keeps happening, the stale alarm fires after 3 days.
