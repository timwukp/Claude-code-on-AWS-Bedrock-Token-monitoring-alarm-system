# Plan: a QA session id the harness accepts

- **Spec:** ./spec.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-29: "做 (a)(b)(c)", relayed verbatim by the commander, the owner's team lead)
- **Accepted-for:** e061cbeb87d77621cd32bde54b8c4597074c4698
- **Status:** accepted

## Files changed
1. `ci-agent/fixtures/invoke_harness_shape.json` (new), `ci-agent/harness_shape.py` (new)
2. `ci-agent/qa_agent.py` (preflight before the lease; `ParamValidationError` = not started; exit 3/4 and `harness_call`)
3. `ci-agent/invoke_hold.py` (the renewer's lease keeps `owner`; the busy wording), `ci-agent/harness_lock_cli.py`
4. Tests: `ci-agent/test_agents.py` (the fake validates every call), `ci-agent/test_invoke_hold.py`
5. CI: `.github/workflows/ui-qa-agent.yml` (`QA_SESSION_ID`; "Fail check if the harness call failed")
6. Docs: `CHANGELOG.md`, `docs/test-reports/feature-53b-qa-session-id-fix.md` (new), `docs/test-reports/README.md`
7. SDLC: `intent/qa-session-id-fix/{intent,spec,plan}.md`, `.sdlc/active`, `intent/qa-run-lock-and-rotation/{intent,spec,plan}.md` (→ shipped)

## Order
1. Offline: red → green → mutate → gate. 2. The commander's "ACK push-fix" (after the owner's console Run QA).
3. Issue → branch → push (Git Data API) → PR. Its own ui-qa-agent run is the live window. 4. The owner merges.

## Risks
- The fixture can drift from the pinned botocore: the pin test fails when the pin moves.
- (c) depends on botocore raising `ParamValidationError` only before sending; the probe and botocore's own code say so.
