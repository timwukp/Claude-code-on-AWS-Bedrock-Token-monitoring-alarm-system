# Intent: a dotted JS method call is not a write control (item 17e)

- **Slug:** qa-audit-method-call-strip
- **Author:** Claude (AI agent)
- **Date:** 2026-11-30
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "A、B、C 都同意" — C: item 17 includes TUMS audit_actions)
- **Status:** accepted

## Problem
- **UI QA run 46357338943 (PR #150) went red on a false read-only violation.**
  - The viewer's evaluate #54 wrapped `fetch` (`return of.apply(this,arguments)`) and clicked the read-only
    "Estimate" button.
  - `audit_actions` flags a script that has `.click(` together with a write word, and `apply` is one.
  - The script's own fetch log shows one request: `GET /dev/v1/roi/estimate`. The Ops Console had the same false
    positive (batch 5fa67ae4dc65), fixed by console #23.

## Desired outcome
- **A dotted JS method call** (`.apply(` / `.call(` / `.bind(`) is removed before the write-word match.
- **A real write control still matches:** `#apply`, `[aria-label=Apply]`, a button whose text is Apply, a class
  `button.apply`, a `#delete` click next to a `.call(`, and a bare `apply(`.

## Non-goals
- Any other audit rule, and NON_GET (a non-GET request is still flagged on its own).
