# Intent: the QA login never enters the UI agent's context (B4)

- **Slug:** qa-login-handoff
- **Author:** Claude (AI agent)
- **Date:** 2026-11-29
- **Accepted-by:** Tim WU (2026-11-29, relayed verbatim by the commander, the owner's team lead: "采用推荐方案", "agree all , pls do", "选 B")
- **Status:** accepted

## Problem
- **Every UI QA run puts the plaintext QA password into the model's context.** STEP 0 had the agent read it from
  Secrets Manager in `shell` and type it. From there it reaches the runtime logs, AgentCore Memory (QA's sink check
  found it extracted into long-term facts) and anything derived from them. Rotation only bounds how long a copy works.
- **The harness execution role can read all three login secrets**, the shared demo admin's included, because its grant
  is `login-creds-*`.

## Desired outcome
- **The agent signs in without seeing the password.** Before each pass the reset broker (option B) writes the current
  login to a dedicated bucket and returns a 300 s presigned GET. The prompt carries one fixed script
  (`ci-agent/qa_login_handoff_spec.json`) that fetches it, fills the form and returns only `{filled, status, form, field}`.
  The object is deleted after the script's result and again when the pass ends.
- **The CI role gets nothing new.** It only invokes the broker, as today.
- **The audit reddens any other route to the login**: a typed password, a tool input naming the secret store, the URL
  outside the exact script.
- **eval_runner's golden tests sign in the same way**, from named, non-secret fixtures (`qa-login-fixture`).
- Later, with the owner: remove the execution role's `QaLoginSecretAccess` (staged kit), and deploy QA's guard rules.

## Non-goals
- The Ops Console's Run QA (the commander's repo), the Harness guard (the QA session's), eval_runner (the commander's).
