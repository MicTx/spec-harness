"""Stable hook launcher synchronization, config merging, and deep host verification."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from adapters import (
    HOSTS,
    SPEC_LAUNCHER_NAMES,
    capabilities,
    config_path,
    env_root,
    extract_launcher_path,
    is_spec_hook_command,
    stable_launcher_dir,
    stable_launcher_path,
)

SHIM_HOSTS = frozenset({"opencode", "pi", "openclaw", "hermes"})
OWNERSHIP_KEY = "x-spec-owned"

WINDOWS_WRAPPER = """#!/usr/bin/env python3
\"\"\"Canonical Windows hook launcher owned by spec-harness.\"\"\"
from __future__ import annotations
import json, runpy, sys
from pathlib import Path

_CANDIDATES = (
    ".config/magpie/library/skills/spec .agents/skills/spec .claude/skills/spec "
    ".codex/skills/spec .cursor/skills/spec .gemini/skills/spec .config/opencode/skills/spec "
    ".pi/agent/skills/spec .openclaw/skills/spec .hermes/skills/spec .zcode/skills/spec .dsh/skills/spec"
).split()

def _resolve_runtime(base: Path) -> Path | None:
    try:
        root = json.loads((base / "hook-runtime.json").read_text(encoding="utf-8")).get("runtime_root", "")
        if root and (p := Path(root) / "hooks" / "spec_hook.py").is_file():
            return p
    except (OSError, ValueError, TypeError):
        pass
    home = Path.home()
    return next((t for p in _CANDIDATES if (t := home / p / "hooks" / "spec_hook.py").is_file()), None)

def main() -> int:
    if (runtime := _resolve_runtime(Path(__file__).resolve().parent)) is None:
        return 0
    sys.argv = [str(runtime), *sys.argv[1:]]
    try:
        runpy.run_path(str(runtime), run_name="__main__")
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 0
    except Exception:
        return 0
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
"""


target_config = config_path


def atomic_write(target: Path, content: str, mode: int | None = None) -> None:
    if target.is_symlink():
        raise ValueError(f"refusing to write symlink target: {target}")
    temporary = target.with_name(target.name + ".spec-tmp")
    if temporary.is_symlink():
        raise ValueError(f"refusing to write symlink temp file: {temporary}")
    temporary.write_text(content, encoding="utf-8")
    if mode is not None:
        temporary.chmod(mode)
    temporary.replace(target)


def resolve_python_bin(python_bin: str | None) -> str:
    candidate = python_bin or sys.executable or ""
    if candidate and not os.path.isabs(candidate):
        candidate = shutil.which(candidate) or candidate
    if "\n" in candidate or "\r" in candidate:
        raise ValueError("python binary path must not contain newlines")
    return candidate


def sync_stable_launcher(
    installed_root: Path,
    *,
    hooks_dir: Path,
    home: Path | None = None,
    python_bin: str | None = None,
) -> Path:
    """Install/refresh the canonical user-level hook launcher under ~/.local/share/spec-harness."""
    root_str = str(installed_root.resolve())
    if "\n" in root_str or "\r" in root_str:
        raise ValueError("installed root must not contain newlines")
    resolved_python = resolve_python_bin(python_bin)
    launcher_dir = stable_launcher_dir(home)
    if launcher_dir.is_symlink() or (launcher_dir.exists() and not launcher_dir.is_dir()):
        raise ValueError(f"unsafe stable launcher directory: {launcher_dir}")
    launcher_dir.mkdir(parents=True, exist_ok=True)
    launcher = stable_launcher_path(home)
    if os.name == "nt":
        atomic_write(launcher, WINDOWS_WRAPPER, mode=0o755)
        meta = {"runtime_root": root_str, "python_bin": resolved_python}
        atomic_write(launcher_dir / "hook-runtime.json", json.dumps(meta, indent=2) + "\n", mode=0o644)
        return launcher
    bundled = Path(__file__).resolve().parent
    sources = (installed_root / "hooks", hooks_dir, bundled)
    for name, mode in (("spec-hook.sh", 0o755), ("spec-probe.awk", 0o644)):
        source = next((base / name for base in sources if (base / name).is_file()), bundled / name)
        atomic_write(launcher_dir / name, source.read_text(encoding="utf-8"), mode=mode)
    env_body = f"SPEC_RUNTIME_ROOT={root_str}\nSPEC_PYTHON_BIN={resolved_python}\n"
    atomic_write(launcher_dir / "hook-runtime.env", env_body, mode=0o644)
    return launcher


def remove_commands(value, commands: set[str], host: str | None = None):
    if isinstance(value, list):
        kept = []
        for item in value:
            if isinstance(item, dict):
                cmd = item.get("command")
                if cmd in commands or (host is not None and is_spec_hook_command(host, cmd)):
                    continue
            cleaned = remove_commands(item, commands, host)
            if cleaned is not None:
                kept.append(cleaned)
        return kept
    if isinstance(value, dict):
        cleaned = {key: remove_commands(item, commands, host) for key, item in value.items()}
        return None if cleaned.get("hooks") == [] else cleaned
    return value


def owned_commands(owned: object) -> set[str]:
    if isinstance(owned, dict):
        if "commands" in owned:
            return owned_commands(owned["commands"])
        owned = list(owned.values())
    return {command for command in owned if isinstance(command, str)} if isinstance(owned, list) else set()


def ownership_target(host: str, config_target: Path) -> Path:
    if HOSTS[host].get("ownership") == "sidecar":
        return config_target.with_name(config_target.name + ".spec-owned.json")
    return config_target


def load_ownership(host: str, config_target: Path) -> set[str]:
    commands: set[str] = set()
    for path in {config_target, ownership_target(host, config_target)}:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            commands |= owned_commands(data.get(OWNERSHIP_KEY))
    return commands


def rendered_commands(rendered: dict) -> dict[str, str]:
    return {
        event: entries[0]["hooks"][0]["command"]
        if entries and isinstance(entries[0].get("hooks"), list)
        else entries[0]["command"]
        for event, entries in rendered["hooks"].items()
    }


def strip_spec_hooks(host: str, existing: dict, config_target: Path) -> dict:
    owned = load_ownership(host, config_target) | owned_commands(existing.get(OWNERSHIP_KEY, {}))
    data = remove_commands(existing, owned, host=host)
    data = data if isinstance(data, dict) else {}
    data.pop(OWNERSHIP_KEY, None)
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("host hooks config must be a JSON object")
    previous = existing.get("hooks", {})
    for event in list(hooks):
        if not hooks[event] and isinstance(previous, dict) and previous.get(event):
            del hooks[event]
    data["hooks"] = hooks
    return data


def merge_hook_config(host: str, existing: dict, rendered: dict, config_target: Path) -> dict:
    data = strip_spec_hooks(host, existing, config_target)
    for event, entries in rendered["hooks"].items():
        data["hooks"].setdefault(event, []).extend(entries)
    if ownership_target(host, config_target) == config_target:
        data[OWNERSHIP_KEY] = {"commands": list(rendered_commands(rendered).values())}
    return data


def _host_root_dir(host: str, home: Path | None) -> Path:
    if host == "pi":
        return env_root("PI_DIR", home, ".pi") / "agent"
    if host == "opencode":
        return env_root("XDG_CONFIG_HOME", home, ".config") / "opencode"
    if host == "hermes":
        return env_root("HERMES_HOME", home, ".hermes")
    if host == "dsh":
        return env_root("DSH_HOME", home, ".dsh")
    base = home if home is not None else Path(os.environ.get("HOME", "~")).expanduser()
    if host == "devin":
        return base / ".config" / "devin"
    return base / f".{host}"


def detect_hosts(home: Path | None = None, which=shutil.which) -> list[str]:
    """Return hook-capable hosts present on this machine, or all if none detected."""
    capable = [host for host in HOSTS if capabilities(host)]
    detected = []
    for host in capable:
        target = target_config(host, home)
        cli_name = "cursor-agent" if host == "cursor" else host
        if target.is_file() or _host_root_dir(host, home).is_dir() or which(cli_name):
            detected.append(host)
    return detected or capable


def _read_runtime_env(launcher: Path) -> tuple[str, str]:
    if os.name == "nt":
        meta = launcher.parent / "hook-runtime.json"
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            return str(data.get("runtime_root", "")), str(data.get("python_bin", ""))
        except (OSError, ValueError, TypeError):
            return "", ""
    env_file = launcher.parent / "hook-runtime.env"
    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return "", ""
    values = dict(line.split("=", 1) for line in lines if "=" in line)
    return values.get("SPEC_RUNTIME_ROOT", ""), values.get("SPEC_PYTHON_BIN", "")


def _resolve_runtime_for(launcher: Path, home: Path | None) -> Path | None:
    sibling = launcher.parent / "spec_hook.py"
    if sibling.is_file():
        return sibling
    runtime_root, _ = _read_runtime_env(launcher)
    if runtime_root and (Path(runtime_root) / "hooks" / "spec_hook.py").is_file():
        return Path(runtime_root) / "hooks" / "spec_hook.py"
    base = home if home is not None else Path(os.environ.get("HOME", "~")).expanduser()
    paths = (
        ".agents/skills/spec .claude/skills/spec .codex/skills/spec .cursor/skills/spec "
        ".gemini/skills/spec .openclaw/skills/spec .zcode/skills/spec .config/devin/skills/spec .grok/skills/spec"
    ).split()
    candidates = [
        env_root("MAGPIE_LIBRARY_SKILLS_DIR", home, ".config", "magpie", "library", "skills") / "spec",
        *(_host_root_dir(host, home) / "skills" / "spec" for host in ("opencode", "pi", "hermes", "dsh")),
        *(base / p for p in paths),
    ]
    return next((p / "hooks" / "spec_hook.py" for p in candidates if (p / "hooks" / "spec_hook.py").is_file()), None)


def _python_works(launcher: Path) -> bool:
    _, configured = _read_runtime_env(launcher)
    candidates = [configured, shutil.which("python3") or ""]
    if os.name != "nt":
        candidates.extend(["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"])
    candidates.append(shutil.which("python") or "")
    for candidate in dict.fromkeys(candidates):
        if not candidate or not Path(candidate).is_file():
            continue
        try:
            command = [candidate, "-c", "import sys; raise SystemExit(0 if sys.version_info[0] >= 3 else 1)"]
            probe = subprocess.run(command, capture_output=True, timeout=5)
            if probe.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def _extract_json_commands(entries: object) -> list[str]:
    commands: list[str] = []
    if not isinstance(entries, list):
        return commands
    for item in entries:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("command"), str):
            commands.append(item["command"])
        commands.extend(_extract_json_commands(item.get("hooks")))
    return commands


def _extract_shim_paths(text: str) -> tuple[str | None, str | None]:
    disp = re.search(r'(?:const\s+dispatcher|_DISPATCHER)\s*=\s*(".*?")', text)
    exe = re.search(r'(?:const\s+executable|_EXECUTABLE)\s*=\s*(".*?")', text)
    try:
        dispatcher = json.loads(disp.group(1)) if disp else None
        executable = json.loads(exe.group(1)) if exe else None
    except ValueError:
        return None, None
    return executable, dispatcher


def _smoke_valid_output(proc: subprocess.CompletedProcess[str]) -> bool:
    if proc.returncode != 0 or "Spec hook degraded:" in proc.stdout:
        return False
    text = proc.stdout.strip()
    try:
        if text:
            json.loads(text)
    except ValueError:
        return False
    return True


def _smoke_run(command, *, shell: bool = False, **kwargs) -> bool:
    try:
        with tempfile.TemporaryDirectory(prefix="spec-smoke-") as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / ".spec").mkdir()
            payload = json.dumps({"cwd": str(root)}) + "\n"
            proc = subprocess.run(
                command, shell=shell, input=payload, capture_output=True, text=True, timeout=5, **kwargs
            )
            return _smoke_valid_output(proc)
    except (OSError, subprocess.SubprocessError):
        return False


def _smoke_json_command(command: str) -> bool:
    return _smoke_run(command, shell=True, **({"executable": "/bin/sh"} if os.name != "nt" else {}))


def _smoke_shim(executable: str, dispatcher: str, host: str, event: str) -> bool:
    return _smoke_run([executable, dispatcher, "--host", host, event])


def _probe_runtime(result: dict, issues: list[str], launcher: Path, home: Path | None) -> None:
    if not launcher.is_file():
        return
    result["runtime_ok"] = _resolve_runtime_for(launcher, home) is not None
    if not result["runtime_ok"]:
        issues.append("runtime spec_hook.py not found")
    result["python_ok"] = _python_works(launcher)
    if not result["python_ok"]:
        issues.append("working Python 3 not found")


def _finish_health(result: dict) -> dict:
    keys = ("wired", "launcher_exists", "runtime_ok", "python_ok", "smoke_ok")
    result["healthy"] = all(result[k] for k in keys) and not result["stale"]
    return result


def inspect_host(host: str, home: Path | None = None) -> dict:
    """Verify hook wiring, launcher existence, runtime/Python reachability, and live execution."""
    target = target_config(host, home) if host in HOSTS else Path("")
    issues: list[str] = []
    expected_stable = stable_launcher_path(home)
    result = {
        **dict.fromkeys(("wired", "healthy", "launcher_exists", "runtime_ok", "python_ok", "smoke_ok", "stale"), False),
        "host": host,
        "issues": issues,
        "config": str(target),
    }

    def fail(msg: str) -> dict:
        issues.append(msg)
        return result

    if host not in HOSTS or not capabilities(host):
        return fail("host has no hook capability")
    if not target.is_file():
        return fail("hook config missing")
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        return fail(f"unreadable hook config: {exc}")

    if host in SHIM_HOSTS:
        if "spec-harness" not in text:
            return fail("shim missing spec-harness ownership marker")
        executable, dispatcher = _extract_shim_paths(text)
        if not executable or not dispatcher:
            return fail("shim missing executable or dispatcher path")
        result["wired"] = True
        launcher = Path(dispatcher)
        result["launcher_exists"] = launcher.is_file()
        if not result["launcher_exists"]:
            issues.append(f"missing launcher: {launcher}")
        try:
            if launcher.resolve() != expected_stable.resolve():
                result["stale"] = True
                issues.append(f"stale launcher path: {launcher}")
        except OSError:
            result["stale"] = True
        if result["launcher_exists"]:
            _probe_runtime(result, issues, launcher, home)
            result["smoke_ok"] = _smoke_shim(executable, dispatcher, host, capabilities(host)[0])
            if not result["smoke_ok"]:
                issues.append("hook smoke probe failed")
        return _finish_health(result)

    try:
        data = json.loads(text)
    except ValueError:
        return fail("invalid JSON in hook config")
    if not isinstance(hooks := data.get("hooks") if isinstance(data, dict) else None, dict):
        return fail("missing hooks object")

    def is_spec_cmd(cmd: str) -> bool:
        return is_spec_hook_command(host, cmd) or any(name in cmd for name in SPEC_LAUNCHER_NAMES)

    event_map = HOSTS[host]["events"]
    expected_events = {event_map[event] for event in capabilities(host)}
    spec_commands, missing_events = [], []
    for event in capabilities(host):
        host_event = event_map[event]
        cmds = [cmd for cmd in _extract_json_commands(hooks.get(host_event)) if is_spec_cmd(cmd)]
        if not cmds:
            missing_events.append(host_event)
            continue
        if len(cmds) > 1:
            result["stale"] = True
            issues.append(f"duplicate Spec hooks on {host_event}")
        spec_commands.extend(cmds)

    for host_event, entries in hooks.items():
        if host_event not in expected_events and any(is_spec_cmd(c) for c in _extract_json_commands(entries)):
            result["stale"] = True
            issues.append(f"retired Spec hook on {host_event}")

    if missing_events:
        return fail("missing hook events: " + ", ".join(missing_events))

    result["wired"] = True
    launchers, unguarded, stale_paths = [], False, set()
    for cmd in spec_commands:
        if (launcher := extract_launcher_path(cmd)) is None:
            issues.append(f"unparseable Spec hook command: {cmd}")
            continue
        launchers.append(launcher)
        if os.name != "nt" and 'if [ -f "$0" ]' not in cmd:
            result["stale"] = unguarded = True
        try:
            if launcher.resolve() != expected_stable.resolve():
                result["stale"] = True
                stale_paths.add(str(launcher))
        except OSError:
            result["stale"] = True
    if unguarded:
        issues.append("unguarded hook command (upgrade recommended)")
    if stale_paths:
        issues.append("stale launcher path: " + ", ".join(sorted(stale_paths)))
    if not launchers:
        return result

    missing_files = [str(path) for path in launchers if not path.is_file()]
    result["launcher_exists"] = not missing_files
    if missing_files:
        issues.append("missing launcher: " + ", ".join(sorted(set(missing_files))))
    _probe_runtime(result, issues, launchers[0], home)
    result["smoke_ok"] = _smoke_json_command(spec_commands[0])
    if not result["smoke_ok"]:
        issues.append("hook smoke probe failed")
    return _finish_health(result)
