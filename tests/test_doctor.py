"""Deep hook verification and self-healing tests for scripts/doctor.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "hooks"))

import doctor  # noqa: E402
import install_hooks  # noqa: E402
from adapters import stable_launcher_path  # noqa: E402


def test_doctor_flags_dead_codex_hook_path_instead_of_false_green(tmp_path):
    codex_cfg = tmp_path / ".codex" / "hooks.json"
    codex_cfg.parent.mkdir(parents=True)
    dead = str(tmp_path / ".codex" / "skills" / "spec" / "hooks" / "spec-hook.sh")
    events = {
        "SessionStart": ("*", f"sh {dead} --host codex start"),
        "UserPromptSubmit": ("*", f"sh {dead} --host codex prompt"),
        "PreToolUse": ("Bash", f"sh {dead} --host codex pre_tool"),
        "Stop": ("*", f"sh {dead} --host codex stop"),
    }
    codex_cfg.write_text(
        json.dumps(
            {
                "hooks": {
                    name: [{"matcher": matcher, "hooks": [{"type": "command", "command": cmd}]}]
                    for name, (matcher, cmd) in events.items()
                }
            }
        ),
        encoding="utf-8",
    )

    before = doctor.check(tmp_path, ["codex"], fix=False, home=tmp_path)
    assert before["passed"] is False
    info = before["hosts"][0]
    assert info["wired"] is True
    assert info["launcher_exists"] is False
    assert info["smoke_ok"] is False
    assert info["healthy"] is False

    after = doctor.check(tmp_path, ["codex"], fix=True, home=tmp_path)
    assert after["passed"] is True
    fixed = after["hosts"][0]
    assert fixed["healthy"] is True
    assert fixed["launcher_exists"] is True
    assert fixed["runtime_ok"] is True
    assert fixed["python_ok"] is True
    assert fixed["smoke_ok"] is True
    assert fixed["stale"] is False


def test_doctor_flags_and_repairs_retired_event_and_broken_shim(tmp_path):
    install_hooks.install_session_hooks("claude", home=tmp_path)
    claude_cfg = tmp_path / ".claude" / "settings.json"
    data = json.loads(claude_cfg.read_text(encoding="utf-8"))
    data["hooks"]["PostToolUse"] = [
        {"matcher": "*", "hooks": [{"type": "command", "command": "python3 /old/spec_hook.py --host claude post_edit"}]}
    ]
    claude_cfg.write_text(json.dumps(data), encoding="utf-8")

    report = doctor.check(tmp_path, ["claude"], fix=False, home=tmp_path)
    assert report["passed"] is False
    assert report["hosts"][0]["stale"] is True

    repaired = doctor.check(tmp_path, ["claude"], fix=True, home=tmp_path)
    assert repaired["passed"] is True
    assert "PostToolUse" not in json.loads(claude_cfg.read_text(encoding="utf-8"))["hooks"]

    # Broken shim (pointing to missing path)
    shim = install_hooks.install_session_hooks("opencode", home=tmp_path)
    assert shim is not None
    shim.write_text(
        shim.read_text(encoding="utf-8").replace(str(stable_launcher_path(tmp_path)), str(tmp_path / "missing.sh")),
        encoding="utf-8",
    )
    broken = doctor.check(tmp_path, ["opencode"], fix=False, home=tmp_path)
    assert broken["passed"] is False
    assert broken["hosts"][0]["launcher_exists"] is False

    fixed = doctor.check(tmp_path, ["opencode"], fix=True, home=tmp_path)
    assert fixed["passed"] is True
    assert fixed["hosts"][0]["healthy"] is True


def test_doctor_detect_hosts_limits_default_scope_to_present_hosts(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda _name: None)
    # Empty home falls back to all 12 hook-capable hosts.
    assert len(doctor.detect_hosts(home=tmp_path)) == 12

    # Once codex dir exists, only codex is detected by default.
    (tmp_path / ".codex").mkdir()
    assert doctor.detect_hosts(home=tmp_path) == ["codex"]
