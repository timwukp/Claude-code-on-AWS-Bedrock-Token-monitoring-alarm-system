# Spec: qa-rotation-manual-wording

- **Intent:** ./intent.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "目标全部收敛"; the commander: "the fix for the stale comment at qa_agent.py:75 … as a small follow-up PR after this one")
- **Status:** signed-off

## Behaviour
- **The report note for `QA_ROTATION=manual`:** "the broker's rotations were skipped (its sign-in handoff was not),
  so rotate the QA passwords by hand after this run".
- **The comment, the workflow comment and `killSwitch`** say the same, and that it is not a kill switch for a broker
  outage.
- **No code path changes:** manual still skips rotate-before and rotate-after, and still issues one handoff per pass.

## Acceptance
`test_manual_rotation_skips_the_broker_and_says_so` asserts:
- the new words, and not "reset broker was skipped";
- 2 handoffs issued.

It is red with main's `qa_agent.py` and green here, on 3.12 and 3.14.
