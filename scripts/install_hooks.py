"""Idempotently install or uninstall Spec-owned session hook entries with backups."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
if str(HOOKS) not in sys.path:
    sys.path.insert(0, str(HOOKS))
from adapters import HOSTS, capabilities, config_path, hook_command, render_config  # noqa: E402,F401
from hook_health import (  # noqa: E402
    OWNERSHIP_KEY,
    atomic_write,
    merge_hook_config,
    ownership_target,
    rendered_commands,
    resolve_python_bin,
    strip_spec_hooks,
    target_config,
)
from hook_health import sync_stable_launcher as _sync_launcher  # noqa: E402

SHIM_SOURCES = {
    "opencode": HOOKS / "shims" / "opencode.ts",
    "pi": HOOKS / "shims" / "pi.ts",
    "openclaw": HOOKS / "shims" / "openclaw.ts",
    "hermes": HOOKS / "shims" / "hermes" / "__init__.py",
}


def sync_stable_launcher(installed_root: Path, home: Path | None = None, python_bin: str | None = None) -> Path:
    return _sync_launcher(installed_root, hooks_dir=HOOKS, home=home, python_bin=python_bin)


def _backup_config(target: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    backup = target.with_name(f"{target.name}.spec-backup-{stamp}")
    sequence = 1
    while backup.exists():
        backup = target.with_name(f"{target.name}.spec-backup-{stamp}-{sequence}")
        sequence += 1
    shutil.copy2(target, backup)
    return backup


def _install_shim(host: str, target: Path, launcher: Path, python_bin: str | None = None) -> None:
    source = SHIM_SOURCES[host]
    if target.exists() and "spec-harness" not in target.read_text(encoding="utf-8"):
        raise ValueError(f"refusing to overwrite non-Spec shim: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    executable, dispatcher = hook_command(launcher, python_bin=python_bin)
    rendered = source.read_text(encoding="utf-8")
    for placeholder, value in (("__SPEC_DISPATCHER__", str(dispatcher)), ("__SPEC_EXECUTABLE__", executable)):
        encoded = json.dumps(value, ensure_ascii=True)
        rendered = rendered.replace(f'"{placeholder}"', encoded).replace(placeholder, encoded)
    atomic_write(target, rendered)


def install_session_hooks(
    host: str,
    home: Path | None = None,
    installed_root: Path | None = None,
    python_bin: str | None = None,
) -> Path | None:
    if host not in HOSTS or not capabilities(host):
        return None
    target = target_config(host, home)
    hook_root = installed_root.resolve() if installed_root is not None else Path(__file__).resolve().parent.parent
    resolved_python = resolve_python_bin(python_bin)
    launcher = sync_stable_launcher(hook_root, home=home, python_bin=resolved_python)
    if host in SHIM_SOURCES:
        _install_shim(host, target, launcher, python_bin=resolved_python)
        return target
    rendered = render_config(host, launcher, python_bin=resolved_python)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        _backup_config(target)
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            raise ValueError(f"host config must be a JSON object: {target}")
        data = merge_hook_config(host, data, rendered, target)
    else:
        data = merge_hook_config(host, {}, rendered, target)
    sidecar = ownership_target(host, target)
    if sidecar != target:
        record = {OWNERSHIP_KEY: {"commands": list(rendered_commands(rendered).values())}}
        atomic_write(sidecar, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    atomic_write(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return target


def uninstall_session_hooks(host: str, home: Path | None = None) -> Path | None:
    if host not in HOSTS or not capabilities(host):
        return None
    target = target_config(host, home)
    sidecar = ownership_target(host, target)
    if host in SHIM_SOURCES:
        if not target.exists():
            return None
        if "spec-harness" not in target.read_text(encoding="utf-8"):
            raise ValueError(f"refusing to remove non-Spec shim: {target}")
        target.unlink()
        return target
    if not target.exists():
        if sidecar != target and sidecar.exists() and not sidecar.is_symlink():
            sidecar.unlink()
        return None
    _backup_config(target)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"host config is not valid JSON: {target}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"host config must be a JSON object: {target}")
    cleaned = strip_spec_hooks(host, data, target)
    if not cleaned.get("hooks") and "hooks" in data:
        cleaned.pop("hooks", None)
    if sidecar != target and sidecar.exists() and not sidecar.is_symlink():
        sidecar.unlink()
    atomic_write(target, json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", action="append", required=True)
    parser.add_argument("--installed-root", type=Path)
    parser.add_argument("--python-bin")
    parser.add_argument("--uninstall", action="store_true")
    args = parser.parse_args(argv)
    try:
        for host in args.host:
            target = (
                uninstall_session_hooks(host)
                if args.uninstall
                else install_session_hooks(host, installed_root=args.installed_root, python_bin=args.python_bin)
            )
            if target:
                print(f"{'uninstalled' if args.uninstall else 'installed'}: {target}")
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
