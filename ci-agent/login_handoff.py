"""The QA login handoff (B4): the sign-in script the UI agent runs instead of reading and typing a password.

qa_login_handoff_spec.json holds the one fixed script (a template with a URL placeholder) and the rules. The agent
gets script_for(<presigned GET>): it fetches the login JSON and fills the form itself, returning only a literal
object, so the password never passes through the model's context (spans, logs, Memory). is_handoff_script() is how
the audit (and the Harness guard, which reads the same spec) tell that exact script from anything else.
Stdlib only.
"""
import hashlib
import json
import os
import re

SPEC = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "qa_login_handoff_spec.json"),
                      encoding="utf-8"))
URL_RE = re.compile(SPEC["urlPattern"])
# No backslash inside the literal (QA guard review): a URL ending in \ would escape fetch's closing quote.
_FETCH = re.compile(r'fetch\("([^"\\]*)"\)')
FORBIDDEN = tuple(s.lower() for s in SPEC["forbiddenInToolInput"])
# The same spellings as the Harness guard (rules B11 / B12).
PASSWORD_TARGET = re.compile(r"password|passwd|pwd", re.I)


def script_for(url: str) -> str:
    """The handoff script for one presigned URL. ValueError unless the URL matches the spec's urlPattern (an
    S3 handoff key, https, expiring in at most 300 s), so nothing else can be smuggled into the script."""
    if not isinstance(url, str) or "\\" in url or '"' in url or not URL_RE.fullmatch(url):
        raise ValueError("not a handoff URL")
    return SPEC["template"].replace(SPEC["placeholder"], url)


def is_handoff_script(script) -> bool:
    """True only for the exact template with one handoff URL in its fetch(...)."""
    if not isinstance(script, str):
        return False
    urls = _FETCH.findall(script)
    if len(urls) != 1 or not URL_RE.fullmatch(urls[0]):
        return False
    restored = script.replace(f'fetch("{urls[0]}")', f'fetch("{SPEC["placeholder"]}")', 1)
    return hashlib.sha256(restored.encode()).hexdigest() == SPEC["templateSha256"]


def names_secret_store(text) -> bool:
    """A tool input that names the secret store or the login secrets (any tool, any case)."""
    return any(f in str(text).lower() for f in FORBIDDEN)


def mentions_presigned_s3(text) -> bool:
    return bool(re.search(r"https://[a-z0-9.-]+\.s3[.a-z0-9-]*\.amazonaws\.com/\S*X-Amz-", str(text)))
