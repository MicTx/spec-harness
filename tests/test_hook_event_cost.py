"""Count actual Git calls and check what the event read from each worktree."""

import subprocess
import sys

import pytest

from tests.v3_support import ROOT, SLUG, cli, git, repo, started_package

sys.path.insert(0, str(ROOT / "hooks"))
import gitx  # noqa: E402
import ledger  # noqa: E402
from spec_hook import handle  # noqa: E402


def _linked(root):
    main, work = root / "main", root / "linked tree"
    main.mkdir()
    repo(main)
    git(main, "switch", "main")
    git(main, "worktree", "add", str(work), f"spec/{SLUG}")
    return main, work, started_package(work)


def test_an_active_guard_does_not_scan_archives_or_start_git(tmp_path, monkeypatch):
    repo(tmp_path)
    started_package(tmp_path)
    archive = tmp_path / ".spec/specs/archive"
    archive.mkdir(exist_ok=True)
    original = type(archive).glob

    def track(path, *args, **kwargs):
        assert path != archive
        return original(path, *args, **kwargs)

    monkeypatch.setattr(type(archive), "glob", track)
    monkeypatch.setattr(gitx, "git", lambda *_a, **_kw: pytest.fail("spawned Git"))
    for command in ("git push", "git reset --hard", "git commit -m 'unclosed"):
        assert handle("pre_tool", {"cwd": str(tmp_path), "command": command}).deny


def test_active_event_reads_git_metadata_once_and_stays_live(tmp_path, monkeypatch):
    main, work, directory = _linked(tmp_path)
    custom = main / "custom hooks"
    custom.mkdir()
    legacy = custom / "pre-commit"
    git(main, "config", "core.hooksPath", str(custom))
    legacy.write_bytes(gitx.LEGACY_GIT_HOOK_MARKER)
    calls, original = [], gitx.git

    def trace(root, *args, **kwargs):
        calls.append((root, *args))
        return original(root, *args, **kwargs)

    monkeypatch.setattr(gitx, "git", trace)
    for event in ("prompt", "start"):
        calls.clear()
        context = handle(event, {"cwd": str(directory), "session_id": event}).context
        assert "task-value" in context and SLUG in context
        assert len(calls) == 1 and calls[0][:2] == (work, "rev-parse"), calls
        assert legacy.exists() == (event == "prompt")
    assert "retired legacy Git hooks" in context
    assert cli(work, "claim", "task-value", "--worker", "someone").returncode == 0
    assert "someone" in handle("start", {"cwd": str(work)}).context
    assert (gitx.lock_dir(main) / f"{SLUG}.json").is_file()
    git(work, "switch", "-qc", "unbound")
    assert not handle("prompt", {"cwd": str(work), "session_id": "different"}).context
    assert gitx.branch(work) == "unbound"


def test_metadata_scope_respects_worktree_receipts_and_unwinds_on_error(tmp_path):
    main, work, directory = _linked(tmp_path)
    receipt = ledger._freeze_path(directory)
    baseline = ledger.package_baseline(directory)
    assert receipt.is_file() and receipt != main / ".git" / "spec-freezes" / SLUG
    previous = gitx.head(work)
    with pytest.raises(RuntimeError, match="end event"), gitx.hook_snapshot(work):
        assert gitx.branch(main) == "main"
        assert gitx.branch(work) == f"spec/{SLUG}"
        assert gitx.lock_dir(work) == gitx.lock_dir(main)
        assert ledger._freeze_path(directory) == receipt
        assert ledger._freeze_valid(directory, baseline)
        receipt.write_text("tampered\n")
        assert not ledger._freeze_valid(directory, baseline)
        raise RuntimeError("end event")
    git(work, "commit", "--allow-empty", "-qm", "new event")
    assert gitx.head(work) != previous
    with gitx.hook_snapshot(work):
        assert gitx.head(work) != previous


def test_unborn_detached_and_incomplete_metadata_use_individual_queries(tmp_path, monkeypatch):
    unborn = tmp_path / "unborn"
    unborn.mkdir()
    git(unborn, "init", "-q", "-b", "first")
    with gitx.hook_snapshot(unborn):
        assert gitx.branch(unborn) == "first" and not gitx.head(unborn)
    attached = tmp_path / "attached"
    attached.mkdir()
    repo(attached)
    git(attached, "switch", "--detach")
    head = gitx.head(attached)
    with gitx.hook_snapshot(attached):
        assert not gitx.branch(attached) and gitx.head(attached) == head

    git(attached, "switch", "main")
    original = gitx.git

    def partial(root, *args, **kwargs):
        if "--symbolic-full-name" in args:
            return subprocess.CompletedProcess(args, 0, "wrong\nbroken\nrefs/heads/wrong\n")
        return original(root, *args, **kwargs)

    monkeypatch.setattr(gitx, "git", partial)
    with gitx.hook_snapshot(attached):
        assert gitx.branch(attached) == "main" and gitx.head(attached) == head
