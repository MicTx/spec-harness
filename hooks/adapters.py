"""Data-only host adapter matrix and protocol conversion."""

from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path

STABLE_DIR_PARTS = (".local", "share", "spec-harness")
POSIX_SH = "/bin/sh"
SPEC_LAUNCHER_NAMES = ("spec-hook.sh", "spec-hook.py", "spec_hook.py")
_HOST_FLAG_RE = re.compile(r"(?:^|\s)--host\s+([A-Za-z0-9_-]+)(?:\s|$)")

EVENTS = ("start", "prompt", "pre_tool", "stop")

CLAUDE_EVENTS = {
    "start": "SessionStart",
    "prompt": "UserPromptSubmit",
    "pre_tool": "PreToolUse",
    "stop": "Stop",
}
CURSOR_EVENTS = {
    "start": "sessionStart",
    "prompt": "beforeSubmitPrompt",
    "pre_tool": "beforeShellExecution",
    "stop": "stop",
}
GEMINI_EVENTS = {
    "start": "SessionStart",
    "prompt": "BeforeAgent",
    "pre_tool": "BeforeTool",
    "stop": "AfterAgent",
}

HOSTS = {
    "claude": {
        "config": "~/.claude/settings.json",
        "style": "claude",
        "events": CLAUDE_EVENTS,
        "capabilities": EVENTS,
    },
    "codex": {
        "config": "~/.codex/hooks.json",
        "style": "claude",
        "events": CLAUDE_EVENTS,
        "capabilities": EVENTS,
        # Codex 0.171.0 parses hooks.json with a strict schema (only
        # `description` and `hooks` at the top level) and rejects the whole
        # file on any unknown key, so hook ownership must live in a sidecar
        # file next to the config instead of an inline `x-spec-owned` key.
        "ownership": "sidecar",
    },
    "devin": {
        "config": "~/.config/devin/config.json",
        "style": "claude",
        "events": CLAUDE_EVENTS,
        "capabilities": EVENTS,
    },
    "grok": {
        "config": "~/.grok/hooks/spec.json",
        "style": "claude",
        "events": CLAUDE_EVENTS,
        "capabilities": ("start", "pre_tool"),
    },
    "zcode": {
        "config": "~/.zcode/cli/config.json",
        "style": "claude",
        "events": CLAUDE_EVENTS,
        "capabilities": ("start", "stop"),
    },
    "dsh": {
        "config": "~/.dsh/hooks.json",
        "style": "claude",
        "events": CLAUDE_EVENTS,
        "capabilities": ("pre_tool", "stop"),
    },
    "cursor": {
        "config": "~/.cursor/hooks.json",
        "style": "cursor",
        "events": CURSOR_EVENTS,
        "capabilities": EVENTS,
    },
    "gemini": {
        "config": "~/.gemini/settings.json",
        "style": "gemini",
        "events": GEMINI_EVENTS,
        "capabilities": EVENTS,
    },
    "opencode": {
        "config": "~/.config/opencode/plugins/spec.ts",
        "style": "shim",
        "events": CLAUDE_EVENTS,
        "capabilities": ("start", "prompt", "pre_tool"),
    },
    "pi": {
        "config": "~/.pi/agent/extensions/spec.ts",
        "style": "shim",
        "events": CLAUDE_EVENTS,
        "capabilities": EVENTS,
    },
    "openclaw": {
        "config": "~/.openclaw/plugins/spec.ts",
        "style": "shim",
        "events": CLAUDE_EVENTS,
        "capabilities": EVENTS,
    },
    "hermes": {
        "config": "~/.hermes/plugins/spec/__init__.py",
        "style": "shim",
        "events": CLAUDE_EVENTS,
        "capabilities": ("prompt", "pre_tool"),
    },
    "claude-desktop": {"config": "", "style": "none", "events": {}, "capabilities": ()},
    "agents": {"config": "", "style": "none", "events": {}, "capabilities": ()},
}

MATCHERS = {"pre_tool": "Bash"}


def _home(home: Path | None) -> Path:
    return home if home is not None else Path(os.environ.get("HOME", "~")).expanduser()


def config_path(host: str, home: Path | None = None) -> Path:
    if host == "pi":
        root = Path(os.environ.get("PI_DIR", _home(home) / ".pi")).expanduser()
        return root / "agent" / "extensions" / "spec.ts"
    if host == "opencode":
        root = Path(os.environ.get("XDG_CONFIG_HOME", _home(home) / ".config")).expanduser()
        return root / "opencode" / "plugins" / "spec.ts"
    if host == "hermes":
        root = Path(os.environ.get("HERMES_HOME", _home(home) / ".hermes")).expanduser()
        return root / "plugins" / "spec" / "__init__.py"
    if host == "dsh":
        root = Path(os.environ.get("DSH_HOME", _home(home) / ".dsh")).expanduser()
        return root / "hooks.json"
    value = str(HOSTS[host]["config"])
    if value.startswith("~/"):
        return _home(home) / value[2:]
    return Path(value).expanduser()


def decode(host: str, payload: dict) -> dict:
    del host
    tool_input = payload.get("tool_input") or payload.get("toolInput") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    result = dict(payload)
    result["cwd"] = payload.get("cwd") or payload.get("workspaceRoot") or payload.get("workingDirectory")
    result["command"] = payload.get("command") or tool_input.get("command", "")
    result["file_path"] = (
        payload.get("file_path")
        or payload.get("filePath")
        or tool_input.get("file_path")
        or tool_input.get("filePath", "")
    )
    result["source"] = payload.get("source") or payload.get("trigger") or payload.get("reason", "")
    result["continuing"] = bool(payload.get("stop_hook_active") or payload.get("continuing"))
    return result


def encode(host: str, event: str, action) -> dict:
    if action.deny:
        if host in {"claude", "codex", "zcode", "dsh", "grok", "devin"}:
            return {
                "decision": "block",
                "reason": action.reason,
                "hookSpecificOutput": {
                    "hookEventName": HOSTS[host]["events"].get(event, event),
                    "permissionDecision": "deny",
                    "permissionDecisionReason": action.reason,
                },
            }
        if host == "cursor":
            return {"permission": "deny", "user_message": action.reason}
        return {"decision": "deny", "reason": action.reason}
    if action.block:
        if host == "cursor":
            return {"followup_message": action.reason}
        if host == "gemini":
            return {"decision": "block", "reason": action.reason}
        return {"decision": "block", "reason": action.reason}
    if action.context:
        if host == "cursor":
            # Cursor's only Stop output is a follow-up, which starts another turn; a release sends none.
            return {}
        if host in {"opencode", "pi", "openclaw", "hermes"}:
            return {"context": action.context}
        return {
            "hookSpecificOutput": {
                "hookEventName": HOSTS[host]["events"].get(event, event),
                "additionalContext": action.context,
            }
        }
    return {}


def capabilities(host: str) -> tuple[str, ...]:
    return tuple(HOSTS[host]["capabilities"])


def stable_launcher_dir(home: Path | None = None) -> Path:
    return _home(home).joinpath(*STABLE_DIR_PARTS)


def stable_launcher_path(home: Path | None = None) -> Path:
    name = "spec-hook.py" if os.name == "nt" else "spec-hook.sh"
    return stable_launcher_dir(home) / name


def hook_command(hook_path: Path, python_bin: str | None = None) -> tuple[str, Path]:
    if os.name == "nt":
        return (python_bin or sys.executable or "python", hook_path)
    dispatcher = hook_path.with_name("spec-hook.sh") if hook_path.name == "spec_hook.py" else hook_path
    return (POSIX_SH, dispatcher)


def format_hook_command(host: str, event: str, hook_path: Path, *, python_bin: str | None = None) -> str:
    executable, dispatcher = hook_command(hook_path, python_bin=python_bin)
    if os.name == "nt":
        return f"{shlex.quote(executable)} {shlex.quote(str(dispatcher))} --host {host} {event}"
    guard = f'if [ -f "$0" ]; then exec {POSIX_SH} "$0" "$@"; fi'
    return f"{POSIX_SH} -c {shlex.quote(guard)} {shlex.quote(str(dispatcher))} --host {host} {event}"


def is_spec_hook_command(host: str, command: str) -> bool:
    if not isinstance(command, str) or not any(name in command for name in SPEC_LAUNCHER_NAMES):
        return False
    match = _HOST_FLAG_RE.search(command)
    return bool(match and match.group(1) == host)


def extract_launcher_path(command: str) -> Path | None:
    if not isinstance(command, str) or not command.strip():
        return None
    try:
        tokens = shlex.split(command, posix=(os.name != "nt"))
    except ValueError:
        return None
    for token in tokens:
        if Path(token).name in SPEC_LAUNCHER_NAMES:
            return Path(token)
    return None


def render_config(host: str, hook_path: Path, *, python_bin: str | None = None) -> dict:
    events = HOSTS[host]["events"]
    hooks = {}
    for event in capabilities(host):
        command_line = format_hook_command(host, event, hook_path, python_bin=python_bin)
        name = events[event]
        if host in {"cursor", "gemini"}:
            hooks[name] = [{"type": "command", "command": command_line}]
        elif HOSTS[host]["style"] == "claude":
            hooks[name] = [
                {
                    "matcher": MATCHERS.get(event, "*"),
                    "hooks": [{"type": "command", "command": command_line}],
                }
            ]
        else:
            hooks[name] = [{"type": "command", "command": command_line}]
    return {"hooks": hooks}
