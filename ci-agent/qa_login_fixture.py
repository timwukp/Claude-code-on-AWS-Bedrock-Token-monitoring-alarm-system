"""qa-login-fixture (B4): sign-in objects for eval_runner's golden tests, served through the same login handoff as
the reset broker's (handoff_store.py, qa_login_handoff_spec.json), so the agent signs in the same way.

It serves NAMED fixtures only, from its deploy config (env QA_FIXTURES): e.g. the Harness demo page's public
credential, or a deliberately wrong one for the wrong-password case. A caller names a fixture and can't supply
content. Its role has no Secrets Manager and no Cognito grant, and it checks no lease (it serves no secret). Who may
invoke it is a resource policy naming principals at deploy (none by default).

    {"action": "fixture", "name": "<fixture name>", "runId": "<caller's run id>"}  -> {ok, url, key}
    {"action": "release-handoff", "key": "handoff/<32 hex>.json", "runId": "..."}  -> {ok}
"""
import json
import logging
import os

import handoff_store

LOG = logging.getLogger("qa_login_fixture")


class Config:
    def __init__(self, bucket: str, fixtures):
        if not isinstance(fixtures, dict) or not fixtures:
            raise ValueError("QA_FIXTURES must name at least one fixture")
        for name, f in fixtures.items():
            if not name or not isinstance(f, dict) or set(f) != {"email", "password"} \
                    or not all(isinstance(v, str) and v for v in f.values()):
                raise ValueError(f"fixture {name!r} must be exactly {{email, password}}, non-empty strings")
        self.bucket, self.fixtures = bucket, fixtures

    @classmethod
    def from_env(cls):
        return cls(os.environ["QA_FIXTURE_BUCKET"], json.loads(os.environ["QA_FIXTURES"]))


def _refuse(error: str) -> dict:
    LOG.warning("refused: %s", error)
    return {"ok": False, "error": error}


def handle(event, *, s3, config: Config) -> dict:
    if not isinstance(event, dict) or not handoff_store.RUN_ID.fullmatch(str(event.get("runId", ""))):
        return _refuse("bad-request")
    action = event.get("action")
    if action == "release-handoff":
        if set(event) != {"action", "key", "runId"}:
            return _refuse("bad-request")
        try:
            out = handoff_store.release(s3, config.bucket, event["key"], event["runId"])
        except handoff_store.StoreError as e:
            LOG.warning("release failed: %s", e)
            return _refuse("write-failed")
        return out if out["ok"] else _refuse(out["error"])
    if action != "fixture" or set(event) != {"action", "name", "runId"} or not isinstance(event["name"], str):
        return _refuse("bad-request")  # no content from the caller: a name, nothing else
    f = config.fixtures.get(event["name"])
    if f is None:
        return _refuse("unknown-fixture")
    try:
        url, key = handoff_store.write(s3, config.bucket, event["runId"], f["email"], f["password"])
    except handoff_store.StoreError as e:
        LOG.warning("write failed: %s", e)
        return _refuse("write-failed")
    LOG.info("fixture %s for run %s -> %s", event["name"], event["runId"], key)
    return {"ok": True, "url": url, "key": key}


def lambda_handler(event, context):
    """AWS Lambda entry point (handler: qa_login_fixture.lambda_handler). An S3 client and nothing else."""
    import boto3
    from botocore.config import Config as BotoConfig
    s3 = boto3.client("s3", config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "virtual"}))
    return handle(event, s3=s3, config=Config.from_env())
