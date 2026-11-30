"""Hermes forwarding shim owned by spec-harness."""

import json
import os
import subprocess

_EXECUTABLE = "__SPEC_EXECUTABLE__"
_DISPATCHER = "__SPEC_DISPATCHER__"


def _forward(event, payload):
    if not os.path.isfile(_DISPATCHER):
        return {}
    try:
        result = subprocess.run(
            [_EXECUTABLE, _DISPATCHER, "--host", "hermes", event],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return {}
        return json.loads(result.stdout)
    except (OSError, ValueError):
        return {}


def pre_llm_call(payload):
    return _forward("prompt", payload)


def pre_tool_call(payload):
    return _forward("pre_tool", payload)
