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
    extract_launcher_path,
    is_spec_hook_command,
    stable_launcher_dir,
    stable_launcher_path,
)

SHIM_HOSTS = frozenset({"opencode", "pi", "openclaw", "hermes"})
OWNERSHIP_KEY = "x-spec-owned"
_HOST_CLIS = {
    "claude": "claude",
    "codex": "codex",
    "devin": "devin",
    "cursor": "cursor-agent",
    "gemini": "gemini",
    "grok": "grok",
    "opencode": "opencode",
    "openclaw": "openclaw",
    "hermes": "hermes",
    "pi": "pi",
    "zcode": "zcode",
    "dsh": "dsh",
}

WINDOWS_WRAPPER = """#!/usr/bin/env python3
\"\"\"Canonical Windows hook launcher owned by spec-harness.\"\"\"
from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path


def _candidates(home: Path) -> list[Path]:
    return [
        home / ".config" / "magpie" / "library" / "skills" / "spec",
        home / ".agents" / "skills" / "spec",
        home / ".claude" / "skills" / "spec",
        home / ".codex" / "skills" / "spec",
        home / ".cursor" / "skills" / "spec",
        home / ".gemini" / "skills" / "spec",
        home / ".config" / "opencode" / "skills" / "spec",
        home / ".pi" / "agent" / "skills" / "spec",
        home / ".openclaw" / "skills" / "spec",
        home / ".hermes" / "skills" / "spec",
        home / ".zcode" / "skills" / "spec",
        home / ".dsh" / "skills" / "spec",
    ]


def _resolve_runtime(base: Path) -> Path | None:
    meta = base / "hook-runtime.json"
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
        root = data.get("runtime_root", "")
        if root and (Path(root) / "hooks" / "spec_hook.py").is_file():
            return Path(root) / "hooks" / "spec_hook.py"
    except (OSError, ValueError, TypeError):
        pass
    for root in _candidates(Path.home()):
        target = root / "hooks" / "spec_hook.py"
        if target.is_file():
            return target
    return None


def main() -> int:
    runtime = _resolve_runtime(Path(__file__).resolve().parent)
    if runtime is None:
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


def target_config(host: str, home: Path | None) -> Path:
    return config_path(host, home)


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
        found = shutil.which(candidate)
        if found:
            candidate = found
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
    source_hooks = installed_root / "hooks"
    bundled_hooks = Path(__file__).resolve().parent
    launcher_candidates = (source_hooks / "spec-hook.sh", hooks_dir / "spec-hook.sh", bundled_hooks / "spec-hook.sh")
    probe_candidates = (source_hooks / "spec-probe.awk", hooks_dir / "spec-probe.awk", bundled_hooks / "spec-probe.awk")
    launcher_src = next((path for path in launcher_candidates if path.is_file()), bundled_hooks / "spec-hook.sh")
    probe_src = next((path for path in probe_candidates if path.is_file()), bundled_hooks / "spec-probe.awk")
    atomic_write(launcher, launcher_src.read_text(encoding="utf-8"), mode=0o755)
    atomic_write(launcher_dir / "spec-probe.awk", probe_src.read_text(encoding="utf-8"), mode=0o644)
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
            if isinstance(cleaned, dict) and cleaned.get("hooks") == []:
                continue
            if cleaned is not None:
                kept.append(cleaned)
        return kept
    if isinstance(value, dict):
        cleaned = {key: remove_commands(item, commands, host) for key, item in value.items()}
        if "hooks" in cleaned and cleaned["hooks"] == []:
            return None
        return cleaned
    return value


def owned_commands(owned: object) -> set[str]:
    if isinstance(owned, list):
        return {command for command in owned if isinstance(command, str)}
    if isinstance(owned, dict) and "commands" in owned:
        return owned_commands(owned["commands"])
    if not isinstance(owned, dict):
        return set()
    return {command for command in owned.values() if isinstance(command, str)}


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
    base = home if home is not None else Path(os.environ.get("HOME", "~")).expanduser()
    if host == "pi":
        return Path(os.environ.get("PI_DIR", base / ".pi")).expanduser() / "agent"
    if host == "opencode":
        return Path(os.environ.get("XDG_CONFIG_HOME", base / ".config")).expanduser() / "opencode"
    if host == "hermes":
        return Path(os.environ.get("HERMES_HOME", base / ".hermes")).expanduser()
    if host == "dsh":
        return Path(os.environ.get("DSH_HOME", base / ".dsh")).expanduser()
    if host == "devin":
        return base / ".config" / "devin"
    return base / f".{host}"


def detect_hosts(home: Path | None = None, which=shutil.which) -> list[str]:
    """Return hook-capable hosts present on this machine, or all if none detected."""
    capable = [host for host in HOSTS if capabilities(host)]
    detected = []
    for host in capable:
        target = target_config(host, home)
        cli_name = _HOST_CLIS.get(host, "")
        if target.is_file() or _host_root_dir(host, home).is_dir() or (cli_name and which(cli_name)):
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
    runtime_root = python_bin = ""
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("SPEC_RUNTIME_ROOT="):
                runtime_root = line.split("=", 1)[1]
            elif line.startswith("SPEC_PYTHON_BIN="):
                python_bin = line.split("=", 1)[1]
    except OSError:
        pass
    return runtime_root, python_bin


def _resolve_runtime_for(launcher: Path, home: Path | None) -> Path | None:
    if launcher.name == "spec_hook.py" and launcher.is_file():
        return launcher
    sibling = launcher.parent / "spec_hook.py"
    if sibling.is_file():
        return sibling
    runtime_root, _ = _read_runtime_env(launcher)
    if runtime_root and (Path(runtime_root) / "hooks" / "spec_hook.py").is_file():
        return Path(runtime_root) / "hooks" / "spec_hook.py"
    base = home if home is not None else Path(os.environ.get("HOME", "~")).expanduser()
    candidates = [
        Path(os.environ.get("MAGPIE_LIBRARY_SKILLS_DIR", base / ".config" / "magpie" / "library" / "skills")) / "spec",
        base / ".agents" / "skills" / "spec",
        base / ".claude" / "skills" / "spec",
        base / ".codex" / "skills" / "spec",
        base / ".cursor" / "skills" / "spec",
        base / ".gemini" / "skills" / "spec",
        Path(os.environ.get("XDG_CONFIG_HOME", base / ".config")).expanduser() / "opencode" / "skills" / "spec",
        Path(os.environ.get("PI_DIR", base / ".pi")).expanduser() / "agent" / "skills" / "spec",
        base / ".openclaw" / "skills" / "spec",
        Path(os.environ.get("HERMES_HOME", base / ".hermes")).expanduser() / "skills" / "spec",
        base / ".zcode" / "skills" / "spec",
        Path(os.environ.get("DSH_HOME", base / ".dsh")).expanduser() / "skills" / "spec",
        base / ".config" / "devin" / "skills" / "spec",
        base / ".grok" / "skills" / "spec",
    ]
    for root in candidates:
        candidate = root / "hooks" / "spec_hook.py"
        if candidate.is_file():
            return candidate
    return None


def _python_works(launcher: Path) -> bool:
    _, configured = _read_runtime_env(launcher)
    candidates = [configured, shutil.which("python3") or ""]
    if os.name != "nt":
        candidates.extend(["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"])
    candidates.append(shutil.which("python") or "")
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen or not Path(candidate).is_file():
            continue
        seen.add(candidate)
        try:
            probe = subprocess.run(
                [candidate, "-c", "import sys; raise SystemExit(0 if sys.version_info[0] >= 3 else 1)"],
                capture_output=True,
                timeout=5,
                check=False,
            )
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
        if isinstance(item.get("hooks"), list):
            commands.extend(_extract_json_commands(item["hooks"]))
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
    if not text:
        return True
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


def _smoke_json_command(command: str) -> bool:
    try:
        kwargs = {"executable": "/bin/sh"} if os.name != "nt" else {}
        with tempfile.TemporaryDirectory(prefix="spec-smoke-") as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / ".spec").mkdir()
            proc = subprocess.run(
                command,
                shell=True,
                input=json.dumps({"cwd": str(root)}) + "\n",
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                **kwargs,
            )
            return _smoke_valid_output(proc)
    except (OSError, subprocess.SubprocessError):
        return False


def _smoke_shim(executable: str, dispatcher: str, host: str, event: str) -> bool:
    try:
        with tempfile.TemporaryDirectory(prefix="spec-smoke-") as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / ".spec").mkdir()
            proc = subprocess.run(
                [executable, dispatcher, "--host", host, event],
                input=json.dumps({"cwd": str(root)}) + "\n",
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            return _smoke_valid_output(proc)
    except (OSError, subprocess.SubprocessError):
        return False


def inspect_host(host: str, home: Path | None = None) -> dict:
    """Verify hook wiring, launcher existence, runtime/Python reachability, and live execution."""
    target = target_config(host, home) if host in HOSTS else Path("")
    issues: list[str] = []
    expected_stable = stable_launcher_path(home)
    result = {
        "host": host,
        "wired": False,
        "healthy": False,
        "launcher_exists": False,
        "runtime_ok": False,
        "python_ok": False,
        "smoke_ok": False,
        "stale": False,
        "issues": issues,
        "config": str(target),
    }
    if host not in HOSTS or not capabilities(host):
        issues.append("host has no hook capability")
        return result
    if not target.is_file():
        issues.append("hook config missing")
        return result
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        issues.append(f"unreadable hook config: {exc}")
        return result

    if host in SHIM_HOSTS:
        if "spec-harness" not in text:
            issues.append("shim missing spec-harness ownership marker")
            return result
        executable, dispatcher = _extract_shim_paths(text)
        if not executable or not dispatcher:
            issues.append("shim missing executable or dispatcher path")
            return result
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
            result["runtime_ok"] = _resolve_runtime_for(launcher, home) is not None
            if not result["runtime_ok"]:
                issues.append("runtime spec_hook.py not found")
            result["python_ok"] = _python_works(launcher)
            if not result["python_ok"]:
                issues.append("working Python 3 not found")
            result["smoke_ok"] = _smoke_shim(executable, dispatcher, host, capabilities(host)[0])
            if not result["smoke_ok"]:
                issues.append("hook smoke probe failed")
        result["healthy"] = (
            result["wired"]
            and result["launcher_exists"]
            and result["runtime_ok"]
            and result["python_ok"]
            and result["smoke_ok"]
            and not result["stale"]
        )
        return result

    try:
        data = json.loads(text)
    except ValueError:
        issues.append("invalid JSON in hook config")
        return result
    hooks = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(hooks, dict):
        issues.append("missing hooks object")
        return result

    event_map = HOSTS[host]["events"]
    expected_events = {event_map[event] for event in capabilities(host)}
    spec_commands: list[str] = []
    missing_events: list[str] = []
    for event in capabilities(host):
        host_event = event_map[event]
        cmds = [
            cmd
            for cmd in _extract_json_commands(hooks.get(host_event))
            if is_spec_hook_command(host, cmd) or any(name in cmd for name in SPEC_LAUNCHER_NAMES)
        ]
        if not cmds:
            missing_events.append(host_event)
        else:
            if len(cmds) > 1:
                result["stale"] = True
                issues.append(f"duplicate Spec hooks on {host_event}")
            spec_commands.extend(cmds)

    for host_event, entries in hooks.items():
        if host_event not in expected_events and any(
            is_spec_hook_command(host, cmd) or any(name in cmd for name in SPEC_LAUNCHER_NAMES)
            for cmd in _extract_json_commands(entries)
        ):
            result["stale"] = True
            issues.append(f"retired Spec hook on {host_event}")

    if missing_events:
        issues.append("missing hook events: " + ", ".join(missing_events))
        return result

    result["wired"] = True
    launchers: list[Path] = []
    unguarded = False
    stale_paths: set[str] = set()
    for cmd in spec_commands:
        launcher = extract_launcher_path(cmd)
        if launcher is None:
            issues.append(f"unparseable Spec hook command: {cmd}")
            continue
        launchers.append(launcher)
        if os.name != "nt" and 'if [ -f "$0" ]' not in cmd:
            result["stale"] = True
            unguarded = True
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

    primary = launchers[0]
    if primary.is_file():
        result["runtime_ok"] = _resolve_runtime_for(primary, home) is not None
        if not result["runtime_ok"]:
            issues.append("runtime spec_hook.py not found")
        result["python_ok"] = _python_works(primary)
        if not result["python_ok"]:
            issues.append("working Python 3 not found")

    result["smoke_ok"] = _smoke_json_command(spec_commands[0])
    if not result["smoke_ok"]:
        issues.append("hook smoke probe failed")

    result["healthy"] = (
        result["wired"]
        and result["launcher_exists"]
        and result["runtime_ok"]
        and result["python_ok"]
        and result["smoke_ok"]
        and not result["stale"]
    )
    return result
