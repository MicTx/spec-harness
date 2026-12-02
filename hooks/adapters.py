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

CLAUDE_EVENTS = {"start": "SessionStart", "prompt": "UserPromptSubmit", "pre_tool": "PreToolUse", "stop": "Stop"}
CURSOR_EVENTS = {
    "start": "sessionStart",
    "prompt": "beforeSubmitPrompt",
    "pre_tool": "beforeShellExecution",
    "stop": "stop",
}
GEMINI_EVENTS = {"start": "SessionStart", "prompt": "BeforeAgent", "pre_tool": "BeforeTool", "stop": "AfterAgent"}


def _host(config: str, style: str = "claude", caps: tuple[str, ...] = EVENTS, **extra) -> dict:
    events = {"cursor": CURSOR_EVENTS, "gemini": GEMINI_EVENTS, "none": {}}.get(style, CLAUDE_EVENTS)
    return {"config": config, "style": style, "events": events, "capabilities": caps, **extra}


HOSTS = {
    "claude": _host("~/.claude/settings.json"),
    # Codex 0.171.0 rejects unknown top-level keys in hooks.json; keep ownership in a sidecar.
    "codex": _host("~/.codex/hooks.json", ownership="sidecar"),
    "devin": _host("~/.config/devin/config.json"),
    "grok": _host("~/.grok/hooks/spec.json", caps=("start", "pre_tool")),
    "zcode": _host("~/.zcode/cli/config.json", caps=("start", "stop")),
    "dsh": _host("~/.dsh/hooks.json", caps=("pre_tool", "stop")),
    "cursor": _host("~/.cursor/hooks.json", "cursor"),
    "gemini": _host("~/.gemini/settings.json", "gemini"),
    "opencode": _host("~/.config/opencode/plugins/spec.ts", "shim", ("start", "prompt", "pre_tool")),
    "pi": _host("~/.pi/agent/extensions/spec.ts", "shim"),
    "openclaw": _host("~/.openclaw/plugins/spec.ts", "shim"),
    "hermes": _host("~/.hermes/plugins/spec/__init__.py", "shim", ("prompt", "pre_tool")),
    "claude-desktop": _host("", "none", ()),
    "agents": _host("", "none", ()),
}

MATCHERS = {"pre_tool": "Bash"}


def _home(home: Path | None) -> Path:
    return home if home is not None else Path(os.environ.get("HOME", "~")).expanduser()


def env_root(var: str, home: Path | None, *parts: str) -> Path:
    default = _home(home).joinpath(*parts)
    return default if home is not None else Path(os.environ.get(var, default)).expanduser()


_ENV_PATHS = {
    "pi": ("PI_DIR", ".pi", "agent/extensions/spec.ts"),
    "opencode": ("XDG_CONFIG_HOME", ".config", "opencode/plugins/spec.ts"),
    "hermes": ("HERMES_HOME", ".hermes", "plugins/spec/__init__.py"),
    "dsh": ("DSH_HOME", ".dsh", "hooks.json"),
}


def config_path(host: str, home: Path | None = None) -> Path:
    if host in _ENV_PATHS:
        var, d, sub = _ENV_PATHS[host]
        return env_root(var, home, d) / sub
    value = str(HOSTS[host]["config"])
    return (_home(home) / value[2:]) if value.startswith("~/") else Path(value).expanduser()


def decode(host: str, payload: dict) -> dict:
    del host
    ti = payload.get("tool_input") or payload.get("toolInput") or {}
    ti = ti if isinstance(ti, dict) else {}
    return {
        **payload,
        "cwd": payload.get("cwd") or payload.get("workspaceRoot") or payload.get("workingDirectory"),
        "command": payload.get("command") or ti.get("command", ""),
        "file_path": payload.get("file_path")
        or payload.get("filePath")
        or ti.get("file_path")
        or ti.get("filePath", ""),
        "source": payload.get("source") or payload.get("trigger") or payload.get("reason", ""),
        "continuing": bool(payload.get("stop_hook_active") or payload.get("continuing")),
    }


def encode(host: str, event: str, action) -> dict:
    ev = HOSTS[host]["events"].get(event, event)
    if action.deny:
        if host in {"claude", "codex", "zcode", "dsh", "grok", "devin"}:
            return {
                "decision": "block",
                "reason": action.reason,
                "hookSpecificOutput": {
                    "hookEventName": ev,
                    "permissionDecision": "deny",
                    "permissionDecisionReason": action.reason,
                },
            }
        if host == "cursor":
            return {"permission": "deny", "user_message": action.reason}
        return {"decision": "deny", "reason": action.reason}
    if action.block:
        return (
            {"followup_message": action.reason} if host == "cursor" else {"decision": "block", "reason": action.reason}
        )
    if action.context:
        if host == "cursor":
            # Cursor's only Stop output is a follow-up, which starts another turn; a release sends none.
            return {}
        if host in {"opencode", "pi", "openclaw", "hermes"}:
            return {"context": action.context}
        return {"hookSpecificOutput": {"hookEventName": ev, "additionalContext": action.context}}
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
