"""Environment, host session-hook and legacy Git-hook health checks."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

import gitx
import install_hooks

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
if str(HOOKS) not in sys.path:
    sys.path.insert(0, str(HOOKS))
from adapters import HOSTS, capabilities  # noqa: E402
from hook_health import detect_hosts as _detect_hosts  # noqa: E402
from hook_health import inspect_host  # noqa: E402


def detect_hosts(home: Path | None = None) -> list[str]:
    return _detect_hosts(home=home, which=shutil.which)


def check(root: Path, hosts: list[str], fix: bool = False, home: Path | None = None) -> dict:
    checks = []
    for host in hosts:
        info = inspect_host(host, home=home)
        if fix and not info["healthy"] and host in HOSTS and capabilities(host):
            install_hooks.install_session_hooks(host, home=home)
            info = inspect_host(host, home=home)
        checks.append(info)
    active_v2 = [
        path.parent.name
        for path in (root / ".spec" / "specs").glob("*/spec.md")
        if "spec-format: 3" not in path.read_text(encoding="utf-8")
    ]
    retired = gitx.legacy_git_hooks(root, retire=True) if fix else []
    legacy = gitx.legacy_git_hooks(root)
    return {
        "passed": all(item["healthy"] for item in checks) and not active_v2 and not legacy,
        "hosts": checks,
        "non_v3_active": active_v2,
        "legacy_git_hooks": legacy,
        "retired_git_hooks": retired,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument("--host", action="append", default=[])
    parser.add_argument("--fix", action="store_true")
    args = parser.parse_args(argv)
    result = check(Path(args.root).resolve(), args.host or detect_hosts(), args.fix)
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
