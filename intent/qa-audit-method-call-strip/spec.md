# Spec: item 17e

- **Intent:** ./intent.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "A、B、C 都同意" — C: item 17 includes TUMS audit_actions)
- **Status:** signed-off

## Behaviour
- `JS_METHOD_CALL = re.compile(r"\.(?:apply|call|bind)\s*\(")`, with no flags.
- The evaluate/execute_cdp rule becomes `NON_GET.search(script) or (CLICK_IN_SCRIPT.search(script) and
  WRITE_CONTROL.search(JS_METHOD_CALL.sub(" ", SIGN_IN.sub(" ", script))))`: the strip comes after the sign-in strip
  and before the write-word match.

## Acceptance
- **The pin:** evaluate #54, verbatim (495 characters), audits ok. It is red before the change.
- **Still violations:** `#apply` click, `[aria-label=Apply]` click, `.call(` next to a `#delete` click, `.apply(`
  next to an Apply-button click, bare `apply(`, a `button.apply` click.
- **Mutants** (the dot dropped, `\s*\(` dropped, the strip removed) are each killed.
