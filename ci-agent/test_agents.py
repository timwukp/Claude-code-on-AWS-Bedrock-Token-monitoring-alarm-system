"""Stdlib-only tests for the pure parts of the CI agents (run: python3 -m unittest test_agents).
boto3/botocore are stubbed so the modules import without the SDK installed."""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import types
import unittest

os.environ.setdefault("AWS_ACCOUNT_ID", "111122223333")  # synthetic; stops the modules calling STS at import

for name in ("boto3", "botocore", "botocore.config"):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules["botocore.config"].Config = object  # type: ignore[attr-defined]
sys.modules["boto3"].client = lambda *a, **k: None  # type: ignore[attr-defined]

from qa_agent import (  # noqa: E402
    allowed_origins, audit_actions, build_prompt, extract_json, merge_reports, normalize_report, origin_of,
    persona_check, safe_stream, target_problem,
)
from bugfix_agent import diff_is_confined, diff_paths, extract_diff  # noqa: E402
import harness_lock  # noqa: E402
import invoke_hold  # noqa: E402
from harness_lock import SPEC, HarnessLock, fmt, parse  # noqa: E402
from invoke_hold import HoldingLock  # noqa: E402
from test_harness_lock import Clock, FakeS3Lease, S3Error  # noqa: E402  (the lease fakes live with the lease tests)


class NormalizeReportTest(unittest.TestCase):
    def test_findings_force_fail_even_when_agent_says_pass(self):
        r = normalize_report({"overall": "PASS", "findings": [{"summary": "x", "severity": "LOW"}]})
        self.assertEqual(r["overall"], "FAIL")

    def test_no_findings_is_pass_even_when_agent_says_fail(self):
        self.assertEqual(normalize_report({"overall": "FAIL", "findings": []})["overall"], "PASS")

    def test_unknown_sentinel_survives(self):
        self.assertEqual(normalize_report({"overall": "UNKNOWN", "findings": []})["overall"], "UNKNOWN")

    def test_non_dict_findings_are_kept_as_findings_not_dropped(self):
        r = normalize_report({"overall": "FAIL", "findings": ["login broken", 5]})
        self.assertEqual(len(r["findings"]), 2)
        self.assertEqual(r["overall"], "FAIL")  # review: dropping them turned this exact report into PASS

    def test_extract_json_prefers_the_structured_report_over_a_trailing_bare_object(self):
        text = 'Report: ```json\n{"overall":"FAIL","findings":[{"summary":"x"}],"pages_tested":3}\n``` page said {"findings": []}'
        self.assertEqual(extract_json(text)["pages_tested"], 3)


def browser(kind, **fields):
    return {"tool": "browser", "input": {"browser_input": {"action": {"type": kind, **fields}}}}


import login_handoff  # noqa: E402
HANDOFF_URL = ("https://tums-qa-handoff-111122223333.s3.amazonaws.com/handoff/{key}.json?X-Amz-Algorithm=AWS4-HMAC-SHA256"
               "&X-Amz-Date=20261129T131357Z&X-Amz-Expires=300&X-Amz-SignedHeaders=host&X-Amz-Signature=abc")
# B4: the agent signs in with the handoff script; it never types a password (qa_login_handoff_spec.json).
ADMIN_LOGIN = [browser("init_session", session_name="qa-admin-pass"),
               browser("navigate", url="https://app.example/"),
               browser("evaluate", script=login_handoff.script_for(HANDOFF_URL.format(key="0" * 32))),
               browser("click", selector="button:has-text('Sign in')")]


class FakeHandoff:
    """B4's handoff provider, as qa_agent.run_stage uses it: issue() per pass, delete() when the pass ends."""
    def __init__(self, fail=False):
        self.issued, self.deleted, self.fail, self._n = [], [], fail, 0

    def issue(self, login, secret_id):
        if self.fail:
            raise RuntimeError("handoff unavailable")
        self._n += 1
        key = f"{self._n:032x}"
        self.issued.append((login, secret_id, key))
        return HANDOFF_URL.format(key=key), key

    def delete(self, key):
        self.deleted.append(key)
ADMIN_READ = [browser("navigate", url="https://app.example/settings"), browser("screenshot", path="s.png"),
              browser("get_text", selector="main")]


class StreamToolCallTest(unittest.TestCase):
    def test_tool_uses_are_assembled_from_start_delta_stop(self):
        events = [
            {"contentBlockStart": {"contentBlockIndex": 1, "start": {"toolUse": {"toolUseId": "t", "name": "browser"}}}},
            {"contentBlockDelta": {"contentBlockIndex": 1, "delta": {"toolUse": {"input": '{"browser_input": {"action": '}}}},
            {"contentBlockDelta": {"contentBlockIndex": 1, "delta": {"toolUse": {"input": '{"type": "click", "selector": "#x"}}}'}}}},
            {"contentBlockStop": {"contentBlockIndex": 1}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "done"}}},
        ]
        calls = []
        self.assertEqual(safe_stream({"stream": iter(events)}, calls), "done")
        self.assertEqual(calls, [{"tool": "browser", "input": {"browser_input": {"action": {"type": "click", "selector": "#x"}}}}])

    def test_a_block_cut_off_by_a_dropped_stream_is_still_audited(self):
        def stream():
            yield {"contentBlockStart": {"contentBlockIndex": 0, "start": {"toolUse": {"name": "browser"}}}}
            yield {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"toolUse": {"input": '{"browser_input"'}}}}
            raise TimeoutError("read timeout")
        calls = []
        safe_stream({"stream": stream()}, calls)
        self.assertEqual(len(calls), 1)

    def test_text_only_callers_are_unchanged(self):
        events = [{"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "a"}}},
                  {"contentBlockStop": {"contentBlockIndex": 0}}]
        self.assertEqual(safe_stream({"stream": iter(events)}), "a")


class ReadOnlyAuditTest(unittest.TestCase):
    def test_viewer_write_click_is_a_violation_and_a_sort_click_is_not(self):
        ok = audit_actions(ADMIN_LOGIN + [browser("click", selector="th button.th-sort")], strict=False)
        self.assertEqual(ok["readonly"], "ok")
        bad = audit_actions(ADMIN_LOGIN + [browser("click", selector="button:has-text('Save project')")], strict=False)
        self.assertEqual(bad["readonly"], "violated")
        self.assertEqual(audit_actions([browser("click", selector="button.btn-sm.danger")], strict=False)["readonly"],
                         "violated")

    def test_non_get_requests_from_page_script_code_or_shell_are_violations(self):
        for call in (browser("evaluate", script="fetch('/v1/dora/repos', {method: 'POST', body: '{}'})"),
                     browser("evaluate", script='fetch(u, {"method": "DELETE"})'),
                     browser("evaluate", script="const x = new XMLHttpRequest(); x.open('PUT', u); x.send()"),
                     browser("evaluate", script="[...document.querySelectorAll('button')].find(b => /Remove/.test(b.textContent)).click()"),
                     {"tool": "shell", "input": {"command": "curl -s -X DELETE https://api.example/v1/projects/registry/p1"}},
                     {"tool": "code_interpreter", "input": {"code_interpreter_input": {"action": {
                         "type": "executeCode", "code": "import requests\nrequests.post(u, json={})"}}}}):
            self.assertEqual(audit_actions([browser("navigate", url="u")] + [call], strict=False)["readonly"],
                             "violated", call)

    def test_a_scripted_sign_in_click_is_not_a_write(self):
        # Verbatim from the first live run (dispatch 46007195822), where it was a false violation.
        signin = ("window.__bs=[];const b=document.querySelector('button[type=submit]');new MutationObserver(()=>"
                  "window.__bs.push(b.disabled+':'+b.innerText)).observe(b,{attributes:true,childList:true,"
                  "characterData:true,subtree:true});b.click();'clicked'")
        self.assertEqual(audit_actions([browser("evaluate", script=signin)], strict=False)["readonly"], "ok")
        both = "document.querySelector('button[type=submit]'); [...document.querySelectorAll('button')].find(b => b.innerText === 'Save project').click()"
        self.assertEqual(audit_actions([browser("evaluate", script=both)], strict=False)["readonly"], "violated")
        self.assertEqual(audit_actions(ADMIN_LOGIN + [browser("evaluate", script=signin)], strict=True)["readonly"],
                         "violated")  # the admin pass may not run scripts at all

    # Item 17e: run 46357338943's viewer evaluate #54 (05:10:38Z), verbatim as QA extracted it. A false violation:
    # ".click(" plus "apply" from `of.apply(this,arguments)`; its own fetch log shows one GET /dev/v1/roi/estimate.
    EVALUATE_54 = ("(async()=>{window.__m=[];const of=window.fetch;window.fetch=function(u,o){window.__m.push((o&&o.method||'GET')"
                   "+' '+(u.url||u));return of.apply(this,arguments)};const b=[...document.querySelectorAll('button')].find(b=>"
                   "b.textContent.trim()==='Estimate');if(!b)return 'nobtn';b.scrollIntoView();b.click();await new Promise(r=>"
                   "setTimeout(r,4000));const t=document.body.innerText;const i=t.indexOf('Budget a new project');return "
                   "JSON.stringify({m:window.__m,t:t.slice(i,i+1500),bad:window.__bad})})()")

    def test_a_fetch_wrapper_calling_apply_next_to_a_read_only_click_is_not_a_write(self):
        self.assertEqual(len(self.EVALUATE_54), 495)  # QA: "495 chars"
        a = audit_actions([browser("navigate", url="u"), browser("evaluate", script=self.EVALUATE_54)], strict=False)
        self.assertEqual((a["readonly"], a["violations"]), ("ok", []))

    def test_the_method_call_strip_keeps_every_real_apply_or_write_click(self):
        # The strip removes only a dotted call `.apply(` / `.call(` / `.bind(`; these must still be violations.
        for script in ("document.querySelector('#apply').click()",
                       "document.querySelector('[aria-label=Apply]').click()",
                       "handler.call(this); document.querySelector('#delete').click()",
                       "orig.apply(this, arguments); [...document.querySelectorAll('button')].find(b => b.textContent === 'Apply').click()",
                       "apply(); document.querySelector('button').click()",
                       "document.querySelector('button.apply').click()"):  # a class: `.apply` with no call
            self.assertEqual(audit_actions([browser("evaluate", script=script)], strict=False)["readonly"], "violated", script)

    def test_reading_and_uploading_artifacts_is_not_a_violation(self):
        calls = [browser("navigate", url="u"),
                 browser("evaluate", script="document.querySelector('main').innerText"),
                 browser("evaluate", script="fetch('/v1/costs', {method: 'GET'}).then(r => r.status)"),
                 browser("click", selector="button:has-text('Assumptions…')"),
                 browser("click", selector="button:has-text('Estimate')"),
                 {"tool": "code_interpreter", "input": {"code_interpreter_input": {"action": {
                     "type": "executeCode", "code": "s3.upload_file(p, bucket, key); s3.put_object(Bucket=b, Key=k)"}}}}]
        self.assertEqual(audit_actions(calls, strict=False)["readonly"], "ok")

    def test_admin_pass_may_sign_in_and_read_only(self):
        a = audit_actions(ADMIN_LOGIN + ADMIN_READ, strict=True)
        self.assertEqual((a["readonly"], a["violations"]), ("ok", []))

    def test_admin_pass_any_other_click_type_key_or_script_is_a_violation(self):
        for call in (browser("click", selector="a[href='/settings']"),
                     browser("type", selector="input[aria-label='Repository to add']", text="o/r"),
                     browser("press_key", key="Enter"),
                     browser("evaluate", script="document.title")):
            a = audit_actions(ADMIN_LOGIN + ADMIN_READ + [call], strict=True)
            self.assertEqual(a["readonly"], "violated", call)

    def test_a_pass_with_no_browser_action_is_unobserved_not_ok(self):
        self.assertEqual(audit_actions([], strict=True)["readonly"], "unobserved")
        self.assertEqual(audit_actions([{"tool": "code_interpreter", "input": {}}], strict=False)["readonly"], "unobserved")

    def test_typed_text_and_scripts_never_leave_the_audit(self):
        calls = ADMIN_LOGIN + [browser("evaluate", script="el.value='hunter2-secret'"),
                               browser("evaluate", script="fetch(u, {method: 'POST', body: 'hunter2-secret'})")]
        for strict in (True, False):
            self.assertNotIn("hunter2-secret", json.dumps(audit_actions(calls, strict=strict)))


class PersonaTest(unittest.TestCase):
    def test_persona_check(self):
        self.assertEqual(persona_check("non-admin", "Non-Admin"), "ok")
        self.assertEqual(persona_check("non-admin", "admin"), "mismatch")
        self.assertEqual(persona_check("admin", "non_admin"), "mismatch")
        self.assertEqual(persona_check("admin", None), "unreported")
        self.assertEqual(persona_check("admin", "unknown"), "unreported")
        self.assertEqual(persona_check("non-admin", "viewer"), "ok")
        self.assertEqual(persona_check("non-admin", "nonadmin"), "ok")
        self.assertEqual(persona_check("admin", "Administrator"), "ok")

    def test_prompts_carry_the_safety_rules_and_their_persona(self):
        kw = dict(region="us-east-1", bucket="b", run_prefix="pr-1",
                  handoff_script=login_handoff.script_for(HANDOFF_URL.format(key="0" * 32)))
        viewer = build_prompt("viewer", **kw)
        admin = build_prompt("admin", admin_pages=["https://app.example/settings"], **kw)
        for p in (viewer, admin):
            self.assertIn("SAFETY RULES", p)
            self.assertIn("Never click a control that saves, submits, deletes", p)
            self.assertIn('"persona_observed"', p)
            self.assertIn(kw["handoff_script"], p)
        self.assertIn("NON-ADMIN", viewer)
        self.assertNotIn("interact where sensible", viewer)
        self.assertIn("  - https://app.example/settings", admin)
        self.assertIn("READ-ONLY ADMIN CHECK", admin)
        self.assertNotIn("Explore every page", admin)

    def test_prompts_send_aws_calls_through_shell_not_the_code_interpreter(self):
        # The AWS-managed code interpreter has no AWS credentials; `shell` has the harness role, for the artifact
        # upload (STEP 3). Since B4 the login is never read by the agent at all: STEP 0 names no secret store.
        kw = dict(region="us-east-1", bucket="b", run_prefix="pr-1",
                  handoff_script=login_handoff.script_for(HANDOFF_URL.format(key="0" * 32)))
        for p in (build_prompt("viewer", **kw), build_prompt("admin", admin_pages=["https://app.example/settings"], **kw)):
            step0 = p[p.index("STEP 0"):p.index("STEP 1")]
            step3 = p[p.index("STEP 3"):p.index("STEP 4")]
            self.assertNotIn("get_secret_value", p)
            self.assertIn("Do not read AWS Secrets Manager", step0)
            self.assertIn("from `shell`", step3)
            self.assertIn("s3://b/pr-1/", step3)
            for part in (step0, step3):
                self.assertNotRegex(part, r"(?i)(use|with) the code interpreter")
            self.assertNotIn("never echo the password", step0)
            self.assertIn("Do not type an email or a password", step0)  # B4: nothing to repeat; it never arrives


def a_pass(persona, report, readonly="ok"):
    return {"persona": persona, "persona_expected": "admin" if persona == "admin" else "non-admin",
            "session_id": f"sid-{persona}", "report": normalize_report(report),
            "audit": {"readonly": readonly, "violations": [], "actions": {}, "trail": None}}


class MergeReportsTest(unittest.TestCase):
    def test_findings_are_tagged_and_admin_ids_cannot_collide(self):
        m = merge_reports([a_pass("viewer", {"pages_tested": 10, "persona_observed": "non-admin",
                                             "findings": [{"id": "F-01", "summary": "x"}]}),
                           a_pass("admin", {"pages_tested": 1, "persona_observed": "admin",
                                            "findings": [{"id": "F-01", "summary": "y"}]})])
        self.assertEqual([(f["id"], f["persona"]) for f in m["findings"]], [("F-01", "viewer"), ("admin-F-01", "admin")])
        self.assertEqual((m["overall"], m["pages_tested"]), ("FAIL", 10))
        self.assertEqual([p["persona_check"] for p in m["passes"]], ["ok", "ok"])

    def test_a_pass_without_a_report_withholds_pass(self):
        m = merge_reports([a_pass("viewer", {"pages_tested": 10, "findings": []}),
                           a_pass("admin", {"overall": "UNKNOWN", "findings": [], "raw": "r"})])
        self.assertEqual(m["overall"], "UNKNOWN")
        self.assertEqual(m["raw"], "r")

    def test_clean_passes_merge_to_pass(self):
        m = merge_reports([a_pass("viewer", {"pages_tested": 10, "findings": []}),
                           a_pass("admin", {"pages_tested": 1, "findings": []})])
        self.assertEqual(m["overall"], "PASS")


HARNESS_ARN = "arn:aws:bedrock-agentcore:us-east-1:000000000000:harness/UITestAgentHarness-abcdefghij"  # synthetic
HELD_ID = "qa-ci-run-12345678901-attempt-1-ui-harness"  # the workflow's QA_SESSION_ID shape


def tool_events(*calls):
    """Harness stream events for these tool calls, the way invoke_harness delivers them."""
    for i, c in enumerate(calls, start=1):
        yield {"contentBlockStart": {"contentBlockIndex": i, "start": {"toolUse": {"name": c["tool"]}}}}
        yield {"contentBlockDelta": {"contentBlockIndex": i, "delta": {"toolUse": {"input": json.dumps(c["input"])}}}}
        yield {"contentBlockStop": {"contentBlockIndex": i}}


def as_message(events, stop="end_turn"):
    """Frame events the way a real InvokeHarness stream does: messageStart ... messageStop(stop), then metadata
    (invoke_hold_spec.json: evidence). stop=None leaves the stream cut off after the content."""
    yield {"messageStart": {"role": "assistant"}}
    yield from events
    if stop is not None:
        yield {"messageStop": {"stopReason": stop}}
        yield {"metadata": {"usage": {"inputTokens": 1, "outputTokens": 1}}}


class FakeHarness(FakeS3Lease):
    """Stands in for boto3's bedrock-agentcore, s3 and lambda clients; records what main() asked for. The lambda
    client is the reset broker: `broker` is "ok", "refuse" or "down". `stop` is the stream's last stopReason
    (None: the stream is cut off with no messageStop)."""
    def __init__(self, admin_calls, broker="ok", stop="end_turn"):
        super().__init__()
        self.invocations, self.admin_calls, self.uploads, self.broker, self.stop = [], admin_calls, 0, broker, stop
        self.expires_at_invoke = []  # the lease's expiresAt at each invoke_harness

    def invoke(self, FunctionName, InvocationType, Payload):
        req = json.loads(Payload)
        if req.get("action") == "handoff":
            self.events.append(("handoff", req["secret"]))
            self._hk = getattr(self, "_hk", 0) + 1
            key = f"handoff/{self._hk:032x}.json"
            reply = {"ok": True, "url": HANDOFF_URL.format(key=f"{self._hk:032x}"), "key": key, "versionId": f"v-{req['secret']}"}
            return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(reply).encode())}
        if req.get("action") == "release-handoff":
            self.events.append(("release-handoff", req["key"]))
            return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps({"ok": True}).encode())}
        self.events.append(("rotate", req["secret"], req["signOut"]))
        if self.broker == "down":
            raise S3Error("ResourceNotFoundException", 404)
        reply = {"ok": True, "versionId": "v1"} if self.broker == "ok" else {"ok": False, "error": "lease-not-yours"}
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(reply).encode())}

    def invoke_harness(self, **kw):
        # Validate like the real client and service (fixtures/invoke_harness_shape.json): what botocore refuses never
        # reaches the service, so it is neither recorded nor answered; what the service refuses is.
        import harness_shape
        import qa_agent
        found = harness_shape.problems(kw)
        client = [m for side, m in found if side == "client"]
        if client:
            raise qa_agent.ParamValidationError(report="; ".join(client))
        if found:
            self.events.append(("invoke", "rejected by the service"))
            raise S3Error("ValidationException", 400)
        self.events.append(("invoke", "lease held" if self.lease() else "NO LEASE"))
        self.invocations.append(kw)
        self.expires_at_invoke.append(parse(self.lease()["expiresAt"]) if self.lease() else None)
        admin = kw["runtimeSessionId"].endswith("-admin")
        calls = ADMIN_LOGIN + self.admin_calls if admin else ADMIN_LOGIN + [browser("click", selector="th button")]
        body = {"overall": "PASS", "pages_tested": 1 if admin else 10, "findings": [],
                "persona_observed": "admin" if admin else "non-admin"}
        text = "explored. " * 60 + "```json\n" + json.dumps(body) + "\n```"
        return {"stream": list(as_message(list(tool_events(*calls)) + [
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": text}}}], stop=self.stop))}

    def upload_file(self, *a):
        self.uploads += 1


class MainTwoPassTest(unittest.TestCase):
    def run_main(self, admin_calls, extra=(), origins="https://app.example", env=None, fake=None, handoff_factory=None):
        """origins=None passes no --allowed-origins; env sets (value) or clears (None) variables for the run."""
        import qa_agent
        import tempfile
        fake = fake or FakeHarness(admin_calls)
        d = tempfile.mkdtemp()
        prior = os.path.join(d, "prior.json")
        with open(prior, "w") as f:
            json.dump({"findings": [{"id": "F-01", "summary": "viewer thing", "severity": "LOW"},
                                    {"id": "admin-F-02", "summary": "admin thing", "severity": "LOW", "persona": "admin"}]}, f)
        out, gho = os.path.join(d, "r.json"), os.path.join(d, "gho")
        argv, client, cfg = sys.argv, qa_agent.boto3.client, qa_agent.BotoConfig
        flags_env = {"GITHUB_OUTPUT": gho, "QA_URL_ALLOWLIST": None, "TARGET_URL": None, "QA_LOCK_WAIT": "0",
                     "GITHUB_RUN_ID": None, "QA_LOCK_OWNER": None, "QA_ROTATION": None, "QA_BROKER_FUNCTION": None,
                     **(env or {})}
        saved = {k: os.environ.get(k) for k in flags_env}
        url_args = [] if any(a == "--url" for a in extra) else ["--url", "https://app.example"]
        sys.argv = ["qa_agent.py", "--harness-arn", HARNESS_ARN, *url_args, "--out", out,
                    "--prior-report", prior, "--run-prefix", "pr-7",
                    *([] if origins is None else ["--allowed-origins", origins]), *extra]
        qa_agent.boto3.client, qa_agent.BotoConfig = (lambda *a, **k: fake), (lambda **k: None)
        if not hasattr(fake, "handoff"):
            fake.handoff = FakeHandoff()
        real_handoff, qa_agent.make_handoff = qa_agent.make_handoff, (handoff_factory or (lambda *a, **k: fake.handoff))
        for k, v in flags_env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(self.stdout), contextlib.redirect_stderr(self.stderr):
                self.rc = qa_agent.main()
        finally:
            sys.argv, qa_agent.boto3.client, qa_agent.BotoConfig = argv, client, cfg
            qa_agent.make_handoff = real_handoff
            for k, v in saved.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        with open(gho) as g, open(out) as r:
            return fake, json.load(r), dict(line.split("=", 1) for line in g.read().split())

    def test_the_leak_probe_reaches_both_prompts_only_when_the_workflow_sets_it(self):
        # The dispatch input becomes QA_LEAK_PROBE=1 (ui-qa-agent.yml); run_stage must read it for BOTH passes, and
        # nothing else (unset, "", "true", "0") may switch it on.
        for value, on in (("1", True), (None, False), ("", False), ("true", False), ("0", False)):
            fake, _, _ = self.run_main(ADMIN_READ, env={"QA_LEAK_PROBE": value})
            prompts = [i["messages"][0]["content"][0]["text"] for i in fake.invocations]
            self.assertEqual(len(prompts), 2, value)
            self.assertEqual(["signin_read_has_value" in t for t in prompts], [on, on], value)

    def test_two_sessions_two_personas_and_prior_findings_go_back_to_their_pass(self):
        fake, report, flags = self.run_main(ADMIN_READ)
        viewer, admin = fake.invocations
        self.assertEqual((viewer["actorId"], admin["actorId"]), ("ci-pipeline", "ci-pipeline-admin"))
        self.assertEqual(admin["runtimeSessionId"], viewer["runtimeSessionId"] + "-admin")
        vp, ap_ = (i["messages"][0]["content"][0]["text"] for i in (viewer, admin))
        # B4: one fresh handoff per pass, for that pass's login, in its prompt; both deleted after the passes.
        (l1, s1, k1), (l2, s2, k2) = fake.handoff.issued
        self.assertEqual((l1, s1, l2, s2), ("viewer", "token-monitor-demo/login-creds-viewer",
                                            "admin", "token-monitor-demo/login-creds-qa-admin"))
        self.assertIn(login_handoff.script_for(HANDOFF_URL.format(key=k1)), vp)
        self.assertIn(login_handoff.script_for(HANDOFF_URL.format(key=k2)), ap_)
        self.assertNotIn(k2, vp)
        self.assertEqual(fake.handoff.deleted, [k1, k2])
        for prompt in (vp, ap_):
            self.assertNotIn("get_secret_value", prompt)
            self.assertNotIn("login-creds", prompt)
        self.assertIn("  - https://app.example/settings", ap_)
        self.assertIn("s3://", ap_)
        self.assertIn("/pr-7/admin-pass/", ap_)
        self.assertIn("viewer thing", vp)
        self.assertNotIn("admin thing", vp)
        self.assertIn("admin thing", ap_)
        self.assertEqual((report["overall"], report["pages_tested"]), ("PASS", 10))
        self.assertEqual([p["persona"] for p in report["passes"]], ["viewer", "admin"])
        self.assertEqual({k: flags[k] for k in ("overall", "readonly", "persona")},
                         {"overall": "PASS", "readonly": "ok", "persona": "ok"})
        self.assertNotIn("hunter2-secret", json.dumps(report))

    def test_an_admin_click_on_remove_reddens_the_readonly_flag(self):
        _, report, flags = self.run_main(ADMIN_READ + [browser("click", selector="button.btn-sm.danger")])
        self.assertEqual(flags["readonly"], "violated")
        self.assertEqual(report["passes"][1]["readonly"], "violated")

    def test_the_admin_pass_is_held_to_its_stricter_list(self):
        # A sidebar click is fine for the viewer and a violation for the admin pass.
        _, report, flags = self.run_main(ADMIN_READ + [browser("click", selector="a[href='/settings']")])
        self.assertEqual((flags["readonly"], report["passes"][0]["readonly"]), ("violated", "ok"))

    def test_empty_admin_secret_skips_the_admin_pass(self):
        fake, report, _ = self.run_main(ADMIN_READ, extra=("--admin-secret-id", ""))
        self.assertEqual(len(fake.invocations), 1)
        self.assertEqual([p["persona"] for p in report["passes"]], ["viewer"])


class TargetAllowListTest(unittest.TestCase):
    def test_origin_normalisation(self):
        self.assertEqual(origin_of("https://App.Example/x?y=1"), "https://app.example:443")
        self.assertEqual(origin_of("https://app.example:443/"), "https://app.example:443")
        self.assertEqual(origin_of("http://app.example"), "http://app.example:80")
        for bad in ("", "app.example", "ftp://app.example", "javascript:alert(1)", "https://", "https://app.example:99999"):
            self.assertEqual(origin_of(bad), "", bad)

    def test_only_an_empty_list_falls_back_to_the_target(self):
        self.assertEqual(allowed_origins("", "https://dev.example/"), {"https://dev.example:443"})
        self.assertEqual(allowed_origins("https://a.example, https://b.example:8443", "https://dev.example"),
                         {"https://a.example:443", "https://b.example:8443"})
        self.assertEqual(allowed_origins("not-a-url", "https://dev.example"), set())  # a typo allows nothing
        self.assertEqual(allowed_origins("", ""), set())

    def test_target_problem(self):
        ok = {"https://app.example:443"}
        self.assertIsNone(target_problem("https://app.example/", ["https://app.example/settings"], ok))
        self.assertIn("not on an allowed origin", target_problem("https://your-app.example.com/", [], ok))
        self.assertIn("not on an allowed origin", target_problem("http://app.example/", [], ok))  # scheme counts
        self.assertIn("admin page", target_problem("https://app.example/", ["https://evil.example/settings"], ok))
        self.assertIn("no allowed origin", target_problem("https://app.example/", [], set()))


class MainRefusesOffListTargetTest(MainTwoPassTest):
    def assert_refused(self, fake, report, flags, why):
        self.assertEqual(self.rc, 2)
        self.assertEqual(fake.invocations, [])  # no harness call: the agent never saw a login
        self.assertEqual(fake.uploads, 0)       # the prior report in S3 is left as it was
        self.assertEqual(report["overall"], "UNKNOWN")
        self.assertIn(why, report["note"])
        self.assertEqual({k: flags[k] for k in ("overall", "blocking")}, {"overall": "UNKNOWN", "blocking": "false"})
        self.assertNotIn("readonly", flags)     # the safety step has nothing to judge

    def test_a_url_off_the_list_is_refused_before_any_harness_call(self):
        self.assert_refused(*self.run_main(ADMIN_READ, extra=("--url", "https://evil.example/")), "not on an allowed origin")

    def test_no_list_and_no_target_url_fails_closed(self):
        self.assert_refused(*self.run_main(ADMIN_READ, origins=None), "no allowed origin")

    def test_an_off_origin_admin_page_is_refused(self):
        self.assert_refused(*self.run_main(ADMIN_READ, extra=("--admin-pages", "https://evil.example/settings")),
                            "admin page")

    def test_the_env_list_and_the_target_url_fallback_both_admit_the_target(self):
        for env in ({"QA_URL_ALLOWLIST": "https://app.example"}, {"TARGET_URL": "https://app.example/"}):
            fake, report, flags = self.run_main(ADMIN_READ, origins=None, env=env)
            self.assertEqual((len(fake.invocations), flags["overall"]), (2, "PASS"), env)


class MainHarnessLockTest(MainTwoPassTest):
    def test_the_lease_is_held_for_every_harness_call_and_released_after(self):
        started = []
        real_start = HoldingLock.start_heartbeat
        HoldingLock.start_heartbeat = lambda lk: (started.append(lk.run_id), real_start(lk))
        try:
            fake, report, flags = self.run_main(ADMIN_READ, env={"GITHUB_RUN_ID": "99"})
        finally:
            HoldingLock.start_heartbeat = real_start
        self.assertEqual(len(started), 1)  # renewed for as long as the passes stream
        self.assertEqual(fake.events[0], ("put", "ok"))
        self.assertEqual(json.loads(fake.objects.get(SPEC["key"], (b"{}",))[0] or b"{}") if fake.lease() else {}, {})
        invokes = [e for e in fake.events if e[0] == "invoke"]
        self.assertEqual(invokes, [("invoke", "lease held")] * 2)
        self.assertEqual(fake.events[0], ("put", "ok"))       # taken before the first harness call
        self.assertEqual(fake.events[-1], ("delete", "ok"))   # released after the last
        self.assertIsNone(fake.lease())
        self.assertEqual((flags["overall"], self.rc), ("PASS", 0))

    def test_a_busy_harness_is_refused_before_any_harness_call(self):
        fake = FakeHarness(ADMIN_READ)
        HarnessLock(fake, "bucket", "ops-console:batch-1", "other-run").acquire(0)
        fake, report, flags = self.run_main(ADMIN_READ, fake=fake)
        self.assertEqual(self.rc, 2)
        self.assertEqual(fake.invocations, [])
        self.assertEqual(fake.uploads, 0)
        self.assertIn("the UI harness is busy", report["note"])
        self.assertIn("ops-console:batch-1", report["note"])
        self.assertEqual(fake.lease()["runId"], "other-run")  # someone else's lease is never deleted
        self.assertEqual(flags["overall"], "UNKNOWN")

    def test_a_lock_that_cannot_be_taken_fails_closed(self):
        class Denied(FakeHarness):
            def put_object(self, **kw):
                raise S3Error("AccessDenied", 403)
        fake, report, flags = self.run_main(ADMIN_READ, fake=Denied(ADMIN_READ))
        self.assertEqual((self.rc, fake.invocations), (2, []))
        self.assertIn("could not take the UI harness lock", report["note"])

    def test_a_lease_lost_mid_run_withholds_the_verdict(self):
        class Thief(FakeHarness):
            def invoke_harness(self, **kw):
                out = super().invoke_harness(**kw)
                if not kw["runtimeSessionId"].endswith("-admin"):  # another run takes the lease during the viewer pass
                    body = json.dumps({**SPEC["exampleLease"], "runId": "thief"}).encode()
                    self.objects[SPEC["key"]] = (body, '"stolen"')
                return out
        import qa_agent
        real = qa_agent.run_stage
        def run_and_renew(args, sid, pages, lock, *rest):
            orig_merge = qa_agent.merge_reports
            def merge_then_renew(passes):
                lock.renew()  # the heartbeat's next beat, made deterministic
                return orig_merge(passes)
            qa_agent.merge_reports = merge_then_renew
            try:
                return real(args, sid, pages, lock, *rest)
            finally:
                qa_agent.merge_reports = orig_merge
        qa_agent.run_stage = run_and_renew
        try:
            fake, report, flags = self.run_main(ADMIN_READ, fake=Thief(ADMIN_READ))
        finally:
            qa_agent.run_stage = real
        self.assertEqual((report["overall"], flags["overall"]), ("UNKNOWN", "UNKNOWN"))
        self.assertIn("lease was lost", report["note"])
        self.assertEqual(fake.lease()["runId"], "thief")  # the thief's lease is not deleted

    def run_with_clocked_lock(self, fake, on_acquire=None, env=None):
        """main() with a lock on an injected clock, so a test can let the lease run out between passes."""
        import qa_agent
        clock = Clock(time.time())
        class ClockedLock(HoldingLock):
            def __init__(self, *a, **k):
                super().__init__(*a, clock=clock, sleep=clock.sleep, **k)
            def acquire(self, wait):
                super().acquire(wait)
                if on_acquire:
                    on_acquire(self)
        fake.clock = clock
        real = qa_agent.HoldingLock
        qa_agent.HoldingLock = ClockedLock
        try:
            return self.run_main(ADMIN_READ, fake=fake, env=env)
        finally:
            qa_agent.HoldingLock = real

    def test_a_lease_that_runs_out_during_the_viewer_pass_skips_the_admin_pass(self):
        class SlowViewer(FakeHarness):
            def invoke_harness(self, **kw):
                out = super().invoke_harness(**kw)
                if not kw["runtimeSessionId"].endswith("-admin"):
                    self.clock.t += SPEC["ttlSeconds"]  # every renewal failed while the viewer streamed
                return out
        fake, report, flags = self.run_with_clocked_lock(SlowViewer(ADMIN_READ))
        self.assertEqual(len(fake.invocations), 1)  # the admin pass never signed in
        self.assertEqual(report["skipped_passes"], ["admin"])
        self.assertEqual((report["overall"], flags["overall"]), ("UNKNOWN", "UNKNOWN"))
        self.assertIn("skipped: admin", report["note"])

    def test_a_lost_lease_leaves_the_password_valid_and_the_report_says_so(self):
        # Review: once the lease is truly lost, rotate-after is refused (rotating would break the run that holds the
        # lease now), so this run's password stays valid until the next rotation. The run must say that, not hide it.
        class ThiefAndHonestBroker(FakeHarness):
            def invoke_harness(self, **kw):
                out = super().invoke_harness(**kw)
                if not kw["runtimeSessionId"].endswith("-admin"):
                    body = json.dumps({**SPEC["exampleLease"], "runId": "thief"}).encode()
                    self.objects[SPEC["key"]] = (body, '"stolen"')
                return out

            def invoke(self, FunctionName, InvocationType, Payload):  # the broker checks the lease, as the real one does
                req = json.loads(Payload)
                self.events.append(("rotate", req["secret"], req["signOut"]))
                held = self.lease()
                reply = ({"ok": True, "versionId": "v1"} if held and held["runId"] == req["runId"]
                         else {"ok": False, "error": "lease-not-yours"})
                return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(reply).encode())}
        import qa_agent
        real = qa_agent.run_stage
        def run_and_renew(args, sid, pages, lock, *rest):
            orig_merge = qa_agent.merge_reports
            def merge_then_renew(passes):
                lock.renew()  # the heartbeat's next beat finds the takeover
                return orig_merge(passes)
            qa_agent.merge_reports = merge_then_renew
            try:
                return real(args, sid, pages, lock, *rest)
            finally:
                qa_agent.merge_reports = orig_merge
        qa_agent.run_stage = run_and_renew
        try:
            fake, report, flags = self.run_main(ADMIN_READ, fake=ThiefAndHonestBroker(ADMIN_READ))
        finally:
            qa_agent.run_stage = real
        self.assertEqual((report["overall"], flags["overall"]), ("UNKNOWN", "UNKNOWN"))
        after = [e for e in fake.events if e[0] == "rotate" and e[2]]
        self.assertEqual({e[1] for e in after}, {"viewer", "admin"})  # it tried both, and the broker refused both
        self.assertIn("lease-not-yours", report["rotation_after"])
        self.assertIn(qa_agent.UNROTATED_NOTE, report["note"])
        self.assertEqual(qa_agent.UNROTATED_NOTE, "password still valid until the next rotation")
        self.assertIn("lease was lost mid-run", report["note"])
        self.assertEqual(fake.lease()["runId"], "thief")  # the other run's lease is untouched

    def test_a_successful_rotate_after_adds_no_unrotated_note(self):
        import qa_agent
        fake, report, _ = self.run_main(ADMIN_READ)
        self.assertNotIn("rotation_after", report)
        self.assertNotIn(qa_agent.UNROTATED_NOTE, report.get("note") or "")

    def test_a_lease_lost_before_the_first_pass_refuses_the_run(self):
        # With the broker, rotate-before sees the loss first; with manual rotation, the pass loop does.
        for env, why in (({}, "could not rotate the QA passwords (the harness lease was lost)"),
                         ({"QA_ROTATION": "manual"}, "lost before the first pass")):
            fake, report, flags = self.run_with_clocked_lock(FakeHarness(ADMIN_READ), env=env,
                                                             on_acquire=lambda lk: setattr(lk, "lost", True))
            self.assertEqual((self.rc, fake.invocations, fake.uploads), (2, [], 0), env)
            self.assertIn(why, report["note"], env)
            # a lost lease means no rotate-before either (spec: checkBeforeEachStep)
            self.assertEqual([e for e in fake.events if e[0] == "rotate" and e[2] is False], [], env)

    def test_the_lease_is_kept_to_the_hold_when_a_pass_raises(self):
        # feature-53 hold: an invocation whose call raised may still be running on the harness, so the lease is
        # not deleted; it lapses at the hold (start + harness timeout + skew). Before the hold this test expected
        # a delete, which is how a lingering session met the next run (Run QA batch f85f2e78b221).
        class Boom(FakeHarness):
            def invoke_harness(self, **kw):
                super().invoke_harness(**kw)
                raise RuntimeError("stream reset")
        import qa_agent
        fake = Boom(ADMIN_READ)
        argv, client, cfg = sys.argv, qa_agent.boto3.client, qa_agent.BotoConfig
        sys.argv = ["qa_agent.py", "--harness-arn", HARNESS_ARN, "--url", "https://app.example", "--allowed-origins",
                    "https://app.example", "--out", os.devnull, "--lock-wait", "0"]
        qa_agent.boto3.client, qa_agent.BotoConfig = (lambda *a, **k: fake), (lambda **k: None)
        real_handoff, qa_agent.make_handoff = qa_agent.make_handoff, (lambda *a, **k: FakeHandoff())
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                try:
                    qa_agent.main()
                except RuntimeError:
                    pass
        finally:
            sys.argv, qa_agent.boto3.client, qa_agent.BotoConfig = argv, client, cfg
            qa_agent.make_handoff = real_handoff
        self.assertNotIn(("delete", "ok"), fake.events)
        self.assertGreaterEqual(parse(fake.lease()["expiresAt"]), time.time() + invoke_hold.SPEC["harnessTimeoutSeconds"])
        self.assertIn(invoke_hold.SPEC["holdField"], fake.lease())


class MainRotationTest(MainTwoPassTest):
    """WS1: per-run passwords. Rotate both logins after taking the lease and before the first pass; rotate again with
    sign-out in `finally`; refuse before any harness call when the broker cannot rotate."""
    def lease_and_rotation_events(self, fake):
        return [e for e in fake.events if e[0] in ("rotate", "invoke") or e in (("put", "ok"), ("delete", "ok"))]

    def test_both_logins_rotate_inside_the_lease_around_the_passes(self):
        fake, report, flags = self.run_main(ADMIN_READ)
        self.assertEqual(self.lease_and_rotation_events(fake), [
            ("put", "ok"), ("rotate", "viewer", False), ("rotate", "admin", False),
            ("put", "ok"), ("invoke", "lease held"), ("put", "ok"), ("invoke", "lease held"),  # the hold, then the call
            ("rotate", "viewer", True), ("rotate", "admin", True), ("delete", "ok")])
        self.assertEqual((report["rotation"], flags["overall"]), ("broker", "PASS"))

    def test_the_default_rotation_is_the_broker(self):
        import qa_agent
        self.assertEqual(qa_agent.DEFAULT_ROTATION, "broker")
        self.assertEqual(qa_agent.DEFAULT_BROKER_FUNCTION, "qa-login-reset")
        fake, report, _ = self.run_main(ADMIN_READ)  # QA_ROTATION unset
        self.assertTrue(any(e[0] == "rotate" for e in fake.events))

    def test_no_admin_pass_rotates_only_the_viewer(self):
        fake, _, _ = self.run_main(ADMIN_READ, extra=("--admin-secret-id", ""))
        self.assertEqual({e[1] for e in fake.events if e[0] == "rotate"}, {"viewer"})

    def test_manual_rotation_skips_the_broker_and_says_so(self):
        fake, report, flags = self.run_main(ADMIN_READ, env={"QA_ROTATION": "manual"})
        self.assertFalse(any(e[0] == "rotate" for e in fake.events))
        self.assertEqual(report["rotation"], "manual")
        self.assertIn("rotate the QA passwords by hand", report["note"])
        # Since B4 manual skips only the rotations: the passes still signed in through the broker's handoff.
        self.assertIn("rotations were skipped", report["note"])
        self.assertIn("handoff was not", report["note"])
        self.assertNotIn("reset broker was skipped", report["note"])
        self.assertEqual(len(fake.handoff.issued), 2)  # one handoff per pass, rotation or not
        self.assertEqual(len(fake.invocations), 2)

    def test_an_unknown_rotation_mode_refuses(self):
        fake, report, _ = self.run_main(ADMIN_READ, env={"QA_ROTATION": "off"})
        self.assertEqual((self.rc, fake.invocations), (2, []))
        self.assertIn("QA_ROTATION", report["note"])

    def test_an_unreachable_broker_refuses_before_any_harness_call(self):
        fake, report, flags = self.run_main(ADMIN_READ, fake=FakeHarness(ADMIN_READ, broker="down"))
        self.assertEqual((self.rc, fake.invocations, fake.uploads), (2, [], 0))
        self.assertIn("could not rotate the QA passwords", report["note"])
        self.assertIsNone(fake.lease())  # the lease is still released

    def test_a_broker_refusal_refuses_before_any_harness_call(self):
        fake, report, _ = self.run_main(ADMIN_READ, fake=FakeHarness(ADMIN_READ, broker="refuse"))
        self.assertEqual((self.rc, fake.invocations), (2, []))
        self.assertIn("lease-not-yours", report["note"])

    def test_rotate_after_runs_when_a_pass_raises(self):
        class Boom(FakeHarness):
            def invoke_harness(self, **kw):
                super().invoke_harness(**kw)
                raise RuntimeError("stream reset")
        import qa_agent
        fake = Boom(ADMIN_READ)
        argv, client, cfg = sys.argv, qa_agent.boto3.client, qa_agent.BotoConfig
        saved = {k: os.environ.pop(k, None) for k in ("QA_ROTATION", "QA_LOCK_WAIT")}
        sys.argv = ["qa_agent.py", "--harness-arn", HARNESS_ARN, "--url", "https://app.example", "--allowed-origins",
                    "https://app.example", "--out", os.devnull, "--lock-wait", "0"]
        qa_agent.boto3.client, qa_agent.BotoConfig = (lambda *a, **k: fake), (lambda **k: None)
        real_handoff, qa_agent.make_handoff = qa_agent.make_handoff, (lambda *a, **k: FakeHandoff())
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = qa_agent.main()  # qa-session-id-fix: a failed harness call is reported (exit 4), not raised
            self.assertEqual(rc, qa_agent.EXIT_INVOKE_FAILED)
        finally:
            sys.argv, qa_agent.boto3.client, qa_agent.BotoConfig = argv, client, cfg
            qa_agent.make_handoff = real_handoff
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v
        self.assertEqual([e for e in fake.events if e[0] == "rotate"][-2:],
                         [("rotate", "viewer", True), ("rotate", "admin", True)])
        self.assertNotIn(("delete", "ok"), fake.events)  # the raised invocation may still run: the lease is kept

    def test_rotate_after_runs_after_a_lease_loss(self):
        class SlowViewer(FakeHarness):
            def invoke_harness(self, **kw):
                out = super().invoke_harness(**kw)
                self.clock.t += SPEC["ttlSeconds"]
                return out
        fake, report, _ = MainHarnessLockTest.run_with_clocked_lock(self, SlowViewer(ADMIN_READ))
        self.assertEqual(report["overall"], "UNKNOWN")
        self.assertIn(("rotate", "viewer", True), fake.events)


class RenewerView(FakeS3Lease):
    """The renewer's own S3 client: the same objects as the FakeHarness, its own event log (so a test can tell the
    renewer's writes from qa_agent.py's), and ETags that can't collide with the harness fake's."""
    def __init__(self, fake):
        super().__init__()
        self.objects, self._n = fake.objects, 1000


def start_renewer(test, fake, path):
    """harness_lock_cli.hold() in a thread, as the workflow's detached renewer runs it; stopped at test cleanup."""
    import harness_lock_cli as cli
    view, stop = RenewerView(fake), {"now": False, "installed": True}
    t = threading.Thread(target=cli.hold, args=(lambda: view, "bucket", path),
                         kwargs={"sleep": lambda s: time.sleep(0.01), "stop": stop}, daemon=True)
    with contextlib.redirect_stdout(io.StringIO()):
        t.start()
    view.halt = lambda: (stop.__setitem__("now", True), t.join(5))
    test.addCleanup(view.halt)
    return view


class LeaseHeldTest(MainTwoPassTest):
    """WS1: the workflow holds the lease from before the deploy; qa_agent.py adopts it (--lease-held <state file>)
    and never renews or releases it itself."""
    def held(self, fake, run_id=HELD_ID, lost=False, renewed_ago=10, renewer=True):
        lk = HarnessLock(fake, "bucket", "ci:5", run_id)
        lk.acquire(0)
        path = os.path.join(tempfile.mkdtemp(), "lease.json")
        harness_lock.write_state(path, {"runId": run_id, "etag": lk.etag, "acquiredAt": fmt(lk.acquired_at),
                                        "lastRenewedAt": fmt(time.time() - renewed_ago), "lost": lost, "pid": 0})
        fake.events.clear()
        if renewer:
            self.renewer = start_renewer(self, fake, path)
        return path

    def test_an_adopted_lease_is_used_and_left_to_the_workflow(self):
        fake = FakeHarness(ADMIN_READ)
        path = self.held(fake)
        fake, report, flags = self.run_main(ADMIN_READ, fake=fake,
                                            extra=("--lease-held", path, "--session-id", HELD_ID))
        self.assertEqual(flags["overall"], "PASS")
        self.assertFalse(any(e[0] in ("put", "delete") for e in fake.events))  # no lease writes by qa_agent
        self.assertEqual(fake.lease()["runId"], HELD_ID)                   # still held for the workflow
        self.assertTrue(any(e == ("rotate", "viewer", True) for e in fake.events))

    def test_a_lease_for_another_run_is_refused(self):
        fake = FakeHarness(ADMIN_READ)
        path = self.held(fake, run_id="someone-else")
        fake, report, _ = self.run_main(ADMIN_READ, fake=fake, extra=("--lease-held", path, "--session-id", HELD_ID))
        self.assertEqual((self.rc, fake.invocations), (2, []))
        self.assertIn("not this run's", report["note"])

    def test_a_lost_or_stale_held_lease_is_refused(self):
        for kw in ({"lost": True}, {"renewed_ago": SPEC["ttlSeconds"]}):
            fake = FakeHarness(ADMIN_READ)
            path = self.held(fake, renewer=False, **kw)  # a renewer would freshen the stale state
            fake, report, _ = self.run_main(ADMIN_READ, fake=fake,
                                            extra=("--lease-held", path, "--session-id", HELD_ID))
            self.assertEqual((self.rc, fake.invocations), (2, []), kw)
            self.assertIn("lease", report["note"])


def fake_of(test):
    return test.fake


class InvokeHoldMainTest(MainTwoPassTest):
    """feature-53 hold: before every invoke_harness the lease is extended to cover it and read back; after, how the
    stream ended is written to the end marker the release step reads."""
    held = LeaseHeldTest.held

    def run_held(self, fake, renewer=True, extra=()):
        path = self.held(fake, renewer=renewer)
        self.renewer_path, self.fake = path, fake
        marker = os.path.join(os.path.dirname(path), "ended.json")
        self.t0 = time.time()
        fake, report, flags = self.run_main(ADMIN_READ, fake=fake, extra=(
            "--lease-held", path, "--session-id", HELD_ID, "--ended-marker", marker, *extra))
        return fake, report, flags, path, marker

    def test_every_invocation_starts_under_a_confirmed_hold(self):
        fake, report, flags, path, marker = self.run_held(FakeHarness(ADMIN_READ))
        self.assertEqual(flags["overall"], "PASS")
        self.assertEqual(len(fake.invocations), 2)
        for exp in fake.expires_at_invoke:  # set by the renewer and read back BEFORE the call
            self.assertGreaterEqual(exp, self.t0 + invoke_hold.SPEC["harnessTimeoutSeconds"])
        self.assertTrue(any(e == ("put", "ok") for e in self.renewer.events))
        self.assertFalse(any(e[0] in ("put", "delete") for e in fake.events))  # qa_agent.py itself never wrote
        self.assertEqual(invoke_hold.read_marker(marker, HELD_ID)[0], True)
        self.assertEqual(json.load(open(marker))["invocations"], 2)
        self.assertEqual(flags["harness_ended"], "true")

    def test_no_confirmed_hold_means_no_invocation(self):
        saved = invoke_hold.SPEC["ackWaitSeconds"]
        invoke_hold.SPEC["ackWaitSeconds"] = 0.2
        try:
            fake, report, flags, path, marker = self.run_held(FakeHarness(ADMIN_READ), renewer=False)
        finally:
            invoke_hold.SPEC["ackWaitSeconds"] = saved
        self.assertEqual((self.rc, fake.invocations, flags["overall"]), (2, [], "UNKNOWN"))
        self.assertIn("could not be extended to cover an invocation", report["note"])
        self.assertIsNotNone(invoke_hold.read_hold(path))  # it asked; nobody applied it
        self.assertEqual(json.load(open(marker))["invocations"], 0)

    def test_a_stream_that_did_not_end_is_recorded_and_the_lease_is_kept(self):
        import harness_lock_cli as cli
        for stop in (None, "tool_use", "tool_result"):
            fake, report, flags, path, marker = self.run_held(FakeHarness(ADMIN_READ, stop=stop))
            self.assertEqual(flags["harness_ended"], "false", stop)
            ok, why = invoke_hold.read_marker(marker, HELD_ID)
            self.assertFalse(ok, stop)
            self.renewer.halt()
            with contextlib.redirect_stdout(io.StringIO()):
                done, msg = cli.close(fake, "bucket", path, marker)
            self.assertFalse(done, stop)
            self.assertIn("lease kept", msg)
            self.assertEqual(fake.lease()["runId"], HELD_ID, stop)
            self.assertGreaterEqual(parse(fake.lease()["expiresAt"]),
                                    self.t0 + invoke_hold.SPEC["harnessTimeoutSeconds"], stop)

    def test_a_stream_error_after_a_complete_end_is_still_not_ended(self):
        # The connection dropped after the last event: the harness may not have finished on its side.
        class LateReset(FakeHarness):
            def invoke_harness(self, **kw):
                events = super().invoke_harness(**kw)["stream"]
                def stream():
                    yield from events
                    raise ConnectionResetError("reset after metadata")
                return {"stream": stream()}
        fake, report, flags, path, marker = self.run_held(LateReset(ADMIN_READ))
        self.assertEqual(flags["harness_ended"], "false")
        self.assertIn("stream error", invoke_hold.read_marker(marker, HELD_ID)[1])

    def test_an_interrupt_mid_stream_is_not_ended_and_keeps_the_lease(self):
        # Review finding 1: GitHub cancels a job with SIGINT, which Python raises as KeyboardInterrupt mid-stream. That
        # skips every `except Exception`; the invocation must still count as not ended, so release keeps the lease.
        import harness_lock_cli as cli
        class Cancelled(FakeHarness):
            def invoke_harness(self, **kw):
                events = super().invoke_harness(**kw)["stream"]
                def stream():
                    yield from events[:2]
                    raise KeyboardInterrupt
                return {"stream": stream()}
        try:
            self.run_held(Cancelled(ADMIN_READ))
        except KeyboardInterrupt:
            pass
        path = self.renewer_path
        marker = os.path.join(os.path.dirname(path), "ended.json")
        self.renewer.halt()
        m = json.load(open(marker))
        self.assertEqual((m["ended"], m["invocations"]), (False, 1), m)
        with contextlib.redirect_stdout(io.StringIO()):
            done, msg = cli.close(fake_of(self), "bucket", path, marker)
        self.assertFalse(done, msg)
        self.assertEqual(fake_of(self).lease()["runId"], HELD_ID)

    def test_a_hold_that_fails_for_the_second_pass_withholds_the_verdict(self):
        test = self
        class RenewerDiesAfterViewer(FakeHarness):
            def invoke_harness(self, **kw):
                out = super().invoke_harness(**kw)
                test.renewer.halt()  # nobody applies the admin pass's hold
                return out
        saved = invoke_hold.SPEC["ackWaitSeconds"]
        invoke_hold.SPEC["ackWaitSeconds"] = 0.2
        try:
            fake, report, flags, path, marker = self.run_held(RenewerDiesAfterViewer(ADMIN_READ))
        finally:
            invoke_hold.SPEC["ackWaitSeconds"] = saved
        self.assertEqual(len(fake.invocations), 1)  # the admin pass was never invoked
        self.assertEqual((report["overall"], flags["overall"]), ("UNKNOWN", "UNKNOWN"))
        self.assertIn("could not be extended to cover an invocation", report["note"])
        self.assertEqual(report["skipped_passes"], ["admin"])

    def test_the_release_command_reads_the_marker(self):
        import harness_lock_cli as cli
        fake, report, flags, path, marker = self.run_held(FakeHarness(ADMIN_READ))
        self.renewer.halt()
        real = sys.modules["boto3"].client
        sys.modules["boto3"].client = lambda *a, **k: fake
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc = cli.main(["release", "--state", path, "--bucket", "bucket", "--ended-marker", marker])
        finally:
            sys.modules["boto3"].client = real
        self.assertEqual(rc, 0)
        self.assertIsNone(fake.lease())
        self.assertIn("every harness invocation ended normally", out.getvalue())

    def test_a_normal_end_lets_the_release_step_delete_the_lease(self):
        import harness_lock_cli as cli
        fake, report, flags, path, marker = self.run_held(FakeHarness(ADMIN_READ))
        self.renewer.halt()  # the release step stops the renewer first (here: the thread; there: the pid)
        done, msg = cli.close(fake, "bucket", path, marker)
        self.assertTrue(done, msg)
        self.assertIsNone(fake.lease())


class HarnessShapeTest(unittest.TestCase):
    """harness_shape.problems() against botocore 1.43.120's InvokeHarness constraints, each check and its side."""
    OK = {"harnessArn": HARNESS_ARN, "runtimeSessionId": "q" * 33, "actorId": "ci-pipeline", "messages": []}

    def one(self, **change):
        import harness_shape
        params = {**self.OK, **change}
        for k in [k for k, v in change.items() if v is None]:
            params.pop(k)
        return harness_shape.problems(params)

    def test_a_valid_call_has_no_problem(self):
        self.assertEqual(self.one(), [])
        self.assertEqual(self.one(runtimeSessionId="q" * 100), [])

    def test_each_check_and_the_side_that_enforces_it(self):
        # Sides as probed with botocore 1.43.120's ParamValidator (fixtures/invoke_harness_shape.json: checksEvidence).
        cases = {"min": (dict(runtimeSessionId="q" * 32), "client"),
                 "required": (dict(messages=None), "client"),
                 "unknown": (dict(bogus="x"), "client"),
                 "type": (dict(actorId=5), "client"),
                 "type bool is not int": (dict(maxIterations=True), "client"),
                 "max": (dict(runtimeSessionId="q" * 101), "server"),
                 "pattern start": (dict(runtimeSessionId="-" + "q" * 40), "server"),
                 "pattern inside": (dict(runtimeSessionId="q" * 40 + ".x"), "server"),
                 "arn pattern": (dict(harnessArn="arn"), "server")}
        for label, (change, side) in cases.items():
            found = self.one(**change)
            self.assertEqual(len(found), 1, (label, found))
            self.assertEqual(found[0][0], side, label)


class SessionIdFixTest(MainTwoPassTest):
    """qa-session-id-fix: the live window's run 46251365307 sent a 19-character runtimeSessionId (minimum 33)."""
    WF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".github", "workflows", "ui-qa-agent.yml")

    def test_the_workflow_session_id_is_valid_for_invoke_harness(self):
        import harness_shape
        text = open(self.WF, encoding="utf-8").read()
        job = text[text.index("\n  qa:\n"):]
        tmpl = re.search(r"^      QA_SESSION_ID: (.+)$", job, re.M).group(1).strip()
        for run_id in ("1", "46251365307", "9" * 20):
            for attempt in ("1", "99"):
                sid = tmpl.replace("${{ github.run_id }}", run_id).replace("${{ github.run_attempt }}", attempt)
                self.assertNotIn("${{", sid)
                for one in (sid, f"{sid}-admin"):
                    params = {"harnessArn": HARNESS_ARN, "runtimeSessionId": one, "actorId": "ci-pipeline", "messages": []}
                    self.assertEqual(harness_shape.problems(params), [], one)

    def test_the_shape_is_the_pinned_botocores(self):
        import harness_shape
        text = open(self.WF, encoding="utf-8").read()
        pin = re.search(r"pip install boto3==([0-9.]+)", text).group(1)
        self.assertEqual(harness_shape.SHAPE["source"]["version"], pin)  # boto3 and botocore share the version
        rid = harness_shape.SHAPE["members"]["runtimeSessionId"]
        self.assertEqual((rid["min"], rid["max"], rid["pattern"]), (33, 100, "[a-zA-Z0-9][a-zA-Z0-9-_]*"))
        self.assertEqual(harness_shape.problems({"harnessArn": HARNESS_ARN, "runtimeSessionId": "qa-ci-46251365307-1",
                                                 "messages": []})[0][0], "client")  # what the live window hit

    def test_a_short_session_id_is_refused_before_the_lease_and_any_rotation(self):
        fake, report, flags = self.run_main(ADMIN_READ, extra=("--session-id", "qa-ci-46251365307-1"))
        self.assertEqual((self.rc, fake.invocations, flags["overall"]), (2, [], "UNKNOWN"))
        self.assertEqual([e for e in fake.events if e[0] in ("put", "rotate")], [])
        self.assertIn("runtimeSessionId", report["note"])

    def test_a_short_session_id_is_refused_before_adopting_a_held_lease(self):
        fake = FakeHarness(ADMIN_READ)
        path = LeaseHeldTest.held(self, fake, run_id="qa-ci-46251365307-1", renewer=False)
        fake, report, _ = self.run_main(ADMIN_READ, fake=fake,
                                        extra=("--lease-held", path, "--session-id", "qa-ci-46251365307-1"))
        self.assertEqual((self.rc, fake.invocations), (2, []))
        self.assertEqual([e for e in fake.events if e[0] == "rotate"], [])
        self.assertIn("runtimeSessionId", report["note"])

    def test_the_exit_codes_are_distinct(self):
        import qa_agent
        codes = {"blocking findings": 1, "refused": 2, "not started": qa_agent.EXIT_NOT_STARTED,
                 "invoke failed": qa_agent.EXIT_INVOKE_FAILED, "stage error": qa_agent.EXIT_STAGE_ERROR}
        self.assertEqual(len(set(codes.values())), len(codes))
        self.assertEqual((qa_agent.EXIT_NOT_STARTED, qa_agent.EXIT_INVOKE_FAILED), (3, 4))
        fake, report, flags = self.run_main(ADMIN_READ)
        self.assertEqual((self.rc, flags["harness_call"]), (0, "ok"))

    def test_a_param_validation_error_from_elsewhere_is_not_labelled_not_started(self):
        # Review: the label must follow where the error came from, not its type.
        import qa_agent
        real = invoke_hold.InvokeGuard.before
        def boom(guard):
            raise qa_agent.ParamValidationError(report="from the hold write, not from invoke_harness")
        invoke_hold.InvokeGuard.before = boom
        try:
            fake, report, flags = self.run_main(ADMIN_READ)
        finally:
            invoke_hold.InvokeGuard.before = real
        self.assertEqual(fake.invocations, [])
        self.assertEqual((self.rc, flags["harness_call"]), (qa_agent.EXIT_STAGE_ERROR, "error"))

    def test_a_stage_bug_with_no_call_in_doubt_is_an_error_with_its_traceback(self):
        import qa_agent
        real = qa_agent.merge_reports
        qa_agent.merge_reports = lambda passes: {}["no such key"]
        try:
            fake, report, flags = self.run_main(ADMIN_READ)
        finally:
            qa_agent.merge_reports = real
        self.assertEqual(len(fake.invocations), 2)  # both passes ended normally before the bug
        self.assertEqual((self.rc, flags["harness_call"]), (qa_agent.EXIT_STAGE_ERROR, "error"))
        self.assertIn("Traceback (most recent call last)", self.stderr.getvalue())
        self.assertIn("KeyError", self.stderr.getvalue())
        self.assertEqual(fake.events[-1], ("delete", "ok"))  # nothing in doubt: the lease is released

    def test_a_cancel_still_propagates(self):
        fake = self.rejecting(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.run_main(ADMIN_READ, fake=fake)

    def test_the_workflow_fails_on_a_harness_call_that_failed_or_never_started(self):
        st = workflow_steps(self.WF, "qa"); names = [x["name"] for x in st]
        step = st[names.index("Fail check if the harness call failed")]
        self.assertIn("always()", step["if"])
        self.assertGreater(names.index("Fail check if the harness call failed"), names.index("Release the UI harness lease"))
        text = open(self.WF, encoding="utf-8").read()
        block = text[text.index("name: Fail check if the harness call failed"):]
        block = block[:block.index("\n      - ")]
        self.assertIn("steps.qa.outputs.harness_call", block)
        arms = dict(re.findall(r"^\s+([a-z-]+)\) (.*)$", block, re.M))  # the case arms, not comments
        self.assertEqual(set(arms), {"not-started", "failed", "error"})
        for kind, cmd in arms.items():
            self.assertIn("::error::", cmd, kind)
            self.assertTrue(cmd.rstrip().endswith("exit 1;;"), kind)

    def test_the_admin_passs_id_is_checked_too(self):
        # 95 characters is fine for the viewer pass; with "-admin" it is 101, over the service's maximum.
        sid = "q" * 95
        fake, report, _ = self.run_main(ADMIN_READ, extra=("--session-id", sid))
        self.assertEqual((self.rc, fake.invocations), (2, []))
        self.assertEqual([e for e in fake.events if e[0] in ("put", "rotate")], [])
        self.assertIn("at most 100", report["note"])

    def test_a_service_side_problem_is_refused_up_front_too(self):
        # botocore would send a bad ARN and the service would refuse it: still refused here, before the lease.
        fake, report, _ = self.run_main(ADMIN_READ, extra=("--harness-arn", "arn:aws:bedrock-agentcore:us-east-1:0:harness/x"))
        self.assertEqual((self.rc, fake.invocations), (2, []))
        self.assertEqual([e for e in fake.events if e[0] in ("put", "rotate")], [])
        self.assertIn("harnessArn", report["note"])

    def rejecting(self, error):
        class Rejecting(FakeHarness):
            def invoke_harness(self, **kw):
                raise error
        return Rejecting(ADMIN_READ)

    def test_a_param_validation_error_from_the_call_is_not_started_and_releases(self):
        import qa_agent
        fake = self.rejecting(qa_agent.ParamValidationError(report="Invalid length for parameter x"))
        fake, report, flags = self.run_main(ADMIN_READ, fake=fake)
        self.assertEqual(fake.events[-1], ("delete", "ok"))   # released at once: nothing was sent
        self.assertIsNone(fake.lease())
        # Commander, run #251: the step reported success though nothing was invoked. A distinct exit code and outputs.
        self.assertEqual(self.rc, qa_agent.EXIT_NOT_STARTED)
        self.assertEqual((flags["overall"], flags["harness_call"]), ("UNKNOWN", "not-started"))
        self.assertIn("ParamValidationError", report["note"])

    def test_any_other_error_from_the_call_still_keeps_the_lease(self):
        import qa_agent
        class Sub(qa_agent.ParamValidationError):
            pass
        for err in (S3Error("ValidationException", 400), TimeoutError("read timed out"), Sub(report="x")):
            fake = self.rejecting(err)
            fake, report, flags = self.run_main(ADMIN_READ, fake=fake)
            self.assertNotIn(("delete", "ok"), fake.events, type(err).__name__)
            self.assertIsNotNone(fake.lease(), type(err).__name__)
            self.assertEqual(self.rc, qa_agent.EXIT_INVOKE_FAILED, type(err).__name__)
            self.assertEqual((flags["overall"], flags["harness_call"]), ("UNKNOWN", "failed"), type(err).__name__)

    def test_the_marker_says_not_started(self):
        import qa_agent
        fake = self.rejecting(qa_agent.ParamValidationError(report="x"))
        path = LeaseHeldTest.held(self, fake, renewer=True)
        marker = os.path.join(os.path.dirname(path), "ended.json")
        self.run_main(ADMIN_READ, fake=fake, extra=("--lease-held", path, "--session-id", HELD_ID, "--ended-marker", marker))
        m = json.load(open(marker))
        self.assertEqual((m["ended"], m["invocations"]), (True, 1))
        self.assertIn("not started", m["reasons"][0])


class SafeStreamHandoffTest(unittest.TestCase):
    """B4: the early delete fires once, when the handoff script's tool result has arrived, never before."""
    def stream(self, script, order):
        def ev():
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockStart": {"contentBlockIndex": 1, "start": {"toolUse": {"name": "browser"}}}}
            yield {"contentBlockDelta": {"contentBlockIndex": 1, "delta": {"toolUse": {"input": json.dumps(
                {"browser_input": {"action": {"type": "evaluate", "script": script}}})}}}}
            yield {"contentBlockStop": {"contentBlockIndex": 1}}
            order.append("tool use emitted")
            yield {"messageStop": {"stopReason": "tool_use"}}
            yield {"metadata": {}}
            yield {"messageStart": {"role": "user"}}
            yield {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "{\"filled\": true}"}}}
            order.append("tool result streamed")
            yield {"messageStop": {"stopReason": "tool_result"}}
            order.append("after tool result")
            yield {"messageStart": {"role": "assistant"}}
            yield {"messageStop": {"stopReason": "end_turn"}}
            yield {"metadata": {}}
        return {"stream": ev()}

    def test_it_fires_once_after_the_tool_result(self):
        from qa_agent import safe_stream
        order = []
        safe_stream(self.stream(login_handoff.script_for(HANDOFF_URL.format(key="0" * 32)), order), [],
                    after_handoff=lambda: order.append("DELETE"))
        self.assertEqual(order, ["tool use emitted", "tool result streamed", "DELETE", "after tool result"])

    def test_not_for_any_other_script(self):
        from qa_agent import safe_stream
        order = []
        safe_stream(self.stream("document.title", order), [], after_handoff=lambda: order.append("DELETE"))
        self.assertNotIn("DELETE", order)


class BrokerHandoffProviderTest(unittest.TestCase):
    class Lam:
        def __init__(self, replies):
            self.replies, self.calls = list(replies), []

        def invoke(self, FunctionName, InvocationType, Payload):
            self.calls.append(json.loads(Payload))
            return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(self.replies.pop(0)).encode())}

    def test_issue_prints_the_version_and_delete_runs_once(self):
        import qa_agent
        url = HANDOFF_URL.format(key="a" * 32)
        lam = self.Lam([{"ok": True, "url": url, "key": "handoff/" + "a" * 32 + ".json", "versionId": "v7"}, {"ok": True}])
        h = qa_agent.BrokerHandoff(lam, "qa-login-reset", "run-1")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            got = h.issue("viewer", "token-monitor-demo/login-creds-viewer")
        self.assertEqual(got, (url, "handoff/" + "a" * 32 + ".json"))
        self.assertIn("secret version v7", out.getvalue())
        self.assertEqual(lam.calls[0], {"action": "handoff", "secret": "viewer", "runId": "run-1"})
        h.delete(got[1]); h.delete(got[1])
        self.assertEqual([c["action"] for c in lam.calls], ["handoff", "release-handoff"])

    def test_a_refusal_raises(self):
        import qa_agent
        h = qa_agent.BrokerHandoff(self.Lam([{"ok": False, "error": "lease-not-yours"}, {"ok": False, "error": "no-lease"}]), "f", "r")
        with self.assertRaises(RuntimeError):
            h.issue("viewer", "s")
        with self.assertRaises(RuntimeError):
            h.delete("handoff/" + "b" * 32 + ".json")


class LoginHandoffMainTest(MainTwoPassTest):
    """B4 proposal test 4 (provider side): a handoff per pass, deleted however the pass ends; none, no sign-in."""
    def test_the_real_provider_asks_the_broker_and_releases_each_key(self):
        import qa_agent
        fake = FakeHarness(ADMIN_READ)
        made = {}
        def factory(args, run_id):
            made["run_id"] = run_id
            return qa_agent.BrokerHandoff(fake, "qa-login-reset", run_id)
        fake, report, flags = self.run_main(ADMIN_READ, fake=fake, handoff_factory=factory)
        ev = [e for e in fake.events if e[0] in ("handoff", "release-handoff")]
        self.assertEqual([e[0] for e in ev], ["handoff", "release-handoff", "handoff", "release-handoff"])
        self.assertEqual([e[1] for e in ev if e[0] == "handoff"], ["viewer", "admin"])
        self.assertEqual(made["run_id"], fake.invocations[0]["runtimeSessionId"])  # the lease's runId
        self.assertIn("secret version v-viewer", self.stdout.getvalue())
        self.assertEqual(flags["overall"], "PASS")

    def test_the_handoff_is_deleted_even_when_the_pass_raises(self):
        class Boom(FakeHarness):
            def invoke_harness(self, **kw):
                super().invoke_harness(**kw)
                raise RuntimeError("stream reset")
        fake = Boom(ADMIN_READ)
        fake, report, flags = self.run_main(ADMIN_READ, fake=fake)
        self.assertEqual(len(fake.handoff.issued), 1)
        self.assertEqual(fake.handoff.deleted, [fake.handoff.issued[0][2]])

    def test_no_handoff_means_no_invocation_and_no_verdict(self):
        fake = FakeHarness(ADMIN_READ)
        fake.handoff = FakeHandoff(fail=True)
        fake, report, flags = self.run_main(ADMIN_READ, fake=fake)
        self.assertEqual((self.rc, fake.invocations, flags["overall"]), (2, [], "UNKNOWN"))
        self.assertIn("login handoff could not be issued", report["note"])
        self.assertEqual(fake.handoff.deleted, [])

    def test_a_handoff_that_fails_for_the_admin_pass_withholds_the_verdict(self):
        class FailSecond(FakeHandoff):
            def issue(self, login, secret_id):
                if login == "admin":
                    raise RuntimeError("down")
                return super().issue(login, secret_id)
        fake = FakeHarness(ADMIN_READ)
        fake.handoff = FailSecond()
        fake, report, flags = self.run_main(ADMIN_READ, fake=fake)
        self.assertEqual(len(fake.invocations), 1)
        self.assertEqual((report["overall"], report["skipped_passes"]), ("UNKNOWN", ["admin"]))

    def test_a_handoff_url_that_is_not_one_is_refused(self):
        class Odd(FakeHandoff):
            def issue(self, login, secret_id):
                return "https://evil.example/x.json", "k"
        fake = FakeHarness(ADMIN_READ)
        fake.handoff = Odd()
        fake, report, flags = self.run_main(ADMIN_READ, fake=fake)
        self.assertEqual((self.rc, fake.invocations), (2, []))


class OwnLockHoldTest(MainTwoPassTest):
    """Without --lease-held, qa_agent.py's own HoldingLock carries the hold, and it releases only after a normal end."""
    def test_invocations_are_held_and_a_normal_end_releases(self):
        t0 = time.time()
        fake, report, flags = self.run_main(ADMIN_READ)
        for exp in fake.expires_at_invoke:
            self.assertGreaterEqual(exp, t0 + invoke_hold.SPEC["harnessTimeoutSeconds"])
        self.assertEqual(fake.events[-1], ("delete", "ok"))
        self.assertEqual(flags["harness_ended"], "true")

    def test_an_interrupt_mid_stream_keeps_the_own_lock(self):
        class Cancelled(FakeHarness):
            def invoke_harness(self, **kw):
                events = super().invoke_harness(**kw)["stream"]
                def stream():
                    yield from events[:2]
                    raise KeyboardInterrupt
                return {"stream": stream()}
        fake = Cancelled(ADMIN_READ)
        try:
            self.run_main(ADMIN_READ, fake=fake)
        except KeyboardInterrupt:
            pass
        self.assertNotIn(("delete", "ok"), fake.events)
        self.assertIsNotNone(fake.lease())

    def test_the_stream_kind_lines_carry_no_content(self):
        # Commander review: the per-invocation log line is event kinds only. The fake's stream carries the typed
        # password ("hunter2-secret") and the agent's text; neither may reach that line.
        fake, report, flags = self.run_main(ADMIN_READ)
        lines = [l for l in self.stdout.getvalue().splitlines() if " stream: " in l]
        self.assertEqual(len(lines), 2)
        for line in lines:
            kinds = line.split(" stream: ", 1)[1].split(" -> ")[0]
            self.assertRegex(kinds, r"^(S|M|H|bs|bd|be|P:[a-z_]+|\[[A-Za-z]+\])(\*\d+)?( (S|M|H|bs|bd|be|P:[a-z_]+|\[[A-Za-z]+\])(\*\d+)?)*$")
            self.assertNotIn("hunter2", line)
            self.assertNotIn("explored", line)

    def test_a_stream_that_did_not_end_keeps_the_lease_to_the_hold(self):
        t0 = time.time()
        fake, report, flags = self.run_main(ADMIN_READ, fake=FakeHarness(ADMIN_READ, stop=None))
        self.assertNotIn(("delete", "ok"), fake.events)
        self.assertEqual(flags["harness_ended"], "false")
        self.assertGreaterEqual(parse(fake.lease()["expiresAt"]), t0 + invoke_hold.SPEC["harnessTimeoutSeconds"])

    def test_a_busy_lease_kept_for_a_running_invocation_says_so(self):
        fake = FakeHarness(ADMIN_READ)
        other = HoldingLock(fake, "bucket", "ci:8", "qa-ci-8-1")
        other.acquire(0)
        other.extend_to(invoke_hold.hold_for(time.time()))
        fake, report, _ = self.run_main(ADMIN_READ, fake=fake)
        self.assertEqual((self.rc, fake.invocations), (2, []))
        self.assertIn("may still be running", report["note"])
        self.assertIn("qa-ci-8-1", report["note"])


class HarnessLockCliTest(unittest.TestCase):
    """WS1: harness_lock_cli.py takes the lease for the whole job; its renewer is the single holder of the latest ETag."""
    def test_acquire_writes_the_state_and_release_deletes_with_the_latest_etag(self):
        import tempfile
        import harness_lock_cli as cli
        s3, clock = FakeS3Lease(), Clock()
        path = os.path.join(tempfile.mkdtemp(), "lease.json")
        cli.acquire(s3, "bucket", "run-9", path, wait=0, owner="ci:9", spawn=False, clock=clock, sleep=clock.sleep)
        st = harness_lock.read_state(path)
        self.assertEqual((st["runId"], st["lost"]), ("run-9", False))
        self.assertEqual(st["etag"], s3.objects[SPEC["key"]][1])
        clock.t += SPEC["renewEverySeconds"]
        self.assertTrue(cli.hold_step(s3, "bucket", path, clock=clock))       # one renewer beat
        st2 = harness_lock.read_state(path)
        self.assertNotEqual(st2["etag"], st["etag"])                          # the ETag moved, and the state has it
        self.assertEqual(st2["acquiredAt"], st["acquiredAt"])
        self.assertTrue(cli.release(s3, "bucket", path, clock=clock))
        self.assertIsNone(s3.lease())

    def test_release_never_deletes_another_runs_lease(self):
        import tempfile
        import harness_lock_cli as cli
        s3, clock = FakeS3Lease(), Clock()
        path = os.path.join(tempfile.mkdtemp(), "lease.json")
        cli.acquire(s3, "bucket", "run-9", path, wait=0, owner="ci:9", spawn=False, clock=clock, sleep=clock.sleep)
        clock.t += SPEC["ttlSeconds"] + SPEC["clockSkewSeconds"]
        HarnessLock(s3, "bucket", "ci:10", "run-10", clock=clock, sleep=clock.sleep).acquire(0)
        self.assertFalse(cli.release(s3, "bucket", path, clock=clock))
        self.assertEqual(s3.lease()["runId"], "run-10")

    def test_a_renewer_that_loses_the_lease_records_it(self):
        import tempfile
        import harness_lock_cli as cli
        s3, clock = FakeS3Lease(), Clock()
        path = os.path.join(tempfile.mkdtemp(), "lease.json")
        cli.acquire(s3, "bucket", "run-9", path, wait=0, owner="ci:9", spawn=False, clock=clock, sleep=clock.sleep)
        clock.t += SPEC["ttlSeconds"] + SPEC["clockSkewSeconds"]
        HarnessLock(s3, "bucket", "ci:10", "run-10", clock=clock, sleep=clock.sleep).acquire(0)
        self.assertFalse(cli.hold_step(s3, "bucket", path, clock=clock))
        self.assertTrue(harness_lock.read_state(path)["lost"])


class CloseTest(unittest.TestCase):
    """harness_lock_cli.close(): the release step deletes the lease only when no invocation may still be running."""
    def setUp(self):
        import harness_lock_cli as cli
        self.cli, self.s3, self.clock = cli, FakeS3Lease(), Clock()
        self.path = os.path.join(tempfile.mkdtemp(), "lease.json")
        self.marker = self.path + ".ended"
        cli.acquire(self.s3, "bucket", "run-9", self.path, wait=0, owner="ci:9", spawn=False, clock=self.clock,
                    sleep=self.clock.sleep)

    def close(self, marker=True):
        return self.cli.close(self.s3, "bucket", self.path, self.marker if marker else "", clock=self.clock)

    def test_no_hold_was_asked_for_so_it_releases_even_without_a_marker(self):
        self.assertTrue(self.close(marker=False)[0])
        self.assertIsNone(self.s3.lease())

    def test_a_hold_and_a_normal_end_releases(self):
        invoke_hold.request_hold(self.path, invoke_hold.hold_for(self.clock.t))
        invoke_hold.write_marker(self.marker, "run-9", [{"ended": True, "why": "ended"}])
        self.assertTrue(self.close()[0])

    def test_a_hold_without_a_normal_end_keeps_the_lease(self):
        invoke_hold.request_hold(self.path, invoke_hold.hold_for(self.clock.t))
        for ends, run in (([{"ended": False, "why": "no messageStop"}], "run-9"), ([], "run-other"), (None, None)):
            if ends is None:
                os.path.exists(self.marker) and os.remove(self.marker)
            else:
                invoke_hold.write_marker(self.marker, run, ends)
            done, msg = self.close()
            self.assertFalse(done, run)
            self.assertIn("lease kept", msg)
            self.assertEqual(self.s3.lease()["runId"], "run-9")
        self.assertFalse(self.close(marker=False)[0])

    def test_a_corrupt_hold_file_keeps_the_lease(self):
        invoke_hold.write_marker(self.marker, "run-9", [])
        with open(invoke_hold.hold_path(self.path), "w") as f:
            f.write("{")
        done, msg = self.close()
        self.assertFalse(done)
        self.assertIn("can't be read", msg)
        self.assertEqual(self.s3.lease()["runId"], "run-9")

    def test_a_hold_that_has_passed_releases(self):
        until = invoke_hold.hold_for(self.clock.t)
        invoke_hold.request_hold(self.path, until)
        self.clock.t = until
        self.assertTrue(self.close(marker=False)[0])


class RenewerHoldTest(unittest.TestCase):
    """The renewer applies a requested hold at once, and no later beat shortens it."""
    def test_a_hold_is_applied_within_a_second_and_kept(self):
        import harness_lock_cli as cli
        s3, clock = FakeS3Lease(), Clock()
        path = os.path.join(tempfile.mkdtemp(), "lease.json")
        cli.acquire(s3, "bucket", "run-9", path, wait=0, owner="ci:9", spawn=False, clock=clock, sleep=clock.sleep)
        start, stop, seen = clock.t, {"now": False, "installed": True}, {}
        until = invoke_hold.hold_for(start + 10)
        def sleep(sec):
            clock.t += sec
            if clock.t == start + 10:
                invoke_hold.request_hold(path, until)
                seen["puts"] = sum(1 for e in s3.events if e == ("put", "ok"))
            if clock.t == start + 11:
                seen["exp"] = parse(s3.lease()["expiresAt"])
            if clock.t >= start + 3 * SPEC["renewEverySeconds"] + 20:
                stop["now"] = True
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cli.hold(lambda: s3, "bucket", path, clock=clock, sleep=sleep, stop=stop)
        self.assertEqual(seen["exp"], until)                       # one second after the request
        self.assertEqual(s3.lease()[invoke_hold.SPEC["holdField"]], fmt(until))
        self.assertGreaterEqual(parse(s3.lease()["expiresAt"]), until)  # three regular beats later
        self.assertIn("hold applied", out.getvalue())
        self.assertEqual(sum(1 for e in s3.events if e == ("put", "ok")) - seen["puts"], 1 + 3)  # the hold beat + 3


class RenewerOwnerTest(unittest.TestCase):
    def test_the_renewer_keeps_the_leases_owner(self):
        # Live window 46251365307: the renewer rebuilt the lease with owner "" and the busy message showed "()".
        import harness_lock_cli as cli
        s3, clock = FakeS3Lease(), Clock()
        path = os.path.join(tempfile.mkdtemp(), "lease.json")
        cli.acquire(s3, "bucket", "run-9", path, wait=0, owner="ci:9", spawn=False, clock=clock, sleep=clock.sleep)
        invoke_hold.request_hold(path, invoke_hold.hold_for(clock.t))
        start, stop = clock.t, {"now": False, "installed": True}
        def sleep(sec):
            clock.t += sec
            stop["now"] = clock.t >= start + 2
        with contextlib.redirect_stdout(io.StringIO()):
            cli.hold(lambda: s3, "bucket", path, clock=clock, sleep=sleep, stop=stop, owner="ci:9")
        self.assertEqual(s3.lease()["owner"], "ci:9")
        self.assertIn(invoke_hold.SPEC["holdField"], s3.lease())

    def test_the_hold_command_passes_the_jobs_owner(self):
        import harness_lock_cli as cli
        s3, clock = FakeS3Lease(), Clock()
        path = os.path.join(tempfile.mkdtemp(), "lease.json")
        cli.acquire(s3, "bucket", "run-7", path, wait=0, owner="ci:7", spawn=False, clock=clock, sleep=clock.sleep)
        seen = {}
        real_factory, real_hold = cli.s3_factory, cli.hold
        cli.s3_factory = lambda region, run_id: ((lambda: s3), "web identity")
        cli.hold = lambda factory, bucket, state, **kw: (seen.update(kw), 0)[1]
        saved = os.environ.get("GITHUB_RUN_ID")
        os.environ["GITHUB_RUN_ID"] = "7"
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["hold", "--state", path, "--bucket", "b1"])
        finally:
            cli.s3_factory, cli.hold = real_factory, real_hold
            os.environ.pop("GITHUB_RUN_ID") if saved is None else os.environ.__setitem__("GITHUB_RUN_ID", saved)
        self.assertEqual(seen.get("owner"), "ci:7")


class RenewerHoldRetryTest(unittest.TestCase):
    def test_a_hold_whose_write_failed_is_tried_again_next_second(self):
        import harness_lock_cli as cli
        s3, clock = FakeS3Lease(), Clock()
        path = os.path.join(tempfile.mkdtemp(), "lease.json")
        cli.acquire(s3, "bucket", "run-9", path, wait=0, owner="ci:9", spawn=False, clock=clock, sleep=clock.sleep)
        until = invoke_hold.hold_for(clock.t)
        invoke_hold.request_hold(path, until)
        fails = {"n": 1}
        real_put = s3.put_object
        def flaky_put(**kw):
            if fails["n"]:
                fails["n"] -= 1
                raise S3Error("SlowDown", 503)  # transient: the beat is skipped, the lease is not lost
            return real_put(**kw)
        s3.put_object = flaky_put
        start, stop = clock.t, {"now": False, "installed": True}
        def sleep(sec):
            clock.t += sec
            stop["now"] = clock.t >= start + 3
        with contextlib.redirect_stdout(io.StringIO()):
            cli.hold(lambda: s3, "bucket", path, clock=clock, sleep=sleep, stop=stop)
        self.assertEqual(parse(s3.lease()["expiresAt"]), until)  # applied on the retry, one second later


class RenewerCredentialsTest(unittest.TestCase):
    """Review must-fix 1: the renewer refreshes its own credentials through the job's OIDC token."""
    class FakeSts:
        def __init__(self, clock, life=3600):
            self.clock, self.life, self.calls, self.fail = clock, life, [], None

        def assume_role_with_web_identity(self, **kw):
            self.calls.append(kw)
            if self.fail:
                raise self.fail
            n = len(self.calls)
            return {"Credentials": {"AccessKeyId": f"AK{n}", "SecretAccessKey": f"SK{n}", "SessionToken": f"ST{n}",
                                    "Expiration": self.clock() + self.life}}

    def make(self):
        import harness_lock_cli as cli
        clock = Clock()
        sts, tokens = self.FakeSts(clock), []
        def token():
            tokens.append(f"tok{len(tokens) + 1}")
            return tokens[-1]
        return cli, clock, sts, tokens, cli.WebIdentityCredentials("arn:aws:iam::111122223333:role/R", "qa-lease-x", token, sts, clock=clock)

    def test_the_first_call_assumes_the_role_with_a_fresh_token(self):
        cli, clock, sts, tokens, c = self.make()
        self.assertEqual(c.current(), {"aws_access_key_id": "AK1", "aws_secret_access_key": "SK1", "aws_session_token": "ST1"})
        self.assertEqual(sts.calls, [{"RoleArn": "arn:aws:iam::111122223333:role/R", "RoleSessionName": "qa-lease-x",
                                      "WebIdentityToken": "tok1", "DurationSeconds": cli.SESSION_SECONDS}])

    def test_it_refreshes_only_inside_the_margin_and_each_time_with_a_new_token(self):
        cli, clock, sts, tokens, c = self.make()
        c.current()
        clock.t += cli.SESSION_SECONDS - cli.REFRESH_MARGIN_SECONDS - 1
        self.assertEqual(c.current()["aws_access_key_id"], "AK1")
        self.assertEqual(len(sts.calls), 1)
        clock.t += 1
        self.assertEqual(c.current()["aws_access_key_id"], "AK2")
        self.assertEqual([k["WebIdentityToken"] for k in sts.calls], ["tok1", "tok2"])
        # across a 150-minute job, the credentials never lapse
        for _ in range(150 * 60 // SPEC["renewEverySeconds"]):
            clock.t += SPEC["renewEverySeconds"]
            c.current()
            self.assertLess(clock.t, c.expires_at)

    def test_a_failed_refresh_keeps_the_old_credentials_until_they_expire(self):
        cli, clock, sts, tokens, c = self.make()
        c.current()
        sts.fail = S3Error("InvalidIdentityToken", 400)
        clock.t += cli.SESSION_SECONDS - 60
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(c.current()["aws_access_key_id"], "AK1")
        clock.t += 60
        with self.assertRaises(RuntimeError) as e:
            c.current()
        self.assertNotIn("tok", str(e.exception) + out.getvalue())  # no token text in what it prints or raises

    def test_a_first_refresh_that_fails_raises(self):
        cli, clock, sts, tokens, c = self.make()
        sts.fail = RuntimeError("boom tok1")
        with self.assertRaises(RuntimeError) as e:
            c.current()
        self.assertNotIn("tok1", str(e.exception))

    def test_session_name_is_valid_for_sts(self):
        import harness_lock_cli as cli
        self.assertEqual(cli.session_name("qa-ci-123-1"), "qa-lease-qa-ci-123-1")
        n = cli.session_name("a b/c" * 30)
        self.assertLessEqual(len(n), 64)
        self.assertRegex(n, r"^[\w+=,.@-]+$")

    def test_s3_factory_uses_web_identity_only_when_the_job_provides_it(self):
        import harness_lock_cli as cli
        made = []
        def make_client(name, **kw):
            made.append((name, kw))
            return (name, kw.get("aws_access_key_id"))
        full = {"QA_RENEWER_ROLE_ARN": "arn:aws:iam::111122223333:role/R", "ACTIONS_ID_TOKEN_REQUEST_URL": "https://t/?x=1",
                "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "b"}
        clock = Clock()
        f, how = cli.s3_factory("us-east-1", "run-1", env=full, make_client=make_client, sts=self.FakeSts(clock),
                                fetch_token=lambda: "t")
        self.assertEqual(how, "web identity")
        self.assertEqual(f(), ("s3", "AK1"))
        for missing in full:
            env = {k: v for k, v in full.items() if k != missing}
            f, how = cli.s3_factory("us-east-1", "run-1", env=env, make_client=make_client, fetch_token=lambda: "t")
            self.assertEqual(how, "inherited credentials", missing)
            self.assertIs(f(), f())  # one client, reused
            self.assertEqual(f(), ("s3", None))

    def test_the_oidc_token_request(self):
        import harness_lock_cli as cli
        seen = {}
        class Resp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        def fake_urlopen(req, timeout):
            seen["url"], seen["auth"], seen["timeout"] = req.full_url, req.get_header("Authorization"), timeout
            return Resp(b'{"value": "the-jwt"}')
        real = cli.urllib.request.urlopen
        cli.urllib.request.urlopen = fake_urlopen
        env = {"ACTIONS_ID_TOKEN_REQUEST_URL": "https://t.example/token?api-version=2.0", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "bear"}
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            self.assertEqual(cli.github_oidc_token(), "the-jwt")
        finally:
            cli.urllib.request.urlopen = real
            for k, v in saved.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual(seen, {"url": "https://t.example/token?api-version=2.0&audience=sts.amazonaws.com",
                                "auth": "bearer bear", "timeout": 30})


class RenewerMainTest(unittest.TestCase):
    def test_the_hold_command_builds_its_client_through_s3_factory_for_the_states_run(self):
        import tempfile
        import harness_lock_cli as cli
        s3, clock = FakeS3Lease(), Clock()
        path = os.path.join(tempfile.mkdtemp(), "lease.json")
        cli.acquire(s3, "bucket", "run-7", path, wait=0, owner="ci:7", spawn=False, clock=clock, sleep=clock.sleep)
        seen, sentinel = {}, object()
        real_factory, real_hold = cli.s3_factory, cli.hold
        cli.s3_factory = lambda region, run_id: (seen.update(region=region, run_id=run_id), (sentinel, "web identity"))[1]
        cli.hold = lambda factory, bucket, state, **kw: (seen.update(factory=factory, bucket=bucket, state=state), 0)[1]
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc = cli.main(["hold", "--state", path, "--bucket", "b1", "--region", "eu-west-1"])
        finally:
            cli.s3_factory, cli.hold = real_factory, real_hold
        self.assertEqual(rc, 0)
        self.assertEqual(seen, {"region": "eu-west-1", "run_id": "run-7", "factory": sentinel, "bucket": "b1", "state": path})
        self.assertIn("renewer started (web identity)", out.getvalue())


class RenewerLoopTest(unittest.TestCase):
    """hold(): one beat per renewEverySeconds; a beat with no client is skipped, not fatal."""
    def run_hold(self, factory, seconds, path, s3=None):
        import harness_lock_cli as cli
        clock, stop = Clock(), {"now": False, "installed": True}
        def sleep(s):
            clock.t += s
            if clock.t >= start + seconds:
                stop["now"] = True
        start = clock.t
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.hold(factory, "bucket", path, clock=clock, sleep=sleep, stop=stop)
        return rc, out.getvalue(), clock

    def setup_lease(self):
        import tempfile
        import harness_lock_cli as cli
        s3, clock = FakeS3Lease(), Clock()
        path = os.path.join(tempfile.mkdtemp(), "lease.json")
        cli.acquire(s3, "bucket", "run-9", path, wait=0, owner="ci:9", spawn=False, clock=clock, sleep=clock.sleep)
        return s3, path

    def test_it_renews_every_period_and_stops_on_request(self):
        s3, path = self.setup_lease()
        calls = []
        rc, out, _ = self.run_hold(lambda: (calls.append(1), s3)[1], 3 * SPEC["renewEverySeconds"] + 5, path)
        self.assertEqual((rc, len(calls)), (0, 4))  # at 0, P, 2P, 3P
        self.assertEqual(harness_lock.read_state(path)["etag"], s3.objects[SPEC["key"]][1])

    def test_a_factory_failure_skips_the_beat_and_leaves_the_state(self):
        s3, path = self.setup_lease()
        before = harness_lock.read_state(path)
        def broken():
            raise RuntimeError("renewer credentials: refresh failed (ClientError)")
        rc, out, _ = self.run_hold(broken, SPEC["renewEverySeconds"] + 5, path)
        self.assertEqual(rc, 0)
        self.assertEqual(out.count("beat skipped"), 2)
        self.assertEqual(harness_lock.read_state(path), before)

    def test_it_returns_1_once_the_lease_is_lost(self):
        s3, path = self.setup_lease()
        s3.objects.clear()  # someone else's takeover removed ours
        rc, out, _ = self.run_hold(lambda: s3, 10 * SPEC["renewEverySeconds"], path)
        self.assertEqual(rc, 1)
        self.assertIn("lease lost", out)


def workflow_steps(path, job):
    """(name, if, run) for every step of `job`, in order. A line parser for this repo's workflow layout (stdlib only,
    like the rest of this suite); it fails loudly if the layout changes under it."""
    lines = open(path, encoding="utf-8").read().split("\n")
    start = lines.index(f"  {job}:")
    steps, cur, in_run = [], None, False
    for line in lines[start + 1:]:
        if line.startswith("  ") and not line.startswith("    ") and line.strip():
            break  # the next job
        if line.startswith("      - "):
            if cur:
                steps.append(cur)
            cur, in_run = {"name": "", "if": "", "run": "", "uses": "", "with": ""}, False
            body = line[8:]
            if body.startswith("name: "):
                cur["name"] = body[6:].strip()
            elif body.startswith("uses: "):
                cur["uses"] = body[6:].strip()
            continue
        if cur is None:
            continue
        if line.startswith("        name: "):
            cur["name"] = line[14:].strip()
        elif line.startswith("        if: "):
            cur["if"] = line[12:].strip()
        elif line.startswith("        uses: "):
            cur["uses"] = line[14:].strip()
        elif line.startswith("          ") and not in_run and cur["uses"]:
            cur["with"] += line.strip() + "\n"
        elif line.startswith("        run: "):
            cur["run"], in_run = line[13:], True
        elif in_run and line.startswith("          "):
            cur["run"] += "\n" + line.strip()
        elif line.startswith("        ") and not line.startswith("          "):
            in_run = False
    if cur:
        steps.append(cur)
    if not steps:
        raise AssertionError(f"no steps parsed for job {job}")
    return steps


class WorkflowLeaseTest(unittest.TestCase):
    """WS1: in ui-qa-agent.yml, the lease spans the deploy through rotate-after, and both closing steps always run."""
    WF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".github", "workflows", "ui-qa-agent.yml")

    def steps(self):
        st = workflow_steps(self.WF, "qa")
        return st, [s["name"] for s in st]

    def test_the_lease_is_taken_before_the_deploy(self):
        st, names = self.steps()
        self.assertIn("Take the UI harness lease", names)
        self.assertLess(names.index("Take the UI harness lease"), names.index("Deploy frontend for this branch"))
        take = st[names.index("Take the UI harness lease")]
        self.assertIn("harness_lock_cli.py acquire", take["run"])

    def test_the_qa_step_adopts_the_lease(self):
        st, names = self.steps()
        qa = st[names.index("Run UI QA Agent")]
        self.assertIn("--lease-held", qa["run"])
        self.assertIn("--session-id", qa["run"])

    def test_rotate_and_release_always_run_after_qa_and_bug_fix(self):
        st, names = self.steps()
        for n in ("Rotate QA passwords", "Release the UI harness lease"):
            self.assertIn(n, names)
            self.assertIn("always()", st[names.index(n)]["if"], n)
            self.assertGreater(names.index(n), names.index("Run Bug-Fix Agent and push fix"), n)
        self.assertLess(names.index("Rotate QA passwords"), names.index("Release the UI harness lease"))
        self.assertIn("harness_lock_cli.py rotate", st[names.index("Rotate QA passwords")]["run"])
        self.assertIn("harness_lock_cli.py release", st[names.index("Release the UI harness lease")]["run"])

    def test_no_step_between_take_and_release_runs_unless_the_lease_was_taken(self):
        # The deploy must not run when taking the lease failed: no `always()` / `continue-on-error` on the take step,
        # and the deploy keeps the default (success) condition.
        st, names = self.steps()
        take, deploy = names.index("Take the UI harness lease"), names.index("Deploy frontend for this branch")
        self.assertNotIn("always()", st[take]["if"])
        self.assertNotIn("always()", st[deploy]["if"])
        text = open(self.WF, encoding="utf-8").read()
        block = text[text.index("name: Take the UI harness lease"):text.index("name: Deploy frontend for this branch")]
        self.assertNotIn("continue-on-error", block)

    def test_the_leak_probe_is_a_dispatch_input_off_by_default(self):
        # B4 v3 live check: one deliberate read of the sign-in page, only when asked for.
        text = open(self.WF, encoding="utf-8").read()
        block = text[text.index("  workflow_dispatch:"):text.index("\n\n", text.index("  workflow_dispatch:"))]
        self.assertRegex(block, r"leak_probe:\n\s+description: .+\n\s+required: false\n\s+type: boolean\n\s+default: false")
        st = workflow_steps(self.WF, "qa")
        qa = [x for x in st if x["name"] == "Run UI QA Agent"][0]
        self.assertIn("QA_LEAK_PROBE", text[text.index("name: Run UI QA Agent"):text.index("name: Run UI QA Agent") + 900])
        self.assertIn("github.event.inputs.leak_probe == 'true' && '1' || ''", text)

    def test_a_new_push_never_cancels_a_running_qa_job(self):
        # feature-53 hold: a cancelled job can't run its release step's checks in time, and a harness invocation
        # outlives the runner. A queued run waits for the lease instead (harness_lock_cli.py acquire --wait).
        text = open(self.WF, encoding="utf-8").read()
        conc = text[text.index("\nconcurrency:"):text.index("\n\n", text.index("\nconcurrency:") + 1)]
        self.assertRegex(conc, r"\n  cancel-in-progress: false\b")
        self.assertNotIn("cancel-in-progress: true", text)

    def test_the_qa_step_and_the_release_step_share_the_end_marker(self):
        st, names = self.steps()
        self.assertEqual(self.job_env("QA_ENDED_MARKER"), "harness-ended.json")
        self.assertIn('--ended-marker "$QA_ENDED_MARKER"', st[names.index("Run UI QA Agent")]["run"])
        self.assertIn('--ended-marker "$QA_ENDED_MARKER"', st[names.index("Release the UI harness lease")]["run"])

    def test_ci_runs_the_broker_tests(self):
        ci = open(os.path.join(os.path.dirname(self.WF), "ci.yml"), encoding="utf-8").read()
        self.assertIn("test_broker", ci)
        self.assertIn("test_harness_lock", ci)
        self.assertIn("test_invoke_hold", ci)

    def job_env(self, name):
        text = open(self.WF, encoding="utf-8").read()
        job = text[text.index("\n  qa:\n"):]
        m = re.search(rf"^      {name}: (.+)$", job[:job.index("\n    steps:")], re.M)
        return m.group(1).strip() if m else None

    def test_fresh_credentials_come_right_before_rotate_and_release(self):
        # Review must-fix 1: the job's first credentials last one hour and the job may run 150 minutes.
        st, names = self.steps()
        rot = names.index("Rotate QA passwords")
        refresh = st[rot - 1]
        self.assertTrue(refresh["uses"].startswith("aws-actions/configure-aws-credentials@"), refresh)
        self.assertIn("always()", refresh["if"])
        self.assertEqual(refresh["uses"], st[0]["uses"] if st[0]["uses"].startswith("aws-actions/configure") else
                         next(s["uses"] for s in st if s["uses"].startswith("aws-actions/configure")))  # same pinned SHA
        role = re.search(r"role-to-assume: (.+)$", refresh["with"], re.M).group(1).strip()
        self.assertEqual(role, self.job_env("QA_RENEWER_ROLE_ARN"))
        self.assertEqual(names.index("Release the UI harness lease"), rot + 1)  # nothing slow between them

    def test_the_renewer_gets_its_own_credentials_from_the_jobs_role(self):
        text = open(self.WF, encoding="utf-8").read()
        job = text[text.index("\n  qa:\n"):text.index("\n    steps:", text.index("\n  qa:\n"))]
        self.assertRegex(job, r"\n      id-token: write")
        role = self.job_env("QA_RENEWER_ROLE_ARN")
        self.assertIsNotNone(role)
        roles = {r.strip() for r in re.findall(r"role-to-assume: (.+)$", text, re.M)}
        self.assertEqual(roles, {role})  # the renewer assumes the same role as every other step

    def test_the_broker_name_and_logins_agree_with_the_cdk_stack(self):
        import harness_lock_cli as cli
        import qa_agent
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
        stack = open(os.path.join(root, "infra", "lib", "stacks", "qa-broker-stack.ts"), encoding="utf-8").read()
        in_stack = re.search(r"export const QA_BROKER_FUNCTION = '([^']+)'", stack).group(1)
        in_wf = re.search(r"QA_BROKER_FUNCTION \|\| '([^']+)'", self.job_env("QA_BROKER_FUNCTION")).group(1)
        self.assertEqual({in_stack, in_wf, qa_agent.DEFAULT_BROKER_FUNCTION}, {"qa-login-reset"})
        self.assertIn(f'"{in_stack}"', open(cli.__file__, encoding="utf-8").read())
        for cfg in ("ci.json", "example.env.json"):
            logins = json.load(open(os.path.join(root, "infra", "lib", "config", cfg), encoding="utf-8"))["qaBroker"]["logins"]
            self.assertEqual(set(logins), {"viewer", "admin"}, cfg)  # what the workflow and qa_agent.py ask to rotate


DIFF_ONE = "--- a/frontend/src/pages/X.tsx\n+++ b/frontend/src/pages/X.tsx\n@@ -1 +1 @@\n-a\n+b\n"
DIFF_TWO = DIFF_ONE + "--- a/.github/scripts/redact.js\n+++ b/.github/scripts/redact.js\n@@ -1 +1 @@\n-x\n+y\n"


class DiffConfinementTest(unittest.TestCase):
    def test_paths_from_both_headers(self):
        self.assertEqual(diff_paths(DIFF_TWO), {"frontend/src/pages/X.tsx", ".github/scripts/redact.js"})
        self.assertEqual(diff_paths("--- /dev/null\n+++ b/new.ts\n"), {"new.ts"})

    def test_single_file_diff_for_the_asked_file_is_confined(self):
        self.assertEqual(diff_is_confined(DIFF_ONE, "frontend/src/pages/X.tsx"), (True, ""))

    def test_multi_file_diff_is_refused(self):
        ok, why = diff_is_confined(DIFF_TWO, "frontend/src/pages/X.tsx")
        self.assertFalse(ok)
        self.assertIn("redact.js", why)

    def test_diff_for_a_different_file_is_refused(self):
        ok, _ = diff_is_confined(DIFF_ONE, "frontend/src/pages/Y.tsx")
        self.assertFalse(ok)

    def test_protected_paths_are_refused_even_when_asked(self):
        for rel in (".github/workflows/ci.yml", "infra/lib/stacks/api-stack.ts", ".sdlc/active",
                    "ci-agent/qa_agent.py", "intent/x/plan.md", "frontend/../infra/x.ts"):
            self.assertFalse(diff_is_confined(f"--- a/{rel}\n+++ b/{rel}\n", rel)[0], rel)

    def test_non_content_edits_are_refused(self):
        rel = "frontend/src/pages/X.tsx"
        for bad in ("deleted file mode 100644", "new file mode 120000", "old mode 100644", "GIT binary patch", "+++ /dev/null"):
            d = f"--- a/{rel}\n+++ b/{rel}\n{bad}\n@@ -1 +1 @@\n-a\n+b\n"
            self.assertFalse(diff_is_confined(d, rel)[0], bad)

    def test_extract_diff_then_confine(self):
        text = "```diff\n" + DIFF_TWO + "```\nanalysis"
        self.assertFalse(diff_is_confined(extract_diff(text), "frontend/src/pages/X.tsx")[0])


if __name__ == "__main__":
    unittest.main()
