# Plan: qa-broker-log-level

- **Spec:** ./spec.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-12-01, relayed verbatim by the commander, the owner's team lead: "Next sprint", then "先修日志 by your another team mates")
- **Accepted-for:** 34861da3867f9e9fdbd4e6a2a03e7ef42ead9c09
- **Status:** accepted

## Files changed
1. `ci-agent/qa_reset_broker.py`, `ci-agent/test_broker.py`
2. `scripts/verify-qa-broker.sh`, `infra/test/qa-broker-backstop.test.ts`
3. Docs: `CHANGELOG.md`, `docs/test-reports/feature-58b-qa-broker-log-level.md` (new), `docs/test-reports/README.md`
4. SDLC: `intent/qa-broker-log-level/{intent,spec,plan}.md`, `.sdlc/active`

## Order
1. Push (the commander's ACK), then the owner merges.
2. The owner redeploys `Tums-dev-QaBroker` with the kit: precheck, deploy, verify. The rollback is the live code read
   just before.
3. QA reads the backstop after the next 18:30Z.

## Risks
- **This deploy also ships #150's text-only `killSwitch` change** in the broker spec. It's in the broker's asset;
  the request contract is unchanged.
- **More log lines:** about 4 INFO lines per QA run and 3 per backstop. Pennies.
