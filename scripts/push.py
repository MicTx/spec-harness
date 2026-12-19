"""Archive-bound merge and push; remote publication remains a separate gate."""

from __future__ import annotations

import subprocess
from pathlib import Path

import gate
import gitx
import local_evidence
import package
from package import path_matches


class HandoffBlocked(ValueError):
    def __init__(self, subject: str, detail: str):
        super().__init__(detail)
        self.subject = subject


# `.spec` state Spec itself writes into a worktree: untracked copies of it must
# not count as target dirt, but a delivery branch that changes the same path
# keeps the block because the merge could overwrite the user's copy.
SPEC_STATE_PATHS = (".spec/charter.md", ".spec/cache", ".spec/worktrees")
_worktrees = gitx.worktrees


def _non_spec_dirt(root: Path, paths: list[str]) -> list[str]:
    tracked = package._tracked_paths(root, paths)
    return [p for p in paths if p in tracked or not any(path_matches(p, s) for s in SPEC_STATE_PATHS)]


def _branch_entries(worktrees: list[dict], branch: str) -> list[dict]:
    return [entry for entry in worktrees if entry["branch"] == f"refs/heads/{branch}"]


def _delivery_topology(root: Path, worktrees: list[dict], branch: str, target: str) -> tuple[Path, Path | None, Path]:
    def single_entry(name: str, role: str) -> Path | None:
        entries = _branch_entries(worktrees, name)
        if len(entries) > 1:
            paths = ", ".join(str(e["path"]) for e in entries)
            raise ValueError(f"multiple worktrees are bound to {role} branch {name}: {paths}")
        return entries[0]["path"] if entries else None

    if not (delivery := single_entry(branch, "delivery")):
        raise ValueError(f"no worktree is bound to delivery branch {branch}")
    current = gitx.toplevel(root)
    if current is None or current != delivery.resolve():
        raise ValueError(f"delivery must run from the bound worktree {delivery}; current worktree is {current}")
    target_worktree = single_entry(target, "target")
    primary = worktrees[0]["path"].resolve()
    if not target_worktree and current != primary and current.parent != (primary / ".spec/worktrees").resolve():
        raise HandoffBlocked(
            "external-worktree",
            f"cannot switch external worktree {delivery} to {target}; "
            f"check out {target} in {worktrees[0]['path']} first",
        )
    if target_worktree is not None:
        dirty = [
            p
            for p in gitx.dirty_paths(target_worktree, exclude=())
            if not any(path_matches(p, s) for s in SPEC_STATE_PATHS)
            or gitx.stdout(target_worktree, "diff", "--name-only", f"{target}...{branch}", "--", p)
        ]
        if dirty:
            raise HandoffBlocked(
                "target-dirty",
                f"target worktree is not clean: {target_worktree}\n" + "\n".join(f"  - {p}" for p in dirty),
            )
    return delivery, target_worktree, target_worktree or delivery


def _remove_linked_worktrees(root: Path, branch: str) -> list[dict]:
    worktrees, removed = _worktrees(root), []
    for entry in _branch_entries(worktrees[1:], branch):
        path = entry["path"]
        if path.resolve() == gitx.toplevel(root):
            continue
        warning = local_evidence.removal_warning(worktrees[0]["path"], path, branch, gitx.branch(root))
        if not warning:
            res = gitx.git(root, "worktree", "remove", str(path), check=False)
            if res.returncode:
                warning = res.stderr.strip() or "worktree remove failed"
        removed.append(dict(path=str(path), removed=not warning, **({"warning": warning} if warning else {})))
    return removed


def _cleanup_delivery(anchor: Path, branch: str, remote: str, *, delete_remote: bool) -> tuple[list[dict], list[str]]:
    """Remove clean unlocked linked worktrees, prune metadata, and delete merged branch."""
    removed = _remove_linked_worktrees(anchor, branch)
    gitx.git(anchor, "worktree", "prune", check=False)
    try:
        (anchor / ".spec" / "worktrees").rmdir()
    except OSError:
        pass
    if delete_remote:
        gitx.git(anchor, "push", remote, "--delete", branch, check=False, remote=True)
    warnings = [f"cleanup: {r['path']}: {r['warning']}" for r in removed if not r["removed"]]
    if not warnings and (res := gitx.git(anchor, "branch", "-d", branch, check=False)).returncode:
        warnings.append(f"cleanup: {branch}: {res.stderr.strip()}")
    return removed, warnings


def main_branch(root: Path, remote: str, *, require_remote: bool = False) -> str:
    if remote:
        try:
            result = gitx.git(root, "ls-remote", "--symref", remote, "HEAD", check=False, timeout=20, remote=True)
        except subprocess.TimeoutExpired as exc:
            raise HandoffBlocked("remote-unavailable", "Git remote HEAD lookup timed out") from exc
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
                    return line.removeprefix("ref: refs/heads/").removesuffix("\tHEAD")
    if require_remote:
        raise HandoffBlocked("remote-unavailable", "Git remote HEAD is unavailable or has no default branch")
    branches = gitx.stdout(root, "branch", "--format=%(refname:short)").splitlines()
    if default := next((b for b in ("main", "master") if b in branches), ""):
        return default
    raise HandoffBlocked("target-unknown", "cannot resolve the delivery main branch")


def _delivery_preconditions(
    root: Path, slug: str, branch: str, bound: str, *, require_remote: bool = False
) -> tuple[str, str, list[dict], tuple[Path, Path | None, Path]]:
    """Resolve the unique delivery/target worktrees before mutation."""
    if branch in package.PROTECTED:
        raise ValueError(f"delivery for {slug} requires the package branch, current branch is {branch}")
    if bound != branch:
        raise ValueError(f"package is bound to {bound}, current branch is {branch}")
    remotes = gitx.git(root, "remote").stdout.splitlines()
    if not remotes and require_remote:
        raise HandoffBlocked("remote-missing", "no Git remote is configured")
    remote = ("origin" if "origin" in remotes else remotes[0]) if remotes else ""
    target = main_branch(root, remote, require_remote=require_remote)
    worktrees = _worktrees(root)
    if not worktrees:
        raise ValueError("cannot enumerate Git worktrees")
    return remote, target, worktrees, _delivery_topology(root, worktrees, branch, target)


def preflight(root: Path, slug: str, spec_text: str, globs: list[str]) -> None:
    """Reject topology or residual dirt before archiving."""
    branch = gitx.branch(root)
    bound = package.extract_branch(spec_text)
    finish, _ = package.effective_finish(package.package_dir(root, slug), spec_text)
    _delivery_preconditions(root, slug, branch, bound, require_remote=finish == "push")
    dirty = _non_spec_dirt(root, gitx.dirty_paths(root, exclude=()))
    residual = [
        p for p in dirty if not path_matches(p, f".spec/specs/{slug}") and not any(path_matches(p, g) for g in globs)
    ]
    if residual:
        raise HandoffBlocked(
            "residual-dirty",
            f"delivery for {slug} would leave uncommitted changes outside task boundary: " + ", ".join(residual[:10]),
        )


def deliver(root: Path, slug: str, push_enabled: bool) -> dict:
    archive = package.specs_root(root) / "archive" / slug
    if not archive.is_dir():
        raise ValueError("push requires an archived package bound to this branch")
    branch = gitx.branch(root)
    local_evidence.ensure_runtime_ignores(root)
    if _non_spec_dirt(root, gitx.dirty_paths(root, exclude=())):
        raise ValueError("working tree is not clean")
    spec = (archive / "spec.md").read_text(encoding="utf-8")
    if package.package_kind(spec) == "quick":
        raise ValueError("quick delivery has no commit to merge or push")
    commit, receipt = package.delivery_receipt(root, slug)
    if receipt or package.latest_gate(archive, execution=True).get("product_tree"):
        if not receipt or commit != gitx.head(root):
            raise ValueError("the branch tip has no verified delivery receipt for this package")
        tasks = (archive / "tasks.md").read_text(encoding="utf-8")
        tree = package.staged_product_tree(root, revision=commit)
        if errors := gate.archive_proof_errors(archive, spec, tasks, tree, receipt):
            raise ValueError("; ".join(errors))
    finish, requested = package.effective_finish(archive, spec)
    if finish == "commit" and requested != finish:
        raise ValueError("this package was authorized for local commit only; no handoff is pending")
    if finish == "merge" and push_enabled and not package.handoff_completed(archive, "merge"):
        raise ValueError("merge recovery cannot implicitly authorize a push")
    bound = package.extract_branch(spec)
    remote, target, _worktrees, (_delivery_wt, target_wt, anchor) = _delivery_preconditions(
        root, slug, branch, bound, require_remote=push_enabled
    )
    merge_wt = target_wt or _delivery_wt
    try:
        if target_wt is None:
            gitx.git(merge_wt, "checkout", target)
        gitx.git(merge_wt, "merge", "--no-ff", "-m", f"Merge Spec delivery {slug}", branch)
        if push_enabled:
            gitx.git(anchor, "push", remote, target, remote=True)
            remote_head = gitx.git(anchor, "ls-remote", remote, f"refs/heads/{target}", remote=True).stdout.split()[0]
            if remote_head != gitx.head(merge_wt):
                raise ValueError(f"remote {target} does not contain the delivered head")
    except Exception:
        # Abort an incomplete merge; leave a completed merge for a push retry.
        gitx.git(merge_wt, "merge", "--abort", check=False)
        if target_wt is None and gitx.branch(root) == target:
            gitx.git(root, "checkout", branch, check=False)
        raise
    removed, warnings = _cleanup_delivery(anchor, branch, remote, delete_remote=push_enabled)
    result = dict(branch=branch, target=target, merged=True, pushed=push_enabled, head=gitx.head(merge_wt))
    if removed:
        result["worktrees"] = removed
    if warnings:
        result["warnings"] = warnings
    return result
