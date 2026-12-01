"""Stdlib-only tests for the QA reset broker (run: python3 -m unittest test_broker).
Every constant comes from qa_reset_broker_spec.json / harness_lock_spec.json; fakes stand in for S3, Secrets Manager,
Cognito and Lambda."""
import io
import json
import logging
import os
import random
import sys
import types
import unittest

os.environ.setdefault("AWS_ACCOUNT_ID", "111122223333")
for name in ("boto3", "botocore", "botocore.config"):
    sys.modules.setdefault(name, types.ModuleType(name))

import qa_reset_broker as broker  # noqa: E402
from harness_lock import SPEC as LOCK_SPEC, fmt  # noqa: E402
from qa_reset_broker import SPEC  # noqa: E402

POOL = "us-east-1_TESTPOOL"
MAP = {"viewer": {"secretId": "token-monitor-demo/login-creds-viewer", "username": "qa-viewer@example.test"},
       "admin": {"secretId": "token-monitor-demo/login-creds-qa-admin", "username": "qa-admin@example.test"}}
DEMO_SECRET = "token-monitor-demo/login-creds"  # the shared demo admin people sign in with: never rotated, never served
NOW = 1_800_000_000.0


class AwsError(Exception):
    """Shaped like botocore's ClientError."""
    def __init__(self, code, message="", status=400):
        super().__init__(message or code)
        self.response = {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": status}}


class FakeS3:
    def __init__(self, lease=None):
        self.objects = {}
        if lease is not None:
            self.objects[LOCK_SPEC["key"]] = json.dumps(lease).encode() if isinstance(lease, dict) else lease

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise AwsError("NoSuchKey", status=404)
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": '"e1"'}

    # B4: the handoff bucket's calls, recorded (bucket, key) so a test can tell it from the lease bucket.
    def put_object(self, Bucket, Key, Body, ContentType=None, Tagging=None, **kw):
        self.puts = getattr(self, "puts", []) + [(Bucket, Key)]
        if getattr(self, "fail_put", None):
            raise self.fail_put
        self.objects[(Bucket, Key)] = Body if isinstance(Body, bytes) else Body.encode()
        self.tags = getattr(self, "tags", {})
        self.tags[(Bucket, Key)] = dict(kv.split("=", 1) for kv in (Tagging or "").split("&") if kv)
        return {}

    def get_object_tagging(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise AwsError("NoSuchKey", status=404)
        return {"TagSet": [{"Key": k, "Value": v} for k, v in getattr(self, "tags", {}).get((Bucket, Key), {}).items()]}

    def delete_object(self, Bucket, Key):
        self.deletes = getattr(self, "deletes", []) + [(Bucket, Key)]
        self.objects.pop((Bucket, Key), None)
        return {}

    def generate_presigned_url(self, ClientMethod, Params, ExpiresIn):
        self.presigns = getattr(self, "presigns", []) + [(ClientMethod, dict(Params), ExpiresIn)]
        return (f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}?X-Amz-Algorithm=AWS4-HMAC-SHA256"
                f"&X-Amz-Date=20261129T131357Z&X-Amz-Expires={ExpiresIn}&X-Amz-SignedHeaders=host&X-Amz-Signature=abc")


class FakeSecrets:
    """Secrets Manager with staging labels: AWSCURRENT / AWSPENDING move between versions."""
    def __init__(self, calls):
        self.calls, self.versions, self.n = calls, {}, 0
        for name, m in MAP.items():
            self._add(m["secretId"], json.dumps({"url": "https://app.example/", "email": m["username"],
                                                 "password": f"old-{name}-Aa1!", "note": "keep me"}), {"AWSCURRENT"})
        self.fail_on = None

    def _add(self, sid, s, stages):
        self.n += 1
        vid = f"v{self.n}"
        self.versions.setdefault(sid, {})[vid] = {"string": s, "stages": set(stages)}
        return vid

    def _staged(self, sid, stage):
        return next((v for v, d in self.versions[sid].items() if stage in d["stages"]), None)

    def current(self, sid):
        return json.loads(self.versions[sid][self._staged(sid, "AWSCURRENT")]["string"])

    def get_secret_value(self, SecretId, VersionStage="AWSCURRENT"):
        vid = self._staged(SecretId, VersionStage)
        return {"SecretString": self.versions[SecretId][vid]["string"], "VersionId": vid}

    def put_secret_value(self, SecretId, SecretString, VersionStages):
        self.calls.append(("put_secret_value", SecretId, tuple(VersionStages)))
        if self.fail_on == "put":
            raise AwsError("InternalServiceError")
        for d in self.versions[SecretId].values():
            d["stages"] -= set(VersionStages)
        return {"VersionId": self._add(SecretId, SecretString, VersionStages)}

    def update_secret_version_stage(self, SecretId, VersionStage, MoveToVersionId=None, RemoveFromVersionId=None):
        self.calls.append(("update_secret_version_stage", SecretId, VersionStage, MoveToVersionId, RemoveFromVersionId))
        if self.fail_on == "stage":
            raise AwsError("InternalServiceError")
        holder = self._staged(SecretId, VersionStage)
        if holder is not None and holder != RemoveFromVersionId:
            raise AwsError("InvalidParameterException", "label is attached to another version")
        if RemoveFromVersionId:
            self.versions[SecretId][RemoveFromVersionId]["stages"].discard(VersionStage)
        if MoveToVersionId:
            self.versions[SecretId][MoveToVersionId]["stages"].add(VersionStage)
            self.versions[SecretId][MoveToVersionId]["stages"].discard("AWSPENDING")
        return {}


class FakeCognito:
    def __init__(self, calls):
        self.calls, self.fail_with = calls, None

    def admin_set_user_password(self, UserPoolId, Username, Password, Permanent):
        self.calls.append(("admin_set_user_password", UserPoolId, Username, Permanent))
        self.last_password = Password
        if self.fail_with:
            raise self.fail_with

    def admin_user_global_sign_out(self, UserPoolId, Username):
        self.calls.append(("admin_user_global_sign_out", UserPoolId, Username))
        return {}


def lease(run_id="run-1", expires=NOW + 600):
    return {"owner": "ci:1", "runId": run_id, "acquiredAt": fmt(NOW - 60), "expiresAt": fmt(expires)}


class World:
    def __init__(self, lease_obj=lease()):
        self.calls = []
        self.s3, self.secrets, self.cognito = FakeS3(lease_obj), FakeSecrets(self.calls), FakeCognito(self.calls)
        self.config = broker.Config(user_pool_id=POOL, bucket="qa-bucket", secret_map=MAP, handoff_bucket="handoff-bucket")

    def rotate(self, secret="viewer", run_id="run-1", sign_out=False, **kw):
        event = {"action": "rotate", "secret": secret, "runId": run_id, "signOut": sign_out, **kw}
        return broker.handle(event, s3=self.s3, secrets=self.secrets, cognito=self.cognito, config=self.config,
                             clock=lambda: NOW, rng=random.Random(7))


    def handoff(self, secret="viewer", run_id="run-1", **kw):
        event = {"action": "handoff", "secret": secret, "runId": run_id, **kw}
        return broker.handle(event, s3=self.s3, secrets=self.secrets, cognito=self.cognito, config=self.config,
                             clock=lambda: NOW)

    def release(self, key, run_id="run-1"):
        return broker.handle({"action": "release-handoff", "key": key, "runId": run_id}, s3=self.s3,
                             secrets=self.secrets, cognito=self.cognito, config=self.config, clock=lambda: NOW)


class BrokerSpecTest(unittest.TestCase):
    def test_the_spec_is_the_single_source(self):
        self.assertEqual((SPEC["spec"], SPEC["version"]), ("qa-reset-broker", 3))  # v3: item 8's protected ids, backstop
        self.assertEqual(len(SPEC["checkOrder"]), 4)
        self.assertEqual([w.split("(")[0] for w in SPEC["writeOrder"]],
                         ["PutSecretValue", "AdminSetUserPassword", "AdminUserGlobalSignOut", "UpdateSecretVersionStage"])
        self.assertTrue(set(broker.ERRORS) == set(SPEC["errors"]))
        self.assertGreaterEqual(SPEC["passwordPolicy"]["length"], SPEC["passwordPolicy"]["poolMinimum"])


class BrokerRefusalTest(unittest.TestCase):
    def assert_refused(self, world, out, error):
        self.assertEqual(out, {"ok": False, "error": error})
        self.assertEqual(world.calls, [])  # nothing written anywhere

    def test_no_lease(self):
        w = World(lease_obj=None)
        self.assert_refused(w, w.rotate(), "no-lease")

    def test_an_unreadable_lease_counts_as_none(self):
        w = World(lease_obj=b"not json")
        self.assert_refused(w, w.rotate(), "no-lease")

    def test_a_lease_held_by_another_run(self):
        w = World()
        self.assert_refused(w, w.rotate(run_id="run-2"), "lease-not-yours")

    def test_an_expired_lease(self):
        w = World(lease_obj=lease(expires=NOW))
        self.assert_refused(w, w.rotate(), "lease-expired")

    def test_an_unknown_secret(self):
        w = World()
        self.assert_refused(w, w.rotate(secret="root"), "unknown-secret")

    def test_the_lease_is_checked_before_the_secret(self):
        w = World(lease_obj=None)
        self.assert_refused(w, w.rotate(secret="root"), "no-lease")

    def test_bad_requests(self):
        for bad in ({"action": "delete"}, {"runId": ""}, {"secret": ""}, {"signOut": "yes"}):
            w = World()
            event = {"action": "rotate", "secret": "viewer", "runId": "run-1", "signOut": False, **bad}
            out = broker.handle(event, s3=w.s3, secrets=w.secrets, cognito=w.cognito, config=w.config,
                                clock=lambda: NOW, rng=random.Random(1))
            self.assert_refused(w, out, "bad-request")

    def test_a_weak_password_is_refused_before_any_write(self):
        w = World()
        real = broker.generate_password
        broker.generate_password = lambda rng=None: "short"
        try:
            self.assert_refused(w, w.rotate(), "policy")
        finally:
            broker.generate_password = real


class BrokerPolicyTest(unittest.TestCase):
    def test_a_thousand_seeded_passwords_meet_the_policy(self):
        rng = random.Random(20261128)
        pol = SPEC["passwordPolicy"]
        for _ in range(1000):
            pw = broker.generate_password(rng)
            self.assertTrue(broker.policy_ok(pw), pw)
            self.assertEqual(len(pw), pol["length"])
            self.assertTrue(set(pw) <= set(pol["alphabet"]))

    def test_policy_ok_rejects_each_missing_class(self):
        good = broker.generate_password(random.Random(3))
        self.assertTrue(broker.policy_ok(good))
        sym = SPEC["passwordPolicy"]["symbols"]
        for bad in (good[:11], good.lower(), good.upper(), "".join(c for c in good if not c.isdigit()).ljust(32, "a"),
                    "".join("a" if c in sym else c for c in good), good[:-1] + " "):
            self.assertFalse(broker.policy_ok(bad), bad)


class BrokerWriteTest(unittest.TestCase):
    def test_a_rotation_writes_in_the_spec_order_and_returns_the_new_version(self):
        w = World()
        out = w.rotate(sign_out=True)
        sid, user = MAP["viewer"]["secretId"], MAP["viewer"]["username"]
        self.assertEqual([c[0] for c in w.calls],
                         ["put_secret_value", "admin_set_user_password", "admin_user_global_sign_out",
                          "update_secret_version_stage"])
        self.assertEqual(w.calls[0][2], ("AWSPENDING",))
        self.assertEqual(w.calls[1][1:], (POOL, user, True))
        new_vid = w.calls[3][3]
        self.assertEqual(out, {"ok": True, "versionId": new_vid})
        cur = w.secrets.current(sid)
        self.assertEqual((cur["url"], cur["email"], cur["note"]), ("https://app.example/", user, "keep me"))
        self.assertEqual(cur["password"], w.cognito.last_password)
        self.assertNotEqual(cur["password"], "old-viewer-Aa1!")
        self.assertIsNone(w.secrets._staged(sid, "AWSPENDING"))

    def test_no_sign_out_unless_asked(self):
        w = World()
        w.rotate(sign_out=False)
        self.assertNotIn("admin_user_global_sign_out", [c[0] for c in w.calls])

    def test_cognito_gets_only_the_mapped_username(self):
        w = World()
        w.rotate(secret="admin", username="someone-else@example.test", secretId="other/secret")
        users = {c[2] for c in w.calls if c[0].startswith("admin_")}
        self.assertEqual(users, {MAP["admin"]["username"]})
        self.assertEqual({c[1] for c in w.calls if "secret" in c[0]}, {MAP["admin"]["secretId"]})

    def test_a_cognito_failure_leaves_awscurrent_on_the_old_pair(self):
        w = World()
        w.cognito.fail_with = AwsError("InvalidPasswordException")
        out = w.rotate()
        self.assertEqual(out, {"ok": False, "error": "write-failed"})
        self.assertEqual(w.secrets.current(MAP["viewer"]["secretId"])["password"], "old-viewer-Aa1!")
        self.assertNotIn("update_secret_version_stage", [c[0] for c in w.calls])

    def test_a_failed_stage_move_leaves_awscurrent_on_the_old_pair(self):
        w = World()
        w.secrets.fail_on = "stage"
        self.assertEqual(w.rotate(), {"ok": False, "error": "write-failed"})
        self.assertEqual(w.secrets.current(MAP["viewer"]["secretId"])["password"], "old-viewer-Aa1!")

    def test_a_second_rotation_after_a_failed_one_repairs(self):
        w = World()
        w.secrets.fail_on = "stage"
        w.rotate()
        w.secrets.fail_on = None
        self.assertTrue(w.rotate()["ok"])
        self.assertEqual(w.secrets.current(MAP["viewer"]["secretId"])["password"], w.cognito.last_password)


class BrokerLeakTest(unittest.TestCase):
    def test_the_password_is_in_no_response_log_or_exception(self):
        w = World()
        # An AWS error whose message echoes its input (a worst case) must not carry the password out.
        class Echo(FakeCognito):
            def admin_set_user_password(self, UserPoolId, Username, Password, Permanent):
                self.last_password = Password
                raise AwsError("InvalidPasswordException", f"password {Password} rejected")
        w.cognito = Echo(w.calls)
        with self.assertLogs(broker.LOG, level="DEBUG") as logs:
            broker.LOG.debug("start")
            out = w.rotate()
        pw = w.cognito.last_password
        self.assertNotIn(pw, json.dumps(out))
        self.assertFalse(any(pw in r for r in logs.output), logs.output)

    def test_an_unexpected_exception_does_not_carry_the_password(self):
        w = World()
        class Boom(FakeCognito):
            def admin_set_user_password(self, UserPoolId, Username, Password, Permanent):
                self.last_password = Password
                raise RuntimeError(f"boom {Password}")
        w.cognito = Boom(w.calls)
        try:
            out = w.rotate()
            text = json.dumps(out)
        except Exception as e:  # noqa: BLE001
            text = f"{e} {e!r}"
        self.assertNotIn(w.cognito.last_password, text)

    def test_a_successful_rotation_logs_no_password(self):
        w = World()
        with self.assertLogs(broker.LOG, level="DEBUG") as logs:
            broker.LOG.debug("start")
            w.rotate(sign_out=True)
        self.assertFalse(any(w.cognito.last_password in r for r in logs.output))


class BrokerHandoffTest(unittest.TestCase):
    """B4 option B: the broker hands the current login to the browser through a 300 s presigned GET."""
    KEY = r"handoff/[0-9a-f]{32}\.json"

    def test_the_spec_names_the_actions_and_limits(self):
        self.assertEqual(SPEC["actions"], ["rotate", "handoff", "release-handoff"])
        self.assertIn("handoff-not-yours", SPEC["errors"])
        self.assertFalse(SPEC["handoff"]["release"]["leaseChecked"])
        self.assertEqual((SPEC["handoff"]["prefix"], SPEC["handoff"]["expiresSeconds"]), ("handoff/", 300))
        self.assertIn(DEMO_SECRET, SPEC["handoff"]["neverServe"])

    def test_a_handoff_writes_the_current_login_and_returns_only_a_presigned_url(self):
        import re
        w = World()
        cur = w.secrets.current(MAP["viewer"]["secretId"])
        out = w.handoff()
        self.assertEqual(set(out), {"ok", "url", "key", "versionId"})
        self.assertTrue(out["ok"])
        self.assertRegex(out["key"], "^" + self.KEY + "$")
        self.assertEqual(out["versionId"], w.secrets._staged(MAP["viewer"]["secretId"], "AWSCURRENT"))
        self.assertEqual(w.s3.puts, [("handoff-bucket", out["key"])])  # the handoff bucket, never the lease bucket
        self.assertEqual(json.loads(w.s3.objects[("handoff-bucket", out["key"])]),
                         {"email": cur["email"], "password": cur["password"]})  # only these two fields
        self.assertEqual(w.s3.presigns, [("get_object", {"Bucket": "handoff-bucket", "Key": out["key"]}, 300)])
        self.assertIn(f"/{out['key']}?", out["url"])
        self.assertNotIn(cur["password"], json.dumps(out))
        self.assertNotEqual(w.handoff()["key"], out["key"])  # a random key every time

    def test_a_handoff_is_refused_without_the_lease_or_a_known_secret_and_writes_nothing(self):
        for w, call, err in ((World(lease_obj=None), lambda w: w.handoff(), "no-lease"),
                             (World(lease_obj=lease("other")), lambda w: w.handoff(), "lease-not-yours"),
                             (World(lease_obj=lease(expires=NOW - 1)), lambda w: w.handoff(), "lease-expired"),
                             (World(), lambda w: w.handoff(secret="nobody"), "unknown-secret"),
                             (World(), lambda w: w.handoff(run_id=""), "bad-request")):
            self.assertEqual(call(w), {"ok": False, "error": err}, err)
            self.assertEqual(getattr(w.s3, "puts", []), [], err)
            self.assertEqual(getattr(w.s3, "presigns", []), [], err)

    def test_the_shared_demo_admin_is_never_read_or_served(self):
        w = World()
        w.secrets._add(DEMO_SECRET, json.dumps({"email": "demo@x", "password": "demo-Aa1!"}), {"AWSCURRENT"})
        w.config.secret_map = {**MAP, "demo": {"secretId": DEMO_SECRET, "username": "demo@x"}}
        reads = []
        real = w.secrets.get_secret_value
        w.secrets.get_secret_value = lambda **kw: (reads.append(kw["SecretId"]), real(**kw))[1]
        self.assertEqual(w.handoff(secret="demo"), {"ok": False, "error": "forbidden-secret"})
        self.assertEqual((reads, getattr(w.s3, "puts", [])), ([], []))

    def test_a_run_id_that_could_forge_the_tag_is_refused(self):
        # handoff_store writes Tagging=runId=<runId>; "x&runId=other" would add a second, forged tag.
        w = World(lease_obj=lease("x&runId=other"))
        self.assertEqual(w.handoff(run_id="x&runId=other"), {"ok": False, "error": "write-failed"})
        self.assertEqual(getattr(w.s3, "puts", []), [])

    def test_the_password_is_in_no_reply_log_or_failure(self):
        w = World()
        pw = w.secrets.current(MAP["viewer"]["secretId"])["password"]
        with self.assertLogs(broker.LOG, level="DEBUG") as logs:
            broker.LOG.debug("start")
            out = w.handoff()
            w.s3.fail_put = AwsError("InternalError", f"could not store {pw}")
            bad = w.handoff()
        self.assertEqual(bad, {"ok": False, "error": "write-failed"})
        self.assertFalse(any(pw in r for r in logs.output), logs.output)
        self.assertNotIn(pw, json.dumps(out) + json.dumps(bad))

    def test_each_handoff_object_is_tagged_with_its_run(self):
        w = World()
        key = w.handoff()["key"]
        self.assertEqual(w.s3.tags[("handoff-bucket", key)], {"runId": "run-1"})

    def test_release_deletes_only_its_own_runs_handoff_and_needs_no_lease(self):
        # The commander: a lease can lapse before release, so release is checked by the object's runId tag.
        w = World()
        key = w.handoff()["key"]
        self.assertEqual(w.release(key, run_id="other"), {"ok": False, "error": "handoff-not-yours"})
        for bad in (LOCK_SPEC["key"], "handoff/../locks/ui-harness.json", "handoff/abc.json", "reports/x.json", ""):
            self.assertEqual(w.release(bad), {"ok": False, "error": "bad-request"}, bad)
        self.assertEqual(getattr(w.s3, "deletes", []), [])
        del w.s3.objects[LOCK_SPEC["key"]]  # the lease has lapsed and gone
        self.assertEqual(w.release(key), {"ok": True})
        self.assertEqual(w.s3.deletes, [("handoff-bucket", key)])
        self.assertEqual(w.release(key), {"ok": True})  # already gone: still ok, and nothing more deleted
        self.assertEqual(w.s3.deletes, [("handoff-bucket", key)])

    def test_the_client_calls(self):
        lam = BrokerClientTest.FakeLambda(reply={"ok": True, "url": "https://u", "key": "handoff/k.json", "versionId": "v3"})
        self.assertEqual(broker.call_handoff(lam, "qa-login-reset", "viewer", "run-1"),
                         {"ok": True, "url": "https://u", "key": "handoff/k.json", "versionId": "v3"})
        self.assertEqual(lam.calls[-1][2], {"action": "handoff", "secret": "viewer", "runId": "run-1"})
        lam = BrokerClientTest.FakeLambda(reply={"ok": True})
        self.assertEqual(broker.call_release_handoff(lam, "qa-login-reset", "handoff/k.json", "run-1"), {"ok": True})
        self.assertEqual(lam.calls[-1][2], {"action": "release-handoff", "key": "handoff/k.json", "runId": "run-1"})
        with self.assertRaises(broker.BrokerUnavailable):
            broker.call_handoff(BrokerClientTest.FakeLambda(error=AwsError("ResourceNotFoundException")), "f", "viewer", "r")


class BrokerClientTest(unittest.TestCase):
    class FakeLambda:
        def __init__(self, reply=None, error=None, function_error=None):
            self.reply, self.error, self.function_error, self.calls = reply, error, function_error, []

        def invoke(self, FunctionName, InvocationType, Payload):
            self.calls.append((FunctionName, InvocationType, json.loads(Payload)))
            if self.error:
                raise self.error
            out = {"Payload": io.BytesIO(json.dumps(self.reply).encode()), "StatusCode": 200}
            if self.function_error:
                out["FunctionError"] = self.function_error
            return out

    def test_call_rotate_sends_the_request_and_returns_the_reply(self):
        lam = self.FakeLambda(reply={"ok": True, "versionId": "v9"})
        self.assertEqual(broker.call_rotate(lam, "qa-login-reset", "viewer", "run-1", sign_out=True),
                         {"ok": True, "versionId": "v9"})
        self.assertEqual(lam.calls, [("qa-login-reset", "RequestResponse",
                                      {"action": "rotate", "secret": "viewer", "runId": "run-1", "signOut": True})])

    def test_an_unreachable_or_failing_broker_raises(self):
        for lam in (self.FakeLambda(error=AwsError("ResourceNotFoundException", status=404)),
                    self.FakeLambda(reply={"errorMessage": "x"}, function_error="Unhandled"),
                    # a FunctionError is a failure even when the payload happens to look like a reply
                    self.FakeLambda(reply={"ok": True, "versionId": "v1"}, function_error="Unhandled")):
            with self.assertRaises(broker.BrokerUnavailable):
                broker.call_rotate(lam, "qa-login-reset", "viewer", "run-1", sign_out=False)

    def test_a_refusal_is_returned_not_raised(self):
        lam = self.FakeLambda(reply={"ok": False, "error": "lease-not-yours"})
        self.assertEqual(broker.call_rotate(lam, "qa-login-reset", "viewer", "run-1", sign_out=False),
                         {"ok": False, "error": "lease-not-yours"})



class BrokerLambdaWiringTest(unittest.TestCase):
    """The deploy path: lambda_handler builds its three clients from boto3 and its config from the environment."""
    def test_lambda_handler_wires_clients_and_env_config(self):
        w = World()
        clients = {"s3": w.s3, "secretsmanager": w.secrets, "cognito-idp": w.cognito}
        made, kwargs = [], {}
        real_client = getattr(sys.modules["boto3"], "client", None)
        sys.modules["boto3"].client = lambda name, **k: (made.append(name), kwargs.__setitem__(name, k), clients[name])[2]
        class Cfg:
            def __init__(self, **k):
                self.kw = k
        real_cfg = getattr(sys.modules["botocore.config"], "Config", None)
        sys.modules["botocore.config"].Config = Cfg
        self.addCleanup(lambda: setattr(sys.modules["botocore.config"], "Config", real_cfg))
        env = {"QA_BROKER_USER_POOL_ID": POOL, "QA_BROKER_LOCK_BUCKET": "qa-bucket", "QA_BROKER_SECRET_MAP": json.dumps(MAP),
               "QA_BROKER_HANDOFF_BUCKET": "handoff-bucket"}
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        real_clock = broker.time.time
        broker.time.time = lambda: NOW
        try:
            out = broker.lambda_handler({"action": "rotate", "secret": "viewer", "runId": "run-1", "signOut": False}, None)
        finally:
            broker.time.time = real_clock
            sys.modules["boto3"].client = real_client
            for k, v in saved.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertTrue(out["ok"], out)
        self.assertEqual(sorted(made), ["cognito-idp", "s3", "secretsmanager"])
        # B4: presigned URLs must be SigV4 (X-Amz-Expires): botocore's default S3 presign is SigV2 (an absolute Expires).
        self.assertEqual(kwargs["s3"]["config"].kw.get("signature_version"), "s3v4")

    def test_a_missing_env_setting_fails_loudly(self):
        saved = {k: os.environ.pop(k, None) for k in ("QA_BROKER_USER_POOL_ID", "QA_BROKER_LOCK_BUCKET", "QA_BROKER_SECRET_MAP",
                                                      "QA_BROKER_HANDOFF_BUCKET")}
        try:
            with self.assertRaises(KeyError):
                broker.Config.from_env()
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

# ── Item 8: demo@'s secret is protected everywhere, and the scheduled backstop rotates under its own lease ────────────
class LeaseS3(FakeS3):
    """FakeS3 whose lease key behaves like S3's conditional writes: ETags, IfNoneMatch='*', IfMatch on put and delete.
    Every lease call is recorded in `log`."""
    def __init__(self, lease=None, log=None):
        super().__init__(lease)
        self.log = log if log is not None else []
        self.n = 1
        self.etags = {LOCK_SPEC["key"]: '"e1"'} if lease is not None else {}
        self.on_put = None  # hook: called after each non-lease put (a test can move the lease mid-run)

    def get_object(self, Bucket, Key):
        if Key == LOCK_SPEC["key"]:
            if Key not in self.objects:
                raise AwsError("NoSuchKey", status=404)
            return {"Body": io.BytesIO(self.objects[Key]), "ETag": self.etags[Key]}
        return super().get_object(Bucket, Key)

    def put_object(self, Bucket, Key, Body, ContentType=None, Tagging=None, **kw):
        if Key != LOCK_SPEC["key"]:
            return super().put_object(Bucket, Key, Body, ContentType, Tagging, **kw)
        self.log.append(("s3.put", tuple(sorted(kw.items()))))
        if kw.get("IfNoneMatch") == "*" and Key in self.objects:
            raise AwsError("PreconditionFailed", status=412)
        if "IfMatch" in kw and self.etags.get(Key) != kw["IfMatch"]:
            raise AwsError("PreconditionFailed", status=412)
        self.n += 1
        self.objects[Key], self.etags[Key] = Body, f'"e{self.n}"'
        return {"ETag": self.etags[Key]}

    def delete_object(self, Bucket, Key, IfMatch=None):
        if Key != LOCK_SPEC["key"]:
            return super().delete_object(Bucket, Key)
        self.log.append(("s3.delete", IfMatch))
        if Key not in self.objects:
            raise AwsError("NoSuchKey", status=404)
        if IfMatch is not None and self.etags.get(Key) != IfMatch:
            raise AwsError("PreconditionFailed", status=412)
        self.objects.pop(Key); self.etags.pop(Key)
        return {}


EVENT = {"version": "0", "id": "1b2c3d4e-0000-4000-8000-00000000abcd", "detail-type": "Scheduled Event",
         "source": "aws.events", "account": "111122223333", "time": "2026-12-01T18:30:00Z", "region": "us-east-1",
         "resources": ["arn:aws:events:us-east-1:111122223333:rule/qa-login-reset-backstop"], "detail": {}}
BACKSTOP_MAP = {**MAP, "demo": {"secretId": DEMO_SECRET, "username": "demo"}}


class BackstopWorld:
    def __init__(self, lease_obj=None, secret_map=MAP, now=NOW):
        self.calls = []
        self.s3 = LeaseS3(lease_obj, log=self.calls)
        self.secrets, self.cognito = FakeSecrets(self.calls), FakeCognito(self.calls)
        self.secrets._add(DEMO_SECRET, json.dumps({"email": "demo", "password": "demo-Aa1!-keep"}), {"AWSCURRENT"})
        self.config = broker.Config(user_pool_id=POOL, bucket="qa-bucket", secret_map=secret_map, handoff_bucket="h")
        self.now = [now]

    def run(self, event=EVENT):
        return broker.backstop(event, s3=self.s3, secrets=self.secrets, cognito=self.cognito, config=self.config,
                               clock=lambda: self.now[0], rng=random.Random(7))

    def rotated(self):
        return [c[1] for c in self.calls if c[0] == "update_secret_version_stage"]


class ProtectedSecretTest(unittest.TestCase):
    def test_the_spec_protects_demo_and_never_serve_covers_it(self):
        self.assertEqual(SPEC["protectedSecretIds"], [DEMO_SECRET])
        self.assertTrue(set(SPEC["protectedSecretIds"]) <= set(SPEC["handoff"]["neverServe"]))
        self.assertTrue(set(SPEC["protectedSecretIds"]).isdisjoint(m["secretId"] for m in MAP.values()))

    def test_rotate_refuses_a_map_entry_that_resolves_to_a_protected_secret(self):
        arn = f"arn:aws:secretsmanager:us-east-1:111122223333:secret:{DEMO_SECRET}-AbCdEf"
        for sid in (DEMO_SECRET, arn):
            w = World()
            w.config.secret_map = {**MAP, "demo": {"secretId": sid, "username": "demo"}}
            for action in (w.rotate, w.handoff):
                self.assertEqual(action(secret="demo"), {"ok": False, "error": "forbidden-secret"}, (sid, action))
            self.assertEqual(w.calls, [], sid)

    def test_the_real_logins_are_not_protected(self):
        # The viewer secret's name is demo@'s name + "-viewer" (6 characters, the shape of an ARN suffix): it must pass.
        for m in MAP.values():
            self.assertFalse(broker.is_protected(m["secretId"]), m["secretId"])
        self.assertTrue(broker.is_protected(DEMO_SECRET))


class BackstopTest(unittest.TestCase):
    def test_spec_backstop_block(self):
        b = SPEC["backstop"]
        self.assertEqual(b["secrets"], ["viewer", "admin"])
        self.assertTrue(b["owner"].startswith("backstop:") and b["runId"].startswith("backstop-"))
        self.assertEqual((b["signOut"], b["waitSeconds"]), (True, 0))
        self.assertEqual(b["schedule"], "cron(30 18 * * ? *)")
        self.assertIn("backstop:", LOCK_SPEC["fieldRules"]["owner"])
        self.assertEqual(SPEC["version"], 3)

    def test_no_lease_rotates_viewer_then_admin_under_a_backstop_lease(self):
        w = BackstopWorld()
        seen = []
        w.s3.on_put = None
        real_handle = broker.handle
        def spy(event, **kw):  # the lease that handle() reads is the one the backstop wrote
            seen.append((event, json.loads(w.s3.objects[LOCK_SPEC["key"]])))
            return real_handle(event, **kw)
        broker.handle = spy
        try:
            out = w.run()
        finally:
            broker.handle = real_handle
        self.assertEqual(out, {"ok": True, "rotated": ["viewer", "admin"]})
        kinds = [c[0] for c in w.calls]
        self.assertEqual(kinds, ["s3.put",
                                 "put_secret_value", "admin_set_user_password", "admin_user_global_sign_out", "update_secret_version_stage",
                                 "put_secret_value", "admin_set_user_password", "admin_user_global_sign_out", "update_secret_version_stage",
                                 "s3.delete"])
        self.assertEqual(w.calls[0][1], (("IfNoneMatch", "*"),))
        self.assertEqual(w.rotated(), [MAP["viewer"]["secretId"], MAP["admin"]["secretId"]])
        eid = EVENT["id"]
        for event, held in seen:
            self.assertEqual(event, {"action": "rotate", "secret": event["secret"], "runId": f"backstop-{eid}", "signOut": True})
            self.assertEqual((held["owner"], held["runId"]), (f"backstop:{eid}", f"backstop-{eid}"))
        self.assertNotIn(LOCK_SPEC["key"], w.s3.objects)  # released

    def test_a_held_lease_skips_and_writes_nothing(self):
        held = {"owner": "ci:9", "runId": "run-9", "acquiredAt": fmt(NOW - 60), "expiresAt": fmt(NOW + 600)}
        w = BackstopWorld(lease_obj=held)
        before = w.s3.objects[LOCK_SPEC["key"]]
        with self.assertLogs(broker.LOG, level="INFO") as logs:
            out = w.run()
        self.assertEqual(out, {"ok": False, "skipped": "lease-held"})
        self.assertEqual([c for c in w.calls if not c[0].startswith("s3.")], [])
        self.assertNotIn("s3.delete", [c[0] for c in w.calls])
        self.assertEqual(w.s3.objects[LOCK_SPEC["key"]], before)
        self.assertTrue(any("backstop skipped" in r and "ci:9" in r for r in logs.output), logs.output)

    def test_the_backstop_never_waits_for_the_lease(self):
        # A held lease must be a skip at once: a backstop that waited could sit inside the 30 s Lambda timeout, or (with
        # a frozen clock) forever. Pin the wait the backstop asks for, so a waiting backstop fails here, not by hanging.
        asked = []
        real = broker.HarnessLock.acquire
        def spy(lock, wait_seconds):
            asked.append(wait_seconds)
            if wait_seconds:
                raise AssertionError(f"the backstop asked to wait {wait_seconds} s for the lease")
            return real(lock, wait_seconds)
        broker.HarnessLock.acquire = spy
        try:
            held = {"owner": "ci:9", "runId": "run-9", "acquiredAt": fmt(NOW - 60), "expiresAt": fmt(NOW + 600)}
            self.assertEqual(BackstopWorld(lease_obj=held).run(), {"ok": False, "skipped": "lease-held"})
        finally:
            broker.HarnessLock.acquire = real
        self.assertEqual(asked, [0])

    def test_a_lease_inside_the_skew_window_counts_as_held(self):
        skew = LOCK_SPEC["clockSkewSeconds"]
        held = {"owner": "ci:9", "runId": "run-9", "acquiredAt": fmt(NOW - 900), "expiresAt": fmt(NOW)}
        inside = BackstopWorld(lease_obj=held, now=NOW + skew - 1)
        self.assertEqual(inside.run(), {"ok": False, "skipped": "lease-held"})
        self.assertEqual(inside.rotated(), [])
        after = BackstopWorld(lease_obj=held, now=NOW + skew)
        self.assertEqual(after.run(), {"ok": True, "rotated": ["viewer", "admin"]})  # an expired lease is taken over

    def test_never_rotates_outside_viewer_and_admin(self):
        w = BackstopWorld(secret_map=BACKSTOP_MAP)
        out = w.run({**EVENT, "detail": {"secret": "demo", "secrets": ["demo"]}})
        self.assertEqual(out, {"ok": True, "rotated": ["viewer", "admin"]})
        self.assertNotIn(DEMO_SECRET, [c[1] for c in w.calls if len(c) > 1])
        self.assertEqual(w.secrets.current(DEMO_SECRET)["password"], "demo-Aa1!-keep")

    def test_a_failed_rotation_tries_the_other_releases_and_raises(self):
        w = BackstopWorld()
        seeded = []
        class OnceFail(FakeCognito):
            def admin_set_user_password(self, UserPoolId, Username, Password, Permanent):
                super().admin_set_user_password(UserPoolId, Username, Password, Permanent)
                if Username == MAP["viewer"]["username"]:
                    seeded.append(Password)
                    raise AwsError("InternalErrorException", f"could not set {Password}")
        w.cognito = OnceFail(w.calls)
        with self.assertLogs(broker.LOG, level="DEBUG") as logs:
            with self.assertRaises(broker.BackstopFailed) as cm:
                w.run()
        self.assertEqual(w.rotated(), [MAP["admin"]["secretId"]])  # admin still rotated
        self.assertNotIn(LOCK_SPEC["key"], w.s3.objects)  # released
        self.assertIn("viewer=write-failed", str(cm.exception))
        for text in (str(cm.exception), repr(cm.exception), *logs.output):
            self.assertNotIn(seeded[0], text)

    def test_a_lost_lease_stops_before_the_next_rotation(self):
        w = BackstopWorld()
        real = w.secrets.update_secret_version_stage
        def after_viewer(**kw):  # once viewer is done: someone else takes the lease, and our clock passes ttl - skew
            out = real(**kw)
            w.s3.objects[LOCK_SPEC["key"]] = json.dumps({"owner": "ci:7", "runId": "run-7", "acquiredAt": fmt(NOW),
                                                         "expiresAt": fmt(NOW + 900)}).encode()
            w.s3.etags[LOCK_SPEC["key"]] = '"other"'
            w.now[0] = NOW + LOCK_SPEC["ttlSeconds"] - LOCK_SPEC["clockSkewSeconds"]
            return out
        w.secrets.update_secret_version_stage = after_viewer
        with self.assertRaises(broker.BackstopFailed) as cm:
            w.run()
        self.assertEqual(w.rotated(), [MAP["viewer"]["secretId"]])  # admin not attempted
        self.assertIn("admin=lease-lost", str(cm.exception))
        self.assertEqual(json.loads(w.s3.objects[LOCK_SPEC["key"]])["owner"], "ci:7")  # the other holder's lease stays

    def test_a_scheduled_event_without_a_usable_id_is_refused_loudly(self):
        for ev in ({**EVENT, "id": ""}, {k: v for k, v in EVENT.items() if k != "id"}, {**EVENT, "id": "a&b"}):
            w = BackstopWorld()
            with self.assertRaises(broker.BackstopFailed):
                w.run(ev)
            self.assertEqual(w.calls, [])

    def test_lambda_handler_dispatch(self):
        got = []
        real_b, real_h = broker.backstop, broker.handle
        broker.backstop = lambda ev, **kw: got.append(("backstop", ev)) or {"ok": True}
        broker.handle = lambda ev, **kw: got.append(("handle", ev)) or {"ok": True}
        saved = getattr(sys.modules["boto3"], "client", None), getattr(sys.modules["botocore.config"], "Config", None)
        sys.modules["boto3"].client = lambda *a, **k: object()
        sys.modules["botocore.config"].Config = lambda **k: None
        env = {"QA_BROKER_USER_POOL_ID": POOL, "QA_BROKER_LOCK_BUCKET": "b", "QA_BROKER_SECRET_MAP": json.dumps(MAP),
               "QA_BROKER_HANDOFF_BUCKET": "h"}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            rot = {"action": "rotate", "secret": "viewer", "runId": "r", "signOut": False}
            broker.lambda_handler(EVENT, None)
            broker.lambda_handler(rot, None)
            broker.lambda_handler({"source": "aws.events"}, None)
            broker.lambda_handler({"detail-type": "Scheduled Event"}, None)
        finally:
            broker.backstop, broker.handle = real_b, real_h
            sys.modules["boto3"].client, sys.modules["botocore.config"].Config = saved
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual([k for k, _ in got], ["backstop", "handle", "handle", "handle"])
        self.assertEqual(got[1][1], rot)
        w = World()  # a half-shaped scheduled event is not a rotate request either
        out = broker.handle({"source": "aws.events"}, s3=w.s3, secrets=w.secrets, cognito=w.cognito, config=w.config)
        self.assertEqual(out, {"ok": False, "error": "bad-request"})



class BrokerLogLevelTest(unittest.TestCase):
    """The broker's success lines must reach the log under the Lambda runtime's own level, not only in a test.
    Live (2026-11-30, QA's 8c read): over 30 h the broker emitted 0 INFO lines and 6 WARNING ones, so the backstop's
    "backstop rotated" never fed the BackstopRotated metric and the stale alarm stayed ALARM. Every other test here uses
    assertLogs, which LOWERS the logger's level for its duration, so none of them could see this. This one runs in a
    fresh interpreter with the root logger at WARNING (what the runtime leaves for a Text LoggingConfig with no
    ApplicationLogLevel) and a plain handler at NOTSET, and never touches the broker logger's level itself."""
    PROBE = r"""
import io, json, logging, sys
logging.root.handlers[:] = []
logging.root.setLevel(logging.WARNING)
seen = []
class Keep(logging.Handler):
    def emit(self, record):
        seen.append(record.getMessage())
logging.root.addHandler(Keep(level=logging.NOTSET))
import test_broker as tb  # stubs boto3, imports qa_reset_broker fresh
import qa_reset_broker as broker
out = tb.BackstopWorld().run()
print(json.dumps({"enabled": broker.LOG.isEnabledFor(logging.INFO), "out": out, "seen": seen}))
"""

    def test_the_backstop_success_line_is_emitted_at_the_runtime_level(self):
        import subprocess
        r = subprocess.run([sys.executable, "-B", "-c", self.PROBE], capture_output=True, text=True, timeout=60,
                           cwd=os.path.dirname(os.path.abspath(__file__)))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        got = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(got["out"], {"ok": True, "rotated": ["viewer", "admin"]})
        self.assertTrue(got["enabled"], "the broker logger drops INFO at the runtime's WARNING root level")
        self.assertTrue(any(m.startswith("backstop rotated viewer,admin (run backstop-") for m in got["seen"]), got["seen"])
        self.assertTrue(any(m.startswith("rotated viewer (signOut=True)") for m in got["seen"]), got["seen"])


if __name__ == "__main__":
    unittest.main()
