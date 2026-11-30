# Intent: QA_ROTATION=manual is described as what it is since B4

- **Slug:** qa-rotation-manual-wording
- **Author:** Claude (AI agent)
- **Date:** 2026-11-30
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "目标全部收敛"; the commander: "the fix for the stale comment at qa_agent.py:75 … as a small follow-up PR after this one")
- **Status:** accepted

## Problem
- **Four places call `QA_ROTATION=manual` the kill switch for a broker outage:** `qa_agent.py:75`, the report note
  qa_agent.py writes for a manual run ("the reset broker was skipped"), the `ui-qa-agent.yml` comment above the
  lease step, and `killSwitch` in `qa_reset_broker_spec.json`.
- **None of them is true since B4.** Every pass signs in through the broker's handoff. Manual skips only the
  rotations, so with the broker down no pass can sign in either way.

## Desired outcome
- **All four say that manual skips only the broker's rotations** and is not a kill switch for a broker outage.
- **A test pins the report note:** it names the skipped rotations and says the handoff wasn't skipped.

## Non-goals
- Any behaviour change, and a real kill switch for a broker outage (there is none: without the broker there is no
  sign-in).
