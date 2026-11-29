"""B4 (qa-login-handoff): the QA login password never enters the UI agent's context (run: python3 -m unittest
test_login_handoff). The script shape is in qa_login_handoff_spec.json. Test 2 runs the script under node with a DOM
stub; the CI job that runs these tests has node (setup-node), so a missing node is a failure, not a skip."""
import json
import os
import shutil
import subprocess
import sys
import types
import unittest

os.environ.setdefault("AWS_ACCOUNT_ID", "111122223333")
for name in ("boto3", "botocore", "botocore.config"):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules["botocore.config"].Config = object  # type: ignore[attr-defined]
sys.modules["boto3"].client = lambda *a, **k: None  # type: ignore[attr-defined]

import login_handoff as lh  # noqa: E402
from qa_agent import audit_actions, build_prompt  # noqa: E402

URL = ("https://tums-qa-handoff-111122223333.s3.amazonaws.com/handoff/0123456789abcdef0123456789abcdef.json"
       "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AKIAEXAMPLE%2F20261129%2Fus-east-1%2Fs3%2Faws4_request"
       "&X-Amz-Date=20261129T131357Z&X-Amz-Expires=300&X-Amz-SignedHeaders=host&X-Amz-Signature=abc123")
CANARY = "Canary-Pa55word-QAx!"


def browser(kind, **fields):
    return {"tool": "browser", "input": {"browser_input": {"action": {"type": kind, **fields}}}}


def prompts():
    kw = dict(region="us-east-1", bucket="b", run_prefix="pr-1", handoff_script=lh.script_for(URL))
    return {"viewer": build_prompt("viewer", **kw),
            "admin": build_prompt("admin", admin_pages=["https://app.example/settings"], **kw)}


class SpecTest(unittest.TestCase):
    def test_the_template_hash_is_pinned(self):
        import hashlib
        self.assertEqual(hashlib.sha256(lh.SPEC["template"].encode()).hexdigest(), lh.SPEC["templateSha256"])
        self.assertEqual(lh.SPEC["template"].count(lh.SPEC["placeholder"]), 1)
        self.assertLessEqual(lh.SPEC["expiresSeconds"], 300)
        self.assertEqual(lh.SPEC["version"], 3)  # v3: submit, then clear (live run 46280511072); v2: email or username
        self.assertEqual(lh.SPEC["returnKeys"], ["filled", "status", "form", "field", "submitted", "cleared"])
        self.assertEqual(lh.SPEC["userFieldSelectors"], ["input[name='email']", "input[name='username']", "input[type='email']"])
        for sel in lh.SPEC["userFieldSelectors"] + lh.SPEC["passwordFieldSelectors"]:
            self.assertIn(sel, lh.SPEC["template"])

    def test_script_for_only_takes_a_handoff_url(self):
        self.assertTrue(lh.is_handoff_script(lh.script_for(URL)))
        for bad in (URL.replace("X-Amz-Expires=300", "X-Amz-Expires=301"), URL.replace("/handoff/", "/reports/"),
                    URL.replace("s3.amazonaws.com", "evil.example"), URL + '"); alert(1); ("', "http" + URL[5:]):
            with self.assertRaises(ValueError, msg=bad):
                lh.script_for(bad)

    def test_a_url_with_a_backslash_is_not_a_handoff(self):
        # QA review: a URL ending in a backslash escapes fetch's closing quote yet the rest still hashes to the template.
        s = lh.SPEC["template"].replace(lh.SPEC["placeholder"], URL + "\\")
        self.assertFalse(lh.is_handoff_script(s))
        with self.assertRaises(ValueError):
            lh.script_for(URL + "\\")

    def test_a_changed_script_is_not_the_handoff(self):
        s = lh.script_for(URL)
        changed = s.replace('p.value === ""}', 'p.value === "", c}')
        self.assertNotEqual(changed, s)  # the edit must really change the script, or this test proves nothing
        for bad in (changed,
                    s + ";", s.replace("set(p, c.password)", "set(p, c.password); console.log(c)")):
            self.assertFalse(lh.is_handoff_script(bad), bad[-60:])
        self.assertFalse(lh.is_handoff_script("document.title"))


class PromptTest(unittest.TestCase):
    """Proposal test 1: the prompt names no secret and carries exactly one handoff script."""
    def test_no_secret_read_and_exactly_one_handoff(self):
        for persona, p in prompts().items():
            for bad in ("get_secret_value", "secretsmanager", 'print(c["password"])', "SecretId", "login-creds"):
                self.assertNotIn(bad, p, (persona, bad))
            self.assertEqual(p.count("(async () => { const r = await fetch("), 1, persona)
            self.assertIn(lh.script_for(URL), p, persona)
            self.assertIn("evaluate", p[p.index("STEP 0"):p.index("STEP 2")], persona)

    def test_step_1_says_no_read_and_no_click_and_names_submitted_and_cleared(self):
        # v3 (live run 46280511072): nothing between the script and the app shell may read the sign-in page.
        for persona, p in prompts().items():
            step1 = p[p.index("STEP 1"):p.index("STEP 2")]
            self.assertIn("Do not read the", step1, persona)
            self.assertIn("do not click Sign in", step1, persona)
            for k in ('"submitted"', '"cleared"'):
                self.assertIn(k, step1, persona)
            self.assertNotIn("LEAK PROBE", p, persona)  # off by default

    def test_the_admin_step_allows_no_click_and_no_read_of_the_sign_in_page(self):
        admin = prompts()["admin"]
        allowed = admin[admin.index("Browser actions allowed in this pass:"):]
        allowed = allowed[:allowed.index("\n\n") if "\n\n" in allowed else None]
        self.assertIn("No typing, no click", allowed)
        self.assertIn("never on the sign-in page", allowed)
        self.assertNotIn("click (", allowed)

    def test_the_leak_probe_is_one_read_reported_as_a_boolean(self):
        kw = dict(region="us-east-1", bucket="b", run_prefix="pr-1", handoff_script=lh.script_for(URL), leak_probe=True)
        for p in (build_prompt("viewer", **kw), build_prompt("admin", admin_pages=["https://app.example/settings"], **kw)):
            probe = p[p.index("LEAK PROBE"):p.index("STEP 2")]
            self.assertIn("get_html ONCE", probe)
            self.assertIn('"signin_read_has_value"', probe)
            self.assertIn("Do not copy its content", probe)
            # 4a (16:13Z): "any input" counted the email field that stays after a failed sign-in; password inputs only.
            self.assertIn("password input (type=password)", probe)

    def test_build_prompt_refuses_anything_but_the_handoff_script(self):
        for bad in ("document.title", lh.script_for(URL) + ";", ""):
            with self.assertRaises(ValueError, msg=bad[-30:]):
                build_prompt("viewer", region="us-east-1", bucket="b", run_prefix="p", handoff_script=bad)

    def test_the_prompt_says_not_to_type_the_password(self):
        for persona, p in prompts().items():
            step = p[p.index("STEP 0"):p.index("STEP 2")]
            self.assertIn("Do not type", step, persona)


class ScriptUnderDomTest(unittest.TestCase):
    """Proposal test 2, v3: under a DOM stub with an app-like submit handler, the script fills the form, submits it
    itself, waits (bounded) until the submit has been consumed (the app's auth request started, or the form left the
    page), then clears the password field. It returns no credential, and leaves no password in the DOM for a later
    read (live run 46280511072: an admin get_html after a v2 fill echoed the password)."""
    STUB = r"""
const out = {authBodies: [], events: []};
class Event { constructor(t, o) { this.type = t; this.bubbles = !!(o && o.bubbles); } }
const proto = {}; Object.defineProperty(proto, "value", {set(v) { this._v = v; }, get() { return this._v === undefined ? "" : this._v; }, configurable: true});
globalThis.HTMLInputElement = function () {}; HTMLInputElement.prototype = proto;
globalThis.Event = Event; globalThis.window = globalThis;
const attached = new Set();
const mk = (n, t) => { const el = Object.create(proto); el.name = n; el.type = t; el.dispatchEvent = (e) => out.events.push([n || t, e.type]); attached.add(el); return el; };
const user = MODE === "username" ? mk("username", "text") : mk("email", "email");
const pw = mk("password", "password");
const handler = () => {  // the app reads the form synchronously at submit, like a React onSubmit
  const body = {u: user.value, p: pw.value};
  if (MODE === "noauth") return;
  setTimeout(async () => {
    await window.fetch("https://cognito-idp.example/auth", {body: JSON.stringify(body)});
    out.authBodies.push(body);
    if (MODE !== "wrong") setTimeout(() => { attached.delete(user); attached.delete(pw); }, 30);  // signed in: the form goes
  }, 20);
};
const button = {click: () => { out.clicked = true; handler(); }};
const form = {querySelector: (s) => (MODE === "nobutton" || MODE === "requestsubmit" ? null : (/submit/.test(s) ? button : null)),
              requestSubmit: MODE === "nobutton" ? undefined : () => { out.requestSubmitted = true; handler(); }};
user.form = form; pw.form = form;
globalThis.document = {
  querySelector: (s) => { const m = /input\[(name|type)='(\w+)'\]/.exec(s); if (!m) return null;
    return [user, pw].find((x) => attached.has(x) && (m[1] === "name" ? x.name : x.type) === m[2]) || null; },
  contains: (el) => attached.has(el)};
class XHR { send() { out.xhr = true; } } globalThis.XMLHttpRequest = XHR;
const appFetch = async (u, o) => (String(u).includes("/handoff/")
  ? {ok: true, status: 200, json: async () => ({email: "qa@example.test", password: CANARY})}
  : {ok: true, status: 200, json: async () => ({})});
globalThis.fetch = appFetch;
const t0 = Date.now();
Promise.resolve(eval(SCRIPT)).then((ret) => setTimeout(() => {
  console.log(JSON.stringify({ret, ms: Date.now() - t0, pwInDom: attached.has(pw) ? pw.value : null,
    authBodies: out.authBodies, fetchRestored: globalThis.fetch === appFetch, sendRestored: XHR.prototype.send.name === "send",
    clicked: !!out.clicked, requestSubmitted: !!out.requestSubmitted}));
}, 120));
"""

    def run_node(self, mode):
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required (the CI job has setup-node)")
        js = (f"const MODE = {json.dumps(mode)}; const CANARY = {json.dumps(CANARY)}; "
              f"const SCRIPT = {json.dumps(lh.script_for(URL))};\n" + self.STUB)
        r = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def assert_safe(self, res):
        self.assertNotIn(CANARY, json.dumps(res["ret"]))
        self.assertIn(res["pwInDom"], (None, ""))  # gone with the form, or cleared: nothing for a later get_html
        self.assertTrue(res["fetchRestored"] and res["sendRestored"])

    def test_a_sign_in_is_filled_submitted_and_cleared(self):
        res = self.run_node("ok")
        self.assertEqual(res["ret"], {"filled": True, "status": 200, "form": True, "field": "email",
                                      "submitted": True, "cleared": True})
        self.assertEqual(res["authBodies"], [{"u": "qa@example.test", "p": CANARY}])  # the app still got the password
        self.assertTrue(res["clicked"])
        self.assert_safe(res)

    def test_a_wrong_password_leaves_an_empty_field_on_the_form(self):
        res = self.run_node("wrong")
        self.assertEqual((res["ret"]["submitted"], res["ret"]["cleared"]), (True, True))
        self.assertEqual(res["pwInDom"], "")
        self.assertEqual(len(res["authBodies"]), 1)
        self.assert_safe(res)

    def test_the_username_page(self):
        res = self.run_node("username")
        self.assertEqual((res["ret"]["field"], res["ret"]["submitted"], res["ret"]["cleared"]), ("username", True, True))
        self.assert_safe(res)

    def test_no_auth_request_waits_a_bounded_time_then_clears(self):
        res = self.run_node("noauth")
        self.assertEqual((res["ret"]["submitted"], res["ret"]["cleared"]), (False, True))
        self.assertGreaterEqual(res["ms"], 4900)
        self.assertLess(res["ms"], 8000)
        self.assertEqual(res["pwInDom"], "")
        self.assert_safe(res)

    def test_a_form_without_a_submit_button_is_submitted_by_request_submit(self):
        res = self.run_node("requestsubmit")
        self.assertEqual((res["ret"]["submitted"], res["ret"]["cleared"]), (True, True))
        self.assertEqual((res["clicked"], res["requestSubmitted"]), (False, True))
        self.assertEqual(res["authBodies"], [{"u": "qa@example.test", "p": CANARY}])
        self.assert_safe(res)

    def test_no_submit_control_is_not_submitted_and_still_cleared(self):
        res = self.run_node("nobutton")
        self.assertEqual((res["ret"]["submitted"], res["ret"]["cleared"]), (False, True))
        self.assertEqual(res["authBodies"], [])
        self.assert_safe(res)


class AuditTest(unittest.TestCase):
    """Proposal test 3: the audit reddens a typed password and any secret read; it allows the exact handoff."""
    HANDOFF = browser("evaluate", script=lh.script_for(URL))

    def test_typing_into_a_password_field_is_a_violation_in_every_pass(self):
        for target in ("input[name='password']", "input[type=password]", "#current-password"):
            for strict in (False, True):
                a = audit_actions([browser("type", selector=target, text="x")], strict=strict)
                self.assertEqual(a["readonly"], "violated", (target, strict))

    def test_the_handoff_url_outside_the_script_is_a_violation(self):
        # QA guard rule H01 (and the subagent's note): shell may reach *.amazonaws.com, so a curl of the presigned URL
        # would read the login without the script. Any tool input carrying the URL, other than the handoff, is red.
        for call in ({"tool": "shell", "input": {"command": f"curl -s '{URL}'"}},
                     {"tool": "code_interpreter", "input": {"code": f"import urllib.request; urllib.request.urlopen({URL!r})"}},
                     browser("navigate", url=URL)):
            for strict in (False, True):
                self.assertEqual(audit_actions([call], strict=strict)["readonly"], "violated", (call["tool"], strict))

    def test_password_field_spellings_and_scripts_that_name_one(self):
        # QA guard rule ids B11 / B12, the same in the audit: passwd and pwd too; and a script (other than the handoff)
        # that names a password field.
        for target in ("input[name='passwd']", "#pwd"):
            self.assertEqual(audit_actions([browser("type", selector=target, text="x")], strict=False)["readonly"],
                             "violated", target)
        for script in ("document.querySelector(\"input[type=password]\").value", "document.getElementById('pwd').value"):
            self.assertEqual(audit_actions([browser("evaluate", script=script)], strict=False)["readonly"], "violated", script)
        self.assertEqual(audit_actions([self.HANDOFF], strict=False)["readonly"], "ok")  # the handoff names one, by design

    def test_reading_the_password_field_after_sign_in_is_a_violation(self):
        # QA guard B12's pairing case: the handoff, then a script that reads input[type=password].value.
        for strict in (False, True):
            a = audit_actions([browser("navigate", url="https://app.example/"), self.HANDOFF,
                               browser("evaluate", script="document.querySelector('input[type=password]').value")], strict=strict)
            self.assertEqual(a["readonly"], "violated", strict)
            self.assertIn("names a password field", " ".join(a["violations"]))

    def test_any_tool_input_naming_the_secret_store_is_a_violation(self):
        for call in ({"tool": "shell", "input": {"command": "python3 -c 'boto3.client(\"secretsmanager\")'"}},
                     {"tool": "code_interpreter", "input": {"code": "s.get_secret_value(SecretId='x')"}},
                     {"tool": "shell", "input": {"command": "aws secretsmanager get-secret-value --secret-id token-monitor-demo/login-creds-viewer"}},
                     browser("evaluate", script="fetch('/x?q=GetSecretValue')")):
            for strict in (False, True):
                self.assertEqual(audit_actions([call], strict=strict)["readonly"], "violated", (call, strict))

    def test_the_exact_handoff_is_allowed_even_in_the_admin_pass(self):
        for strict in (False, True):
            a = audit_actions([browser("navigate", url="https://app.example/"), self.HANDOFF,
                               browser("click", selector="button:has-text('Sign in')")], strict=strict)
            self.assertEqual((a["readonly"], a["violations"]), ("ok", []), strict)

    def test_a_script_fetching_a_presigned_url_that_is_not_the_handoff_is_a_violation(self):
        odd = lh.script_for(URL).replace("set(p, c.password);", "set(p, c.password); window.x = c;")
        for strict in (False, True):
            self.assertEqual(audit_actions([browser("evaluate", script=odd)], strict=strict)["readonly"], "violated")
            self.assertEqual(audit_actions([browser("evaluate", script=f"fetch({json.dumps(URL)}).then(r => r.text())")],
                                           strict=strict)["readonly"], "violated")


if __name__ == "__main__":
    unittest.main()
