"""`spec.py push` hands off unpackaged work instead of failing when no archive binds."""

from __future__ import annotations

import json

from tests.v3_support import SLUG, cli, git, repo, started_package


def _unpackaged_repo(root) -> None:
    repo(root)
    (root / ".spec" / "specs").mkdir(parents=True, exist_ok=True)


def _ok(result):
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _quick(root, slug: str, value: str) -> None:
    path, verify = f"VALUE = {value}", f"grep -qx 'VALUE = {value}' app.py"
    _ok(
        cli(
            root,
            "--slug",
            slug,
            "quick",
            "Fix the fixture",
            "--done",
            "VALUE is corrected",
            "--path",
            "app.py",
            "--verify",
            verify,
        )
    )
    (root / "app.py").write_text(f"{path}\n", encoding="utf-8")
    assert _ok(cli(root, "check"))["finish"] == "worktree"


def test_push_without_package_reports_dirty_paths(tmp_path):
    _unpackaged_repo(tmp_path)
    (tmp_path / "app.py").write_text("VALUE = 9\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("scratch\n", encoding="utf-8")
    card = _ok(cli(tmp_path, "push"))
    assert card["state"] == "unpackaged"
    assert card["slug"] == f"spec/{SLUG}"
    assert set(card["files"]) == {"app.py", "notes.txt"}
    assert "commit" in card["next"] and "push" in card["next"]


def test_push_without_package_ignores_spec_state(tmp_path):
    _unpackaged_repo(tmp_path)
    (tmp_path / ".spec" / "cache").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".spec" / "cache" / "state.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / ".spec" / "notes.txt").write_text("local\n", encoding="utf-8")
    card = _ok(cli(tmp_path, "push"))
    assert card["state"] == "unpackaged" and card["files"] == []


def test_push_treats_quick_archive_as_unpackaged(tmp_path):
    _unpackaged_repo(tmp_path)
    _quick(tmp_path, "2026-11-11_quick-one", "1")
    card = _ok(cli(tmp_path, "push"))
    assert card["state"] == "unpackaged" and card["files"] == ["app.py"]


def test_push_treats_multiple_quick_archives_as_unpackaged(tmp_path):
    _unpackaged_repo(tmp_path)
    for index, value in ((1, "1"), (2, "2")):
        _quick(tmp_path, f"2026-11-11_quick-{index}", value)
        git(tmp_path, "add", "app.py")
        git(tmp_path, "commit", "-qm", f"quick fix {index}")
    (tmp_path / "notes.txt").write_text("dirty\n", encoding="utf-8")
    card = _ok(cli(tmp_path, "push"))
    assert card["state"] == "unpackaged" and card["files"] == ["notes.txt"]


def test_push_keeps_error_when_active_package_binds_branch(tmp_path):
    _unpackaged_repo(tmp_path)
    started_package(tmp_path)
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    result = cli(tmp_path, "push")
    assert result.returncode != 0
    assert "no archived package binds the current branch" in result.stderr


def test_push_keeps_error_when_local_archive_lives_only_in_primary(tmp_path):
    primary, linked = tmp_path / "primary", tmp_path / "linked"
    primary.mkdir()
    repo(primary)
    git(primary, "checkout", "-q", "main")
    (primary / ".gitignore").write_text("/.spec/specs/\n", encoding="utf-8")
    git(primary, "add", ".gitignore")
    git(primary, "commit", "-qm", "local evidence")
    git(primary, "worktree", "add", "-q", "-b", "spec/feature", str(linked))
    archive = primary / ".spec" / "specs" / "archive" / SLUG
    archive.mkdir(parents=True)
    (archive / "spec.md").write_text(
        "# Local\n<!-- spec-format: 3 -->\n## Binding\n- branch: `spec/feature`\n", encoding="utf-8"
    )
    (linked / ".spec" / "specs").mkdir(parents=True)
    result = cli(linked, "push")
    assert result.returncode != 0
    assert "exists only in the primary worktree" in result.stderr
