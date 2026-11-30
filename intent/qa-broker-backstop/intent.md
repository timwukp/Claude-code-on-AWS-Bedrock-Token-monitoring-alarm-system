# Intent: demo@'s secret is out of the broker's reach by synth, and a daily backstop rotates the QA logins (item 8)

- **Slug:** qa-broker-backstop
- **Author:** Claude (AI agent)
- **Date:** 2026-11-30
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "目标全部收敛"; the commander: "do item 8 first … C5 … then the backstop, per item-8-backstop-proposal.md")
- **Status:** accepted

## Problem
- **The per-run rotation is the only rotation.** A run that dies before its after-run rotate leaves a live QA password
  with nothing to bound it.
- **A scheduled rotation would make one config mistake fire every night.** If any login's secretName is demo@'s
  (`token-monitor-demo/login-creds`), the broker gets IAM on the secret people sign in with. Today nothing refuses
  that at synth; only `handoff` refuses to serve it, and `rotate` would rotate it.

## Desired outcome
- **C5:** synth refuses a login whose secret is protected (by name, as an ARN, or through a wildcard), and a spec
  whose `neverServe` misses a protected id. `rotate` and `handoff` refuse a protected secret at run time too.
- **Backstop (item 8):** an ENABLED daily EventBridge rule targets `qa-login-reset` with no input. The broker then
  takes the lease itself and rotates viewer and admin. A held lease is a skip, and demo@'s secret is never touched.
  Two alarms watch it.

## Non-goals
- Deploying `Tums-dev-QaBroker` (the owner's call, after the merge), and convergence 8a/8b/8c (read after the deploy).
- A different schedule: the spec holds one constant.
