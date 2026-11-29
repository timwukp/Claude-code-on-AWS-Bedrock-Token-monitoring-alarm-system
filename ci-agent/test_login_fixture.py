"""Stdlib-only tests for qa_login_fixture (run: python3 -m unittest test_login_fixture). B4: eval_runner's sign-in
objects, served through the same handoff shape as the broker's, from NAMED fixtures in the deploy config only."""
import json
import logging
import os
import sys
import types
import unittest

for name in ("boto3", "botocore", "botocore.config"):
    sys.modules.setdefault(name, types.ModuleType(name))

import qa_login_fixture as fx  # noqa: E402
from test_broker import AwsError, FakeS3  # noqa: E402

FIXTURES = {"demo-public": {"email": "demo", "password": "demo-public-pw"},
            "wrong-password": {"email": "demo", "password": "not-the-password"}}


def call(event, s3=None, fixtures=FIXTURES):
    s3 = s3 or FakeS3()
    return fx.handle(event, s3=s3, config=fx.Config(bucket="handoff-bucket", fixtures=fixtures)), s3


class FixtureTest(unittest.TestCase):
    def test_a_named_fixture_is_served_through_a_presigned_handoff(self):
        out, s3 = call({"action": "fixture", "name": "wrong-password", "runId": "eval-1"})
        self.assertEqual(set(out), {"ok", "url", "key"})
        self.assertTrue(out["ok"])
        self.assertRegex(out["key"], r"^handoff/[0-9a-f]{32}\.json$")
        self.assertEqual(json.loads(s3.objects[("handoff-bucket", out["key"])]), FIXTURES["wrong-password"])
        self.assertEqual(s3.tags[("handoff-bucket", out["key"])], {"runId": "eval-1"})
        self.assertEqual(s3.presigns, [("get_object", {"Bucket": "handoff-bucket", "Key": out["key"]}, 300)])
        self.assertNotIn("not-the-password", json.dumps(out))

    def test_callers_cannot_supply_content_or_an_unknown_name(self):
        for ev, err in (({"action": "fixture", "name": "nope", "runId": "r"}, "unknown-fixture"),
                        ({"action": "fixture", "name": "demo-public", "runId": "r", "password": "mine"}, "bad-request"),
                        ({"action": "fixture", "name": "demo-public", "runId": "r", "credential": {"email": "x"}}, "bad-request"),
                        ({"action": "fixture", "runId": "r"}, "bad-request"),
                        ({"action": "rotate", "secret": "viewer", "runId": "r"}, "bad-request"),
                        ({"action": "handoff", "secret": "viewer", "runId": "r"}, "bad-request"),
                        ({"action": "fixture", "name": "demo-public", "runId": "a&b=c"}, "bad-request")):
            out, s3 = call(ev)
            self.assertEqual(out, {"ok": False, "error": err}, ev)
            self.assertEqual(getattr(s3, "puts", []), [], ev)

    def test_release_is_by_tag(self):
        out, s3 = call({"action": "fixture", "name": "demo-public", "runId": "eval-1"})
        cfg = fx.Config(bucket="handoff-bucket", fixtures=FIXTURES)
        self.assertEqual(fx.handle({"action": "release-handoff", "key": out["key"], "runId": "other"}, s3=s3, config=cfg),
                         {"ok": False, "error": "handoff-not-yours"})
        self.assertEqual(fx.handle({"action": "release-handoff", "key": out["key"], "runId": "eval-1"}, s3=s3, config=cfg),
                         {"ok": True})
        self.assertEqual(s3.deletes, [("handoff-bucket", out["key"])])

    def test_release_refuses_a_key_that_is_not_a_handoff_key(self):
        # handoff_store's key check is this function's only guard (the broker has its own in _bad).
        s3 = FakeS3()
        cfg = fx.Config(bucket="handoff-bucket", fixtures=FIXTURES)
        for bad in ("locks/ui-harness.json", "handoff/../x.json", "handoff/abc.json", "other/" + "a" * 32 + ".json"):
            self.assertEqual(fx.handle({"action": "release-handoff", "key": bad, "runId": "r"}, s3=s3, config=cfg),
                             {"ok": False, "error": "bad-request"}, bad)
        self.assertEqual(getattr(s3, "deletes", []), [])

    def test_no_fixture_value_reaches_a_log_or_a_failure(self):
        s3 = FakeS3()
        s3.fail_put = AwsError("InternalError", "could not store demo-public-pw")
        with self.assertLogs(fx.LOG, level="DEBUG") as logs:
            fx.LOG.debug("start")
            out, _ = call({"action": "fixture", "name": "demo-public", "runId": "r"}, s3=s3)
        self.assertEqual(out, {"ok": False, "error": "write-failed"})
        self.assertFalse(any("demo-public-pw" in r for r in logs.output), logs.output)

    def test_the_config_refuses_a_fixture_that_is_not_an_email_and_password(self):
        for bad in ({"x": {"email": "a"}}, {"x": {"email": "a", "password": "b", "extra": 1}}, {"": {"email": "a", "password": "b"}}, []):
            with self.assertRaises(ValueError, msg=bad):
                fx.Config(bucket="b", fixtures=bad)

    def test_lambda_handler_builds_only_a_sigv4_s3_client(self):
        made = {}
        class Cfg:
            def __init__(self, **k):
                self.kw = k
        real_client = getattr(sys.modules["boto3"], "client", None)
        real_cfg = getattr(sys.modules["botocore.config"], "Config", None)
        s3 = FakeS3()
        sys.modules["boto3"].client = lambda name, **k: (made.__setitem__(name, k), s3)[1]
        sys.modules["botocore.config"].Config = Cfg
        env = {"QA_FIXTURE_BUCKET": "handoff-bucket", "QA_FIXTURES": json.dumps(FIXTURES)}
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            out = fx.lambda_handler({"action": "fixture", "name": "demo-public", "runId": "r"}, None)
        finally:
            sys.modules["boto3"].client, sys.modules["botocore.config"].Config = real_client, real_cfg
            for k, v in saved.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertTrue(out["ok"])
        self.assertEqual(list(made), ["s3"])  # no secretsmanager, no cognito-idp: it serves no secret
        self.assertEqual(made["s3"]["config"].kw.get("signature_version"), "s3v4")


if __name__ == "__main__":
    unittest.main()
