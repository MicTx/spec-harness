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
    runner_xdg = tmp_path / "runner-xdg"
    (runner_xdg / "opencode").mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(runner_xdg))
    isolated_home = tmp_path / "isolated-home"
    isolated_home.mkdir()
    # Explicit home must ignore ambient XDG_CONFIG_HOME and fall back to all 12 hook-capable hosts.
    assert len(doctor.detect_hosts(home=isolated_home)) == 12

    # Once codex dir exists, only codex is detected by default.
    (isolated_home / ".codex").mkdir()
    assert doctor.detect_hosts(home=isolated_home) == ["codex"]


def test_doctor_hygiene_audits_and_safely_fixes_repo_leftovers(tmp_path):
    import shutil
    import subprocess

    from tests.v3_support import git, repo

    repo(tmp_path)
    git(tmp_path, "checkout", "main")
    gitignore_before = (tmp_path / ".gitignore").read_bytes()

    # Create a Spec repo layout with all 5 hygiene issues.
    (tmp_path / ".spec" / "specs" / "2026-11-30_live").mkdir(parents=True)
    quick_archive = tmp_path / ".spec" / "specs" / "archive" / "2026-11-30_quick-keep"
    quick_archive.mkdir(parents=True)
    (quick_archive / "spec.md").write_text(
        "# Quick\n<!-- spec-format: 3 -->\n## Goal\n- kind: quick\n", encoding="utf-8"
    )

    # 1. Missing runtime ignores + 2. Stale quick-active exclude (and one live exclude to keep).
    exclude = tmp_path / ".git" / "info" / "exclude"
    exclude.write_text("/.spec/specs/2026-11-30_quick-old/\n/.spec/specs/2026-11-30_live/\n", encoding="utf-8")

    # 3. Clean unlocked merged worktree (simulating external PR merge of V4=commit branch).
    merged_wt = tmp_path / ".spec" / "worktrees" / "2026-11-30_merged"
    git(tmp_path, "worktree", "add", str(merged_wt), "-b", "spec/2026-11-30_merged")
    (merged_wt / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    git(merged_wt, "add", "app.py")
    git(merged_wt, "commit", "-qm", "deliver feature")
    git(tmp_path, "merge", "--no-ff", "-qm", "Merge PR", "spec/2026-11-30_merged")

    # 4. Prunable worktree (directory deleted manually).
    ghost_wt = tmp_path / ".spec" / "worktrees" / "2026-11-30_ghost"
    git(tmp_path, "worktree", "add", str(ghost_wt), "-b", "spec/2026-11-30_ghost")
    shutil.rmtree(ghost_wt)

    # 5. Orphan standard freeze sentinel + quick archive receipt to preserve.
    freezes = tmp_path / ".git" / "spec-freezes"
    freezes.mkdir(parents=True)
    orphan_freeze = freezes / "2026-11-30_old-std"
    orphan_freeze.write_text("deadbeef\n", encoding="utf-8")
    quick_freeze = freezes / "2026-11-30_quick-keep"
    quick_freeze.write_text("aaa\nbbb\n", encoding="utf-8")

    report = doctor.check(tmp_path, [], fix=False)
    assert report["passed"] is False
    h = report["hygiene"]
    assert h["applicable"] is True and h["clean"] is False
    assert "/.spec/worktrees/" in h["missing_runtime_ignores"]
    assert "/.spec/specs/*/state.json" in h["missing_runtime_ignores"]
    assert h["stale_quick_excludes"] == ["/.spec/specs/2026-11-30_quick-old/"]
    assert len(h["prunable_worktrees"]) == 1
    assert [Path(p).resolve() for p in h["stale_worktrees"]] == [merged_wt.resolve()]
    assert h["stale_freezes"] == ["2026-11-30_old-std"]

    fixed = doctor.check(tmp_path, [], fix=True)
    assert fixed["passed"] is True
    assert fixed["hygiene"]["clean"] is True
    assert (tmp_path / ".gitignore").read_bytes() == gitignore_before
    excl_lines = exclude.read_text(encoding="utf-8").splitlines()
    assert "/.spec/specs/2026-11-30_quick-old/" not in excl_lines
    assert "/.spec/specs/2026-11-30_live/" in excl_lines
    assert "/.spec/worktrees/" in excl_lines
    assert not merged_wt.exists()
    assert not orphan_freeze.exists()
    assert quick_freeze.is_file()
    branches = subprocess.run(
        ["git", "-C", str(tmp_path), "branch", "--list", "spec/2026-11-30_merged"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert branches == ""


def test_doctor_hygiene_preserves_dirty_unmerged_and_locked_worktrees(tmp_path):
    import local_evidence

    from tests.v3_support import git, repo

    repo(tmp_path)
    git(tmp_path, "checkout", "main")
    local_evidence.ensure_runtime_ignores(tmp_path)

    dirty_wt = tmp_path / ".spec" / "worktrees" / "2026-11-30_dirty"
    git(tmp_path, "worktree", "add", str(dirty_wt), "-b", "spec/2026-11-30_dirty")
    (dirty_wt / "user-notes.txt").write_text("keep\n", encoding="utf-8")

    locked_wt = tmp_path / ".spec" / "worktrees" / "2026-11-30_locked"
    git(tmp_path, "worktree", "add", str(locked_wt), "-b", "spec/2026-11-30_locked")
    git(tmp_path, "worktree", "lock", str(locked_wt))

    unmerged_wt = tmp_path / ".spec" / "worktrees" / "2026-11-30_unmerged"
    git(tmp_path, "worktree", "add", str(unmerged_wt), "-b", "spec/2026-11-30_unmerged")
    (unmerged_wt / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
    git(unmerged_wt, "add", "app.py")
    git(unmerged_wt, "commit", "-qm", "unmerged work")

    result = doctor.check(tmp_path, [], fix=True)
    assert result["passed"] is True
    assert result["hygiene"]["stale_worktrees"] == []
    assert dirty_wt.is_dir() and (dirty_wt / "user-notes.txt").is_file()
    assert locked_wt.is_dir()
    assert unmerged_wt.is_dir()
