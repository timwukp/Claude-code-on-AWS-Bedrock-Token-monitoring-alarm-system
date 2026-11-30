# Intent: the sign-in script submits and clears, so no read after it finds the password (B4 v3)

- **Slug:** qa-login-handoff-v3
- **Author:** Claude (AI agent)
- **Date:** 2026-11-30
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "同意 v3")
- **Status:** accepted

## Problem
- **B4's first live run (46280511072) leaked the admin password through a read, not through typing.** The v2 script
  filled the form and left it there for the agent to click Sign in. The admin pass ran `get_html` on the sign-in page
  first, and the harness's `get_html` returns input values. QA's sink check: admin 6 hits (runtime log 5, Memory
  events 1); viewer 0 (it never read the page).

## Desired outcome
- **The script signs in by itself:** fill, submit, wait (bounded) until the submit is consumed, clear the password
  field, return `{filled, status, form, field, submitted, cleared}`. When control returns to the agent, the page
  holds no password.
- **The prompt never asks the agent to touch the sign-in page:** no click, no read there.
- **A live check that deliberately does the read that leaked** (`leak_probe`, off by default) and finds nothing.

## Non-goals
- The guard (QA's re-pin of A01/B12), the console (the commander's re-vendor), the IAM removal: their own steps.
