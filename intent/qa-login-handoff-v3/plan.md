# Plan: B4 v3

- **Spec:** ./spec.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "同意 v3")
- **Accepted-for:** 1208ab7742b902a08baf2300412f377e494c51d5
- **Status:** accepted

## Files changed
1. `ci-agent/qa_login_handoff_spec.json` (v3)
2. `ci-agent/qa_agent.py` (STEP 1, the admin step, the leak probe), `ci-agent/test_login_handoff.py`, `ci-agent/test_agents.py`
3. CI: `.github/workflows/ui-qa-agent.yml` (`leak_probe`)
4. Docs: `CHANGELOG.md`, `docs/test-reports/feature-57b-qa-login-handoff-v3.md` (new), `docs/test-reports/README.md`
5. SDLC: `intent/qa-login-handoff-v3/{intent,spec,plan}.md`, `.sdlc/active`, `intent/qa-login-handoff/{intent,spec,plan}.md` (→ shipped)

## Order
1. Offline → the 4a (done) → push (the commander's ACK).
   - **The PR's own `ui-qa-agent` run uses main's base `ci-agent` (still v2).** Its admin pass may leak through
     `get_html` again, as run 46280511072 did. The value is rotated dead right after, but it lands in the runtime
     log and Memory: expected, and not the v3 live check. QA's sink check lists the purge candidates for the owner.
2. Merge, then one dispatch with `leak_probe=true`.
3. QA re-pins A01/B12; the console re-vendors.

## Risks
- **An app whose submit handler reads the field later** (after an await) would get the cleared value. The dev app reads
  synchronously, as the 4a shows (3 sign-ins reached the shell).
- The 5 s bound: a slower first request returns `submitted: false` and the agent stops, rather than guessing.
