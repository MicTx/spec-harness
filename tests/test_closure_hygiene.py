"""Post-closure hygiene tests for runtime excludes, state/freeze cleanup, and V4 merge/push teardown."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from tests.v3_support import SLUG, cli, git, make_package, repo


def _git_out(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def _bare_remote(tmp_path: Path, repo_root: Path) -> Path:
    remote = tmp_path.parent / f"{tmp_path.name}-remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    subprocess.run(["git", "symbolic-ref", "HEAD", "refs/heads/main"], cwd=remote, check=True)
    git(repo_root, "remote", "add", "origin", str(remote))
    git(repo_root, "push", "-q", "origin", "main")
    return remote


def _start_on_main(tmp_path: Path, *, finish: str = "merge", local_mode: bool = False) -> Path:
    repo(tmp_path)
    git(tmp_path, "checkout", "main")
    git(tmp_path, "branch", "-d", f"spec/{SLUG}")
    _bare_remote(tmp_path, tmp_path)
    if local_mode:
        assert cli(tmp_path, "purge").returncode == 0
    directory = make_package(tmp_path, verify="test -f app.py", expect="green")
    spec = directory / "spec.md"
    text = spec.read_text(encoding="utf-8").split("## Binding")[0].rstrip() + "\n"
    spec.write_text(text.replace("V4 finish: commit", f"V4 finish: {finish}"), encoding="utf-8")
    started = cli(tmp_path, "--slug", SLUG, "plan-go")
    assert started.returncode == 0, started.stderr
    worktree = Path(json.loads(started.stdout)["worktree"])
    assert cli(worktree, "verify", "task-value").returncode == 0
    return worktree


def test_standard_closure_drops_state_json_and_standard_freeze_sentinel(tmp_path):
    repo(tmp_path)
    directory = make_package(tmp_path, verify="test -f app.py", expect="green")
    assert cli(tmp_path, "plan-go").returncode == 0
    freeze = tmp_path / ".git" / "spec-freezes" / SLUG
    assert freeze.is_file()
    (directory / "state.json").write_text('{"pending": ["stale clue"]}\n', encoding="utf-8")
    assert cli(tmp_path, "verify", "task-value").returncode == 0

    result = cli(tmp_path, "check")
    assert result.returncode == 0, result.stdout + result.stderr
    archive = tmp_path / ".spec" / "specs" / "archive" / SLUG
    assert archive.is_dir()
    assert not (archive / "state.json").exists()
    assert not freeze.exists()
    assert not freeze.parent.exists()
    assert _git_out(tmp_path, "status", "--porcelain") == ""


def test_quick_closure_drops_state_json_prunes_active_exclude_and_keeps_receipt(tmp_path):
    repo(tmp_path)
    git(tmp_path, "checkout", "main")
    slug = "2026-11-30_quick-hygiene"
    started = cli(
        tmp_path,
        "--slug",
        slug,
        "quick",
        "Fix the fixture",
        "--path",
        "app.py",
        "--verify",
        "grep -qx 'VALUE = 1' app.py",
    )
    assert started.returncode == 0, started.stderr
    active = tmp_path / ".spec" / "specs" / slug
    (active / "state.json").write_text('{"pending": ["temp"]}\n', encoding="utf-8")
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    finished = cli(tmp_path, "check")
    assert finished.returncode == 0, finished.stdout + finished.stderr
    archive = tmp_path / ".spec" / "specs" / "archive" / slug
    assert not (archive / "state.json").exists()
    assert (tmp_path / ".git" / "spec-freezes" / slug).is_file()
    exclude_lines = (tmp_path / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert f"/.spec/specs/{slug}/" not in exclude_lines
    assert f"/.spec/specs/archive/{slug}/" in exclude_lines
    assert json.loads(cli(tmp_path, "next").stdout)["state"] == "delivered"


def test_v4_merge_cleans_linked_worktree_prunes_metadata_and_deletes_local_branch(tmp_path):
    worktree = _start_on_main(tmp_path, finish="merge")

    result = cli(worktree, "check")
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["finish"] == "merge"
    assert payload["push"]["merged"] is True
    assert payload["push"]["pushed"] is False
    assert not worktree.exists()
    assert not (tmp_path / ".spec" / "worktrees").exists()
    assert _git_out(tmp_path, "branch", "--list", f"spec/{SLUG}") == ""
    assert (
        len(
            [
                line
                for line in _git_out(tmp_path, "worktree", "list", "--porcelain").splitlines()
                if line.startswith("worktree ")
            ]
        )
        == 1
    )
    assert _git_out(tmp_path, "status", "--porcelain") == ""


def test_v4_merge_preserves_locked_worktree_and_reports_warning(tmp_path):
    worktree = _start_on_main(tmp_path, finish="merge")
    git(tmp_path, "worktree", "lock", str(worktree))

    result = cli(worktree, "check")
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["push"]["merged"] is True
    assert payload["push"]["warnings"]
    assert worktree.is_dir()
    assert f"spec/{SLUG}" in _git_out(tmp_path, "branch", "--list", f"spec/{SLUG}")


def test_v4_merge_in_local_mode_syncs_archive_records_handoff_and_cleans_worktree(tmp_path):
    worktree = _start_on_main(tmp_path, finish="merge", local_mode=True)

    result = cli(worktree, "check")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not worktree.exists()
    assert _git_out(tmp_path, "branch", "--list", f"spec/{SLUG}") == ""
    archive = tmp_path / ".spec" / "specs" / "archive" / SLUG
    assert (archive / "spec.md").is_file()
    rows = [json.loads(line) for line in (archive / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(row.get("kind") == "handoff" and row.get("finish") == "merge" for row in rows)
    assert _git_out(tmp_path, "status", "--porcelain") == ""
