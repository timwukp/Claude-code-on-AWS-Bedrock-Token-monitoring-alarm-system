# Plan: qa-rotation-manual-wording

- **Spec:** ./spec.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "目标全部收敛"; the commander: "the fix for the stale comment at qa_agent.py:75 … as a small follow-up PR after this one")
- **Accepted-for:** 09957e41be70c80ce3912d4f6d3dc8c7e59b6bdd
- **Status:** accepted

## Files changed
1. `ci-agent/qa_agent.py` (the comment at line 75 and the manual-rotation report note), `ci-agent/test_agents.py`
2. `ci-agent/qa_reset_broker_spec.json` (`killSwitch` text only)
3. `.github/workflows/ui-qa-agent.yml` (a comment)
4. `CHANGELOG.md`; SDLC: `intent/qa-rotation-manual-wording/{intent,spec,plan}.md`, `.sdlc/active`

## Risks
- **The broker spec's sha changes** (text only) from `b6c10b93…` to `4242580f…`. The console re-vendors (the commander).
