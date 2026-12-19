"""Exercise delivery and recovery on host-created Git worktrees."""

import local_evidence
import push
import pytest

from tests.test_git_hooks import _spec_push_repo, git
from tests.v3_support import SLUG, cli, make_package, repo


def host_checkout(tmp_path):
    primary = _spec_push_repo(tmp_path, SLUG)
    branch = f"spec/{SLUG}"
    archive = primary / ".spec/specs/archive" / SLUG
    (archive / "completion-summary.md").write_text("delivered")
    git(primary, "add", ".spec")
    digest = local_evidence.archive_digest(archive)
    git(primary, "commit", "-m", "delivery", "-m", f"Spec: {SLUG}\nSpec-Proof: {digest}")
    git(primary, "checkout", "main")
    host = tmp_path / "any-host" / "checkout"
    git(primary, "worktree", "add", str(host), branch)
    return primary, host, branch


@pytest.mark.parametrize("recover", [True, False])
def test_host_cleanup(tmp_path, recover):
    primary, host, branch = host_checkout(tmp_path)
    if recover:
        git(primary, "merge", "--no-ff", "-m", "integrated", branch)
        assert local_evidence.audit_hygiene(primary)["stale_worktrees"] == [str(host)]
        local_evidence.audit_hygiene(primary, fix=True)
    else:
        assert not push._cleanup_delivery(primary, branch, "", delete_remote=False)[0][0]["removed"]
        git(primary, "merge", "--no-ff", "-m", "integrated", branch)
        assert not push._cleanup_delivery(primary, branch, "", delete_remote=False)[1]
    assert not host.exists()
    assert not git(primary, "branch", "--list", branch).stdout


@pytest.mark.parametrize("name", [".env", ".spec/specs/live/spec.md", ".spec/specs/archive/old/runs.jsonl"])
def test_ignored_local_data_prevents_removal(tmp_path, name):
    primary, host, branch = host_checkout(tmp_path)
    git(primary, "merge", "--no-ff", "-m", "integrated", branch)
    with (primary / ".git/info/exclude").open("a") as stream:
        stream.write(f"\n/{name}\n")
    path = host / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("keep")
    assert push._cleanup_delivery(primary, branch, "", delete_remote=False)[1]
    report = local_evidence.audit_hygiene(primary, fix=True)
    assert str(host) in report["preserved_worktrees"]
    assert path.read_text() == "keep"


def test_cleanup_at_checkpoint_and_final_gate(tmp_path):
    repo(tmp_path)
    package = make_package(tmp_path)
    tasks = package / "tasks.md"
    tasks.write_text(tasks.read_text().replace("boundary: app.py", "boundary: app.py, new:tests/**"))
    assert cli(tmp_path, "plan-go").returncode == 0
    debris = tmp_path / "tests/file.py.rej"
    debris.parent.mkdir(exist_ok=True)
    debris.write_text("patch")
    failed = cli(tmp_path, "verify", "task-value")
    assert failed.returncode and "file.py.rej" in failed.stdout + failed.stderr
    debris.unlink()
    (tmp_path / "unrelated.orig").write_text("untouched")
    assert cli(tmp_path, "verify", "task-value").returncode == 0
    debris.write_text("patch")
    failed = cli(tmp_path, "check")
    assert failed.returncode and "file.py.rej" in failed.stdout + failed.stderr
    assert debris.exists()


def test_real_push_from_host_bound_feature_branch(tmp_path):
    import json

    from tests.test_closure_hygiene import _bare_remote

    repo(tmp_path)
    git(tmp_path, "checkout", "main")
    _bare_remote(tmp_path, tmp_path)
    host = tmp_path.parent / f"{tmp_path.name}-host"
    branch = "fix/host-feature"
    git(tmp_path, "worktree", "add", "-b", branch, str(host))
    directory = make_package(host)
    spec = directory / "spec.md"
    spec.write_text(spec.read_text().replace(f"spec/{SLUG}", branch).replace("V4 finish: commit", "V4 finish: push"))
    for args in [("plan-go",), ("verify", "task-value"), ("check",)]:
        result = cli(host, *args)
        assert not result.returncode, result.stdout + result.stderr
    assert json.loads(result.stdout)["push"]["pushed"]
    assert not host.exists()
    assert not git(tmp_path, "branch", "--list", branch).stdout


def test_new_broken_document_link(tmp_path):
    import package

    repo(tmp_path)
    doc = tmp_path / "guide.md"
    doc.write_text("[read](missing.md#title) [web](https://example.org) [here](#title)")
    assert package.cleanup_issues(tmp_path, "HEAD", ["new:guide.md"]) == ["broken local link in guide.md: missing.md"]
    doc.write_text("[valid](my%20file.md) `[example](fake.md)`\n```md\n[demo](demo.md)\n```\n")
    (tmp_path / "my file.md").touch()
    assert not package.cleanup_issues(tmp_path, "HEAD", ["new:guide.md"])
