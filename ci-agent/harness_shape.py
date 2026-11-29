"""InvokeHarness's input constraints, as botocore 1.43.120 states them (fixtures/invoke_harness_shape.json).

problems(params) returns (side, message) pairs:
- side "client": botocore itself refuses this before sending anything (ParamValidationError);
- side "server": botocore sends it and the service refuses it (a ValidationException).
qa_agent.py refuses a run with any problem before it takes the lease or rotates a password, and the test fake raises
what botocore or the service would. Stdlib only, so the CI tests run without the SDK.
"""
import json
import os
import re

SHAPE = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "invoke_harness_shape.json"),
                       encoding="utf-8"))
_TYPES = {"string": str, "list": list, "integer": int, "structure": dict}


def _side(check: str) -> str:
    return "client" if check in SHAPE["clientSideChecks"] else "server"


def problems(params: dict) -> list:
    out = []
    members = SHAPE["members"]
    for name in SHAPE["required"]:
        if name not in params:
            out.append((_side("required"), f"missing required parameter {name}"))
    for name, value in params.items():
        spec = members.get(name)
        if spec is None:
            out.append((_side("unknown"), f"unknown parameter {name}"))
            continue
        want = _TYPES.get(spec.get("type"))
        if want is not None and (not isinstance(value, want) or (want is int and isinstance(value, bool))):
            out.append((_side("type"), f"{name} must be a {spec['type']}"))
            continue
        if isinstance(value, str):
            if "min" in spec and len(value) < spec["min"]:
                out.append((_side("min"), f"{name} is {len(value)} characters, at least {spec['min']} needed"))
            if "max" in spec and len(value) > spec["max"]:
                out.append((_side("max"), f"{name} is {len(value)} characters, at most {spec['max']} allowed"))
            if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
                out.append((_side("pattern"), f"{name} does not match {spec['pattern']}"))
    return out


def preflight_problem(params: dict):
    """The first problem on either side, as one line, or None."""
    p = problems(params)
    return f"{p[0][1]} ({p[0][0]}-side check, botocore {SHAPE['source']['version']})" if p else None
