# Spec: B4 v3

- **Intent:** ./intent.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-11-30, relayed verbatim by the commander, the owner's team lead: "同意 v3")
- **Status:** signed-off

## Behaviour
1. `ci-agent/qa_login_handoff_spec.json` v3. The script:
   - fills the user and password fields (as v2);
   - submits through the form's submit button, else `requestSubmit`;
   - waits at most `submitWaitMs` (5000) until the submit is consumed: the app's first `fetch`/XHR after it (a
     temporary wrapper, restored in `finally`), or the password field leaving the page;
   - then clears the password field and returns `{filled, status, form, field, submitted, cleared}`.
   - The app's submit handler reads the password synchronously, so clearing afterwards doesn't change the sign-in.
   - templateSha256 `156d9d38…`.
2. `qa_agent.py` STEP 1: don't read the sign-in page, don't click Sign in; run the script once; STOP if `filled`,
   `submitted` or `cleared` is false. The admin step allows no click, and `get_text`/`get_html` never on the sign-in
   page.
3. `leak_probe` (workflow_dispatch input, default false) sets `QA_LEAK_PROBE=1`. The prompt then asks for ONE
   `get_html` right after the script, reported only as `signin_read_has_value` (password inputs only).

## Acceptance
- **Unit:** the DOM stub runs a successful sign-in, a wrong password, the username page, no auth request (the bounded
  wait) and no submit control. Each asserts the app got the password, the return holds none, the DOM holds none after,
  and fetch/XHR are restored. They are red on v2.
- **4a (done 2026-11-29 16:13Z):** 3 real sign-ins reached the shell with nothing left to read; a wrong password was
  refused. QA: 0 hits in every sink for both versions and for the wrong-password literal (positive control 144 + 6).
- **Live:** one CI run with `leak_probe=true`: QA's sink_check 0 in BOTH passes, every sink.
