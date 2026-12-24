"""Prepare and deliver branches without a bound standard package."""

from __future__ import annotations

import json
import shutil

import gitx
import pytest
from ledger import _freeze_path, archive_digest, worktree_receipt
from pkg_parse import package_dir

from tests.test_closure_hygiene import _bare_remote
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
    result = cli(tmp_path, "push", "--prepared")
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
    result = cli(linked, "push", "--prepared")
    assert result.returncode != 0
    assert "exists only in the primary worktree" in result.stderr


@pytest.mark.parametrize("external", [False, True])
def test_prepared_push_checks_changes_then_publishes_merges_and_deletes(tmp_path, external):
    repo(tmp_path)
    remote = _bare_remote(tmp_path, tmp_path)
    main_before, branch = gitx.head(remote), gitx.branch(tmp_path)
    git(tmp_path, "checkout", "main")
    worktree = tmp_path.parent / f"{tmp_path.name}-host" if external else tmp_path / ".spec" / "worktrees" / SLUG
    git(tmp_path, "worktree", "add", str(worktree), branch)
    with (tmp_path / ".git/info/exclude").open("a") as excludes:
        excludes.write("\n.DS_Store\n")
    (worktree / ".DS_Store").write_bytes(b"Finder metadata")
    doc, reject = worktree / "README.md", worktree / "fix.rej"
    doc.write_text("See [the app](missing.md).\n")
    reject.write_text("leftover patch\n")
    git(worktree, "add", "README.md", "fix.rej")
    git(worktree, "commit", "-qm", "unchecked notes")

    assert _ok(cli(worktree, "push"))["state"] == "unpackaged"
    blocked = cli(worktree, "push", "--prepared")
    assert blocked.returncode and "cleanup required: fix.rej" in blocked.stderr
    assert "broken local link in README.md: missing.md" in blocked.stderr
    assert gitx.head(remote) == main_before
    assert gitx.stdout(remote, "branch", "--list", branch) == ""

    reject.unlink()
    updated = "The fixture value is configured in [the app](app.py)."
    doc.write_text(updated + "\n")
    git(worktree, "add", "-u")
    git(worktree, "commit", "--amend", "-qm", "document the fixture")
    source = gitx.head(worktree)
    hook = remote / "hooks" / "update"
    hook.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> updates\n')
    hook.chmod(0o755)

    result = _ok(cli(worktree, "push", "--prepared"))
    assert result["state"] == "delivered" and result["merged"] and result["pushed"]
    assert (remote / "updates").read_text().splitlines() == [
        f"refs/heads/{branch}",
        "refs/heads/main",
        f"refs/heads/{branch}",
    ]
    assert gitx.head(remote) == result["head"] == gitx.head(tmp_path)
    assert gitx.stdout(remote, "rev-parse", "main^2") == source
    assert gitx.stdout(remote, "show", "main:README.md") == updated
    assert not worktree.exists()
    assert gitx.stdout(remote, "branch", "--list", branch) == gitx.stdout(tmp_path, "branch", "--list", branch) == ""


@pytest.mark.parametrize("local_mode", [False, True])
def test_prepared_push_saves_all_quick_archives_and_receipts_before_cleanup(tmp_path, local_mode):
    repo(tmp_path)
    remote = _bare_remote(tmp_path, tmp_path)
    branch = gitx.branch(tmp_path)
    git(tmp_path, "checkout", "main")
    if local_mode:
        _ok(cli(tmp_path, "purge"))
    worktree = tmp_path.parent / f"{tmp_path.name}-host" if local_mode else tmp_path / ".spec" / "worktrees" / SLUG
    git(tmp_path, "worktree", "add", str(worktree), branch)
    archive_path = tmp_path / ".spec" / "specs" / "archive"
    receipts = {}
    for index, slug in enumerate(("2026-11-11_fix-value", "2026-11-12_quick-value"), start=1):
        _quick(worktree, slug, str(index))
        git(worktree, "add", "app.py")
        git(worktree, "commit", "-qm", f"update the value to {index}")
        receipts[slug] = _freeze_path(package_dir(worktree, slug)).read_bytes()
        assert not (archive_path / slug).exists()

    result = _ok(cli(worktree, "push", "--prepared"))

    assert result["pushed"] and result["head"] == gitx.head(remote)
    assert result["worktrees"] == [{"path": str(worktree), "removed": True}]
    assert not worktree.exists()
    assert gitx.stdout(tmp_path, "branch", "--list", branch) == ""
    assert gitx.stdout(tmp_path, "status", "--porcelain") == ""
    for slug, receipt in receipts.items():
        assert _freeze_path(package_dir(tmp_path, slug)).read_bytes() == receipt
        assert archive_digest(archive_path / slug) == worktree_receipt(tmp_path, slug)


def test_prepared_push_retries_after_quick_archive_conflict(tmp_path):
    repo(tmp_path)
    remote = _bare_remote(tmp_path, tmp_path)
    branch = gitx.branch(tmp_path)
    git(tmp_path, "checkout", "main")
    _ok(cli(tmp_path, "purge"))
    worktree = tmp_path.parent / f"{tmp_path.name}-host"
    git(tmp_path, "worktree", "add", str(worktree), branch)
    slug = "2026-11-11_quick-value"
    _quick(worktree, slug, "1")
    git(worktree, "commit", "-qam", "update the value")
    source = worktree / ".spec" / "specs" / "archive" / slug
    saved = tmp_path / source.relative_to(worktree)
    shutil.copytree(source, saved)
    summary = saved / "completion-summary.md"
    summary.write_text("existing archive\n")

    result = _ok(cli(worktree, "push", "--prepared"))

    assert result["pushed"] and result["head"] == gitx.head(remote)
    assert "already exists" in result["warnings"][0]
    assert worktree.exists() and gitx.branch(worktree) == branch
    assert summary.read_text() == "existing archive\n"
    summary.write_bytes((source / summary.name).read_bytes())

    retried = _ok(cli(worktree, "push", "--prepared"))

    assert retried["head"] == result["head"]
    assert not worktree.exists()
    assert gitx.stdout(tmp_path, "branch", "--list", branch) == ""
    assert worktree_receipt(tmp_path, slug) == archive_digest(saved)


def test_prepared_push_preserves_ignored_user_data_in_external_worktree(tmp_path):
    repo(tmp_path)
    remote = _bare_remote(tmp_path, tmp_path)
    branch = gitx.branch(tmp_path)
    git(tmp_path, "checkout", "main")
    worktree = tmp_path.parent / f"{tmp_path.name}-host"
    git(tmp_path, "worktree", "add", str(worktree), branch)
    with (tmp_path / ".git/info/exclude").open("a") as excludes:
        excludes.write("\n.env\n")
    local_file = worktree / ".env"
    local_file.write_text("LOCAL_FIXTURE=yes\n")
    (worktree / "app.py").write_text("VALUE = 1\n")
    git(worktree, "commit", "-qam", "update the value")

    result = _ok(cli(worktree, "push", "--prepared"))

    assert result["pushed"] and result["head"] == gitx.head(remote)
    assert "ignored local file: .env" in result["warnings"][0]
    assert gitx.branch(worktree) == branch
    assert local_file.read_text() == "LOCAL_FIXTURE=yes\n"

    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\ncat >> review-receive.log\n")
    hook.chmod(0o755)
    retried = _ok(cli(worktree, "push", "--prepared"))
    assert retried["head"] == result["head"]
    assert not (remote / "review-receive.log").exists()
    assert local_file.read_text() == "LOCAL_FIXTURE=yes\n"


def test_prepared_push_on_default_branch_preserves_it(tmp_path):
    _unpackaged_repo(tmp_path)
    remote = _bare_remote(tmp_path, tmp_path)
    git(tmp_path, "checkout", "main")
    _quick(tmp_path, "2026-11-11_quick-value", "1")
    (tmp_path / "README.md").write_text("The fixture uses value 1.\n")
    git(tmp_path, "add", "app.py", "README.md")
    git(tmp_path, "commit", "-qm", "deliver the quick change and its docs")
    source = gitx.head(tmp_path)

    result = _ok(cli(tmp_path, "push", "--prepared"))
    assert result["pushed"] and not result["merged"]
    assert gitx.branch(tmp_path) == gitx.branch(remote) == "main"
    assert gitx.head(remote) == source


@pytest.mark.parametrize("keep_worktree", [False, True])
def test_prepared_default_push_reclaims_only_proven_history(tmp_path, keep_worktree):
    _unpackaged_repo(tmp_path)
    remote = _bare_remote(tmp_path, tmp_path)
    started_package(tmp_path)
    _ok(cli(tmp_path, "verify", "task-value"))
    _ok(cli(tmp_path, "check"))
    branch, tip = gitx.branch(tmp_path), gitx.head(tmp_path)
    git(tmp_path, "checkout", "main")
    git(tmp_path, "merge", "--no-ff", "-m", "integrate fixture", branch)
    unrelated = "spec/2026-11-10_missing-proof"
    git(tmp_path, "branch", unrelated, tip)
    path = tmp_path / ".spec" / "worktrees" / SLUG
    if keep_worktree:
        git(tmp_path, "worktree", "add", str(path), branch)
        git(tmp_path, "worktree", "lock", str(path))

    result = _ok(cli(tmp_path, "push", "--prepared"))
    assert result["head"] == gitx.head(remote)
    assert gitx.stdout(tmp_path, "branch", "--list", unrelated)
    assert bool(gitx.stdout(tmp_path, "branch", "--list", branch)) == keep_worktree
    assert path.exists() == keep_worktree


@pytest.mark.parametrize("reject", ["main", "delete"])
def test_prepared_push_keeps_branch_when_remote_rejects_later_step(tmp_path, reject):
    _unpackaged_repo(tmp_path)
    remote = _bare_remote(tmp_path, tmp_path)
    main_before, branch = gitx.head(remote), gitx.branch(tmp_path)
    (tmp_path / "app.py").write_text("VALUE = 1\n")
    git(tmp_path, "commit", "-qam", "update the fixture")
    source = gitx.head(tmp_path)
    hook = remote / "hooks" / "update"
    if reject == "main":
        hook.write_text('#!/bin/sh\n[ "$1" != refs/heads/main ]\n')
        hook.chmod(0o755)
    else:
        git(remote, "config", "receive.denyDeletes", "true")

    result = cli(tmp_path, "push", "--prepared")
    assert result.returncode
    assert gitx.branch(tmp_path) == branch
    assert gitx.head(tmp_path) == gitx.stdout(remote, "rev-parse", branch) == source
    if reject == "main":
        assert gitx.head(remote) == main_before
        hook.unlink()
    else:
        assert "could not delete remote" in result.stderr
        assert gitx.stdout(remote, "rev-parse", "main^2") == source
        git(remote, "config", "--unset", "receive.denyDeletes")

    local_merge = gitx.stdout(tmp_path, "rev-parse", "main")
    retried = _ok(cli(tmp_path, "push", "--prepared"))
    assert retried["head"] == gitx.head(remote) == local_merge
    assert gitx.stdout(remote, "branch", "--list", branch) == gitx.stdout(tmp_path, "branch", "--list", branch) == ""


def test_prepared_push_preserves_remote_ref_changed_after_merge(tmp_path):
    _unpackaged_repo(tmp_path)
    remote = _bare_remote(tmp_path, tmp_path)
    branch = gitx.branch(tmp_path)
    (tmp_path / "app.py").write_text("VALUE = 1\n")
    git(tmp_path, "commit", "-qam", "update the fixture")
    source = gitx.head(tmp_path)
    hook = remote / "hooks" / "post-receive"
    hook.write_text(
        "#!/bin/sh\nwhile read -r old new ref; do\n"
        f'  if [ "$ref" = refs/heads/main ]; then git update-ref refs/heads/{branch} "$new"; fi\n'
        "done\n"
    )
    hook.chmod(0o755)

    result = cli(tmp_path, "push", "--prepared")
    assert result.returncode and "could not delete remote" in result.stderr
    assert gitx.branch(tmp_path) == branch and gitx.head(tmp_path) == source
    assert gitx.stdout(remote, "rev-parse", branch) == gitx.head(remote)
    assert gitx.stdout(remote, "rev-parse", "main^2") == source
