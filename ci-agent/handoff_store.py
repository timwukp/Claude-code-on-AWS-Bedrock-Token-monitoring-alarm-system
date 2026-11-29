"""The login handoff objects (B4): write one, presign its GET, release it. Shared by the reset broker (the QA logins)
and qa_login_fixture (named, non-secret fixtures), so both write the same shape the sign-in script and the guard
expect. Rules: qa_reset_broker_spec.json "handoff". Stdlib only; the S3 client is passed in, and must be SigV4
(botocore's default S3 presign is SigV2: an absolute Expires, no X-Amz-Expires).
"""
import json
import os
import re
import secrets as _secrets

SPEC = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "qa_reset_broker_spec.json"),
                      encoding="utf-8"))["handoff"]
KEY = re.compile("^" + re.escape(SPEC["prefix"]) + r"[0-9a-f]{32}\.json$")
RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")  # also a valid S3 tag value; no '&' or '='


def _code(e) -> str:
    r = getattr(e, "response", None) or {}
    return str((r.get("Error") or {}).get("Code") or type(e).__name__)


class StoreError(Exception):
    """A failed S3 step. Carries the step and the AWS code only: an AWS message may echo the object's body."""
    def __init__(self, step: str, code: str):
        super().__init__(f"{step}: {code}")
        self.step, self.code = step, code


def write(s3, bucket: str, run_id: str, email: str, password: str):
    """Write {email, password} to a fresh handoff key tagged with run_id; return (presigned GET url, key)."""
    if not RUN_ID.fullmatch(str(run_id)):
        raise ValueError("bad runId")
    key = f"{SPEC['prefix']}{_secrets.token_hex(16)}.json"
    body = json.dumps({"email": email, "password": password}).encode()
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json", Tagging=f"runId={run_id}")
    except Exception as e:  # noqa: BLE001
        raise StoreError("PutObject", _code(e)) from None
    finally:
        body = None  # noqa: F841
    try:
        url = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key},
                                        ExpiresIn=SPEC["expiresSeconds"])
    except Exception as e:  # noqa: BLE001
        raise StoreError("Presign", _code(e)) from None
    return url, key


def release(s3, bucket: str, key: str, run_id: str) -> dict:
    """Delete a handoff object, only if it was written for run_id (its tag). No lease needed: a lease can lapse
    before the release. An object that is already gone is a success."""
    if not isinstance(key, str) or not KEY.fullmatch(key):
        return {"ok": False, "error": "bad-request"}
    try:
        tags = {t["Key"]: t["Value"] for t in s3.get_object_tagging(Bucket=bucket, Key=key).get("TagSet", [])}
    except Exception as e:  # noqa: BLE001
        if _code(e) in ("NoSuchKey", "404", "NotFound"):
            return {"ok": True}
        raise StoreError("GetObjectTagging", _code(e)) from None
    if tags.get("runId") != run_id:
        return {"ok": False, "error": "handoff-not-yours"}
    try:
        s3.delete_object(Bucket=bucket, Key=key)
    except Exception as e:  # noqa: BLE001
        raise StoreError("DeleteObject", _code(e)) from None
    return {"ok": True}
