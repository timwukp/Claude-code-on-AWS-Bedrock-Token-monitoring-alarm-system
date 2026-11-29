# Plan: the QA login handoff (B4)

- **Spec:** ./spec.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-29, relayed verbatim by the commander, the owner's team lead: "采用推荐方案", "agree all , pls do", "选 B")
- **Accepted-for:** 149083c2e0eb72ce9e3c4ce6e7457342a1dc2cbe
- **Status:** accepted

## Files changed
1. `ci-agent/qa_login_handoff_spec.json`, `ci-agent/login_handoff.py`, `ci-agent/test_login_handoff.py` (new)
2. `ci-agent/handoff_store.py`, `ci-agent/qa_login_fixture.py`, `ci-agent/test_login_fixture.py` (new)
3. `ci-agent/qa_reset_broker.py`, `ci-agent/qa_reset_broker_spec.json`, `ci-agent/test_broker.py`
4. `ci-agent/qa_agent.py`, `ci-agent/test_agents.py`
5. CDK: `infra/lib/stacks/qa-broker-stack.ts`, `infra/lib/config/types.ts`, `ci.json`, `example.env.json`,
   `infra/test/qa-broker-stack.test.ts`, `infra/test/qa-handoff-bucket.test.ts` (new), `infra/test/qa-login-fixture.test.ts` (new)
6. CI: `.github/workflows/ci.yml` (runs the new suites), `.github/workflows/ui-qa-agent.yml` (comment)
7. `scripts/verify-qa-broker.sh` (the handoff grants and a handoff no-lease probe)
8. Docs: `CHANGELOG.md`, `docs/test-reports/feature-57-qa-login-handoff.md` (new), `docs/test-reports/README.md`
9. SDLC: `intent/qa-login-handoff/{intent,spec,plan}.md`, `.sdlc/active`, `intent/qa-session-id-fix/{intent,spec,plan}.md` (→ shipped)

## Order
1. Offline: red → green → mutate → gate.
2. Push (the commander's ACK).
3. The owner deploys `Tums-dev-QaBroker` (the commander's ACK). Their untracked dev.json gains `handoffOrigins` (the
   dev app origin) and, for eval_runner, `fixtures` and `fixtureInvokers`. Then `verify-qa-broker.sh dev`.
4. This PR's own ui-qa-agent run is the live check. Its workflow is this PR's, but the agents are main's, so the
   check is the next main run after the merge, scheduled with the commander.
5. After the console has the handoff too: `f53/b4/iam/owner-commands-b4.sh remove` (the owner), then the QA guard.

## Risks
- **Merge before the broker is deployed** makes every QA pass UNKNOWN (no handoff, no sign-in). Deploy first.
- **QA_ROTATION=manual no longer lets a run sign in:** the handoff needs the broker.
- **The early delete depends on the stream's tool_result message;** `finally` deletes regardless, and the 1-day
  expiry is the backstop.
