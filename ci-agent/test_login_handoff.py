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
        self.assertEqual(lh.SPEC["version"], 2)  # v2: the user field may be email or username (Harness demo page)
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
        changed = s.replace("field: u.name || u.type}", "field: u.name || u.type, c}")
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

    def test_build_prompt_refuses_anything_but_the_handoff_script(self):
        for bad in ("document.title", lh.script_for(URL) + ";", ""):
            with self.assertRaises(ValueError, msg=bad[-30:]):
                build_prompt("viewer", region="us-east-1", bucket="b", run_prefix="p", handoff_script=bad)

    def test_the_prompt_says_not_to_type_the_password(self):
        for persona, p in prompts().items():
            step = p[p.index("STEP 0"):p.index("STEP 2")]
            self.assertIn("Do not type", step, persona)


class ScriptUnderDomTest(unittest.TestCase):
    """Proposal test 2: under a DOM stub, the script fills the form from the fetched JSON and returns no credential."""
    STUB = r"""
const out = {events: []};
class Event { constructor(t, o) { this.type = t; this.bubbles = !!(o && o.bubbles); } }
const proto = {}; Object.defineProperty(proto, "value", {set(v) { this._v = v; }, get() { return this._v; }, configurable: true});
globalThis.HTMLInputElement = function () {}; HTMLInputElement.prototype = proto;
const mk = (n, t) => { const el = Object.create(proto); el.name = n; el.type = t; el.dispatchEvent = (e) => out.events.push([n || t, e.type, e.bubbles]); return el; };
const PAGES = {ok: [mk("email", "email"), mk("password", "password")], "403": [mk("email", "email"), mk("password", "password")],
               username: [mk("username", "text"), mk("password", "password")], typeonly: [mk("", "email"), mk("", "password")],
               noform: [], nopassword: [mk("username", "text")]};
const list = PAGES[MODE];
const inputs = {email: list.find((x) => x.name === "email" || (!x.name && x.type === "email")) || list.find((x) => x.name === "username"),
                password: list.find((x) => x.type === "password")};
globalThis.Event = Event;
globalThis.document = {querySelector: (s) => { const m = /input\[(name|type)='(\w+)'\]/.exec(s); if (!m) return null;
  return list.find((x) => (m[1] === "name" ? x.name : x.type) === m[2]) || null; }};
globalThis.fetch = async (u) => { out.url = u; return MODE === "403" ? {ok: false, status: 403, json: async () => ({})}
                                         : {ok: true, status: 200, json: async () => ({email: "qa@example.test", password: CANARY})}; };
Promise.resolve(eval(SCRIPT)).then((ret) => {
  console.log(JSON.stringify({ret, email: inputs.email && inputs.email._v, password: inputs.password && inputs.password._v, out}));
});
"""

    def run_node(self, mode):
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required (the CI job has setup-node)")
        js = (f"const MODE = {json.dumps(mode)}; const CANARY = {json.dumps(CANARY)}; "
              f"const SCRIPT = {json.dumps(lh.script_for(URL))};\n" + self.STUB)
        r = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_it_fills_the_form_and_returns_only_a_literal(self):
        res = self.run_node("ok")
        self.assertEqual(res["ret"], {"filled": True, "status": 200, "form": True, "field": "email"})
        self.assertNotIn(CANARY, json.dumps(res["ret"]))
        self.assertEqual((res["email"], res["password"]), ("qa@example.test", CANARY))
        self.assertEqual(res["out"]["events"], [["email", "input", True], ["password", "input", True]])
        self.assertEqual(res["out"]["url"], URL)

    def test_a_username_page_and_a_type_only_page_are_filled_too(self):
        # v2: the Harness demo page (app/demo-frontend/index.html) names its user field "username".
        res = self.run_node("username")
        self.assertEqual(res["ret"], {"filled": True, "status": 200, "form": True, "field": "username"})
        self.assertEqual((res["email"], res["password"]), ("qa@example.test", CANARY))
        self.assertNotIn(CANARY, json.dumps(res["ret"]))
        res = self.run_node("typeonly")
        self.assertEqual(res["ret"], {"filled": True, "status": 200, "form": True, "field": "email"})

    def test_a_refused_fetch_or_a_missing_form_fills_nothing(self):
        self.assertEqual(self.run_node("403")["ret"], {"filled": False, "status": 403})
        for mode in ("noform", "nopassword"):
            res = self.run_node(mode)
            self.assertEqual(res["ret"], {"filled": False, "status": 200, "form": False}, mode)
            self.assertNotIn(CANARY, json.dumps(res), mode)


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
