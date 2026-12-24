"""Exercise Spec push failure boundaries and the real-remote evidence gate."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import gitx
import push
import pytest

from tests import verify_spec_push_remote_evidence as acceptance
from tests.test_closure_hygiene import _bare_remote
from tests.v3_support import cli, git, repo, started_package


def _reference(root, branch):
    return gitx.stdout(root, "rev-parse", "--verify", f"refs/heads/{branch}", check=False) or None


def _record_fault(case, expected, observed, working_tree, diagnostic, retry):
    if trace := os.environ.get("SPEC_PUSH_FAULT_TRACE"):
        with Path(trace).open("a", encoding="utf-8") as output:
            record = dict(
                case=case,
                expected=expected,
                observed=observed,
                worktree=working_tree,
                diagnostic=diagnostic,
                retry=retry,
            )
            output.write(json.dumps(record) + "\n")


def _history(root):
    repo(root)
    started_package(root)
    assert not cli(root, "verify", "task-value").returncode
    assert not cli(root, "check").returncode
    branch, old = gitx.branch(root), gitx.head(root)
    git(root, "switch", "main")
    git(root, "merge", "--no-ff", "-m", "Integrate fixture", branch)
    return branch, old


@pytest.mark.parametrize("fault", ["local-ref-advance", "worktree-binding", "local-ref-delete"])
def test_fault_history_preserves_references(tmp_path, monkeypatch, fault):
    branch, old = _history(tmp_path)
    expected = old
    path = tmp_path.parent / (tmp_path.name + "-late")
    remove = push._delete_local

    def inject(root, name, tip):
        nonlocal expected
        if fault == "local-ref-advance":
            expected = gitx.head(root)
            git(root, "update-ref", f"refs/heads/{branch}", expected, old)
        elif fault == "worktree-binding":
            git(root, "worktree", "add", str(path), branch)
        else:
            git(root, "config", "receive.denyDeletes", "true")
        return remove(root, name, tip)

    with monkeypatch.context() as injection:
        injection.setattr(push, "_delete_local", inject)
        warnings = push._cleanup_history(tmp_path, gitx.head(tmp_path))
    assert warnings and branch in warnings[0]
    observed, kept_checkout = _reference(tmp_path, branch), path.exists()
    assert observed == expected
    if fault == "worktree-binding":
        assert gitx.branch(path) == branch
        git(tmp_path, "worktree", "remove", str(path))
    elif fault == "local-ref-delete":
        git(tmp_path, "config", "--unset", "receive.denyDeletes")
    if fault == "local-ref-advance":
        assert push._cleanup_history(tmp_path, gitx.head(tmp_path))
        assert _reference(tmp_path, branch) == expected
    else:
        assert not push._cleanup_history(tmp_path, gitx.head(tmp_path))
        assert _reference(tmp_path, branch) is None
    _record_fault(
        fault,
        {"local": expected},
        {"local": observed},
        kept_checkout,
        warnings[0],
        {"local": _reference(tmp_path, branch), "worktree": path.exists()},
    )


@pytest.mark.parametrize("fault", ["worktree-data", "worktree-remove"])
def test_fault_source_worktree_kept_and_retried(tmp_path, monkeypatch, fault):
    repo(tmp_path)
    remote = _bare_remote(tmp_path, tmp_path)
    branch = gitx.branch(tmp_path)
    git(tmp_path, "switch", "main")
    path = tmp_path.parent / (tmp_path.name + "-source")
    git(tmp_path, "worktree", "add", str(path), branch)
    (path / "app.py").write_text("VALUE = 1\n")
    git(path, "commit", "-qam", "Change source")
    source = gitx.head(path)
    with (tmp_path / ".git/info/exclude").open("a") as excludes:
        excludes.write("\n.env\n")
    real = gitx.git

    def inject(root, *args, **kwargs):
        result = real(root, *args, **kwargs) if args[:2] != ("worktree", "remove") else None
        if fault == "worktree-data" and root == path and args[:2] == ("ls-files", "-oi"):
            (path / ".env").write_text("preserve me")
            return real(root, *args, **kwargs)
        if result is None:
            if fault == "worktree-remove":
                real(root, "worktree", "lock", str(path))
            return real(root, *args, **kwargs)
        return result

    with monkeypatch.context() as injection:
        injection.setattr(gitx, "git", inject)
        first = push.deliver(path, None, push_enabled=True)
    assert first["pushed"] and first["warnings"]
    assert first["head"] == gitx.head(remote)
    observed = dict(remote_source=_reference(remote, branch), local_source=_reference(tmp_path, branch))
    expected = dict(remote_source=None, local_source=source)
    assert observed == expected
    if fault == "worktree-data":
        assert (path / ".env").read_text() == "preserve me"
        (path / ".env").unlink()
    else:
        git(tmp_path, "worktree", "unlock", str(path))
    second = push.deliver(path, None, push_enabled=True)
    assert second["head"] == first["head"] and not second.get("warnings")
    assert not path.exists() and _reference(tmp_path, branch) is None
    _record_fault(
        fault,
        expected,
        observed,
        first["worktrees"][0]["removed"] is False,
        first["warnings"][0],
        {"local": _reference(tmp_path, branch), "target": second["head"], "worktree": path.exists()},
    )


@pytest.mark.parametrize("fault", ["target-push", "target-verification", "remote-delete", "remote-source-advance"])
def test_fault_remote_partial_delivery(tmp_path, monkeypatch, fault):
    repo(tmp_path)
    remote = _bare_remote(tmp_path, tmp_path)
    branch = gitx.branch(tmp_path)
    main_before = gitx.head(remote)
    (tmp_path / "app.py").write_text("VALUE = 1\n")
    git(tmp_path, "commit", "-qam", "Change source")
    source = gitx.head(tmp_path)
    real = gitx.git
    main_pushed = False

    def inject(root, *args, **kwargs):
        nonlocal main_pushed
        target = args[:2] == ("push", "--no-follow-tags") and args[-1].endswith(":refs/heads/main")
        deleting = args[:1] == ("push",) and args[-1] == f":refs/heads/{branch}"
        if target and fault == "target-push":
            raise subprocess.CalledProcessError(1, args, stderr="injected target push failure")
        if main_pushed and fault == "target-verification" and args[:2] == ("ls-remote", "--refs"):
            raise subprocess.CalledProcessError(1, args, stderr="injected target verification failure")
        if deleting and fault == "remote-delete":
            return subprocess.CompletedProcess(args, 1, "", "injected remote delete failure")
        if deleting and fault == "remote-source-advance":
            real(remote, "update-ref", f"refs/heads/{branch}", gitx.head(remote), source)
        result = real(root, *args, **kwargs)
        main_pushed |= target
        return result

    with monkeypatch.context() as injection:
        injection.setattr(gitx, "git", inject)
        with pytest.raises((subprocess.CalledProcessError, ValueError)) as rejected:
            push.deliver(tmp_path, None, push_enabled=True)
    assert _reference(tmp_path, branch) == source and gitx.branch(tmp_path) == branch
    expected = gitx.head(remote) if fault == "remote-source-advance" else source
    observed = dict(remote_source=_reference(remote, branch), local_source=_reference(tmp_path, branch))
    assert observed == dict(remote_source=expected, local_source=source)
    assert (gitx.head(remote) == main_before) == (fault == "target-push")
    if fault == "remote-source-advance":
        with pytest.raises(ValueError, match="could not delete remote"):
            push.deliver(tmp_path, None, push_enabled=True)
        assert _reference(remote, branch) == expected
    else:
        assert push.deliver(tmp_path, None, push_enabled=True)["pushed"]
        assert _reference(remote, branch) is None and _reference(tmp_path, branch) is None
    diagnostic = getattr(rejected.value, "stderr", None) or str(rejected.value)
    _record_fault(
        fault,
        dict(remote_source=expected, local_source=source),
        observed,
        True,
        diagnostic,
        {
            "remote_source": _reference(remote, branch),
            "local_source": _reference(tmp_path, branch),
            "target": gitx.head(remote),
        },
    )


def _evidence(root):
    digest = acceptance.runtime_digest(root)
    target = "spec-push-acceptance/test/target"
    source = "spec-push-acceptance/test/source"
    a, b, c, s, main = (character * 40 for character in "abcde")
    common = dict(candidate=digest, entrypoint="/candidate/scripts/spec.py", command=["push", "--prepared"], exit=0)
    return dict(
        remote="ssh://git@example.invalid:10022/project/repo.git",
        prefix="refs/heads/spec-push-acceptance/test",
        authorization="isolated refs",
        project_default=dict(ref="refs/heads/main", before=main, after=main),
        delivery=dict(
            **common,
            before=a,
            after=b,
            output=dict(pushed=True, branch=source, target=target, head=b, merged=True),
            source_before=None,
            source_after=None,
            source_published=s,
            local_source_before=s,
            local_source_after=None,
        ),
        direct=dict(**common, before=b, after=c, output=dict(pushed=True, target=target, head=c, merged=False)),
        local_proof=dict(
            historical_before=a,
            historical_after=None,
            unmerged_before=s,
            unmerged_after=s,
            worktree_before={"file_sha256": "preserved"},
            worktree_after={"file_sha256": "preserved"},
        ),
        faults=dict(
            cases=[
                dict(
                    case=case,
                    expected={"source": s},
                    observed={"source": s},
                    worktree=True,
                    diagnostic="injected rejection",
                    retry={"source": None},
                )
                for case in acceptance.FAULTS
            ],
            exit=0,
            output="passed",
        ),
        retention="retain-test-target-through-final-check",
    )


@pytest.mark.parametrize("case", ["ok", "invalid", "missing", "local", "remote-changed", "offline", "candidate"])
def test_remote_evidence_uses_absolute_receipt_and_checks_live_refs(tmp_path, monkeypatch, case):
    candidate = tmp_path / "candidate"
    scripts = candidate / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "spec.py").write_text("candidate bytes")
    evidence = _evidence(candidate)
    path = tmp_path / "evidence.json"
    if case == "local":
        evidence["remote"] = "file:///tmp/unsafe.git"
    if case == "candidate":
        (scripts / "spec.py").write_text("different program")
    if case != "missing":
        path.write_text("broken" if case == "invalid" else json.dumps(evidence))
    monkeypatch.chdir(candidate)
    target = evidence["prefix"] + "/target"
    ref = evidence["project_default"]["ref"]
    head = evidence["project_default"]["before"]

    def query(remote, *refs):
        assert refs == (ref, target, evidence["prefix"] + "/source")
        if case == "offline":
            raise subprocess.TimeoutExpired("git", 20)
        return ref, {
            "HEAD": head,
            ref: head,
            target: "f" * 40 if case == "remote-changed" else evidence["direct"]["after"],
        }

    monkeypatch.setattr(acceptance, "git_refs", query)
    if case == "ok":
        acceptance.verify(path, candidate)
    else:
        with pytest.raises((ValueError, OSError, subprocess.SubprocessError)):
            acceptance.verify(path, candidate)
