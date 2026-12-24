"""Verify and publish the delivery branch before integrating it into the default branch."""

from __future__ import annotations

import subprocess
from contextlib import suppress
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


# Allow untracked Spec state only when the merge won't overwrite it.
SPEC_STATE_PATHS = (".spec/charter.md", ".spec/cache", ".spec/worktrees")


def _dirty(root: Path, incoming: str = "") -> list[str]:
    paths = gitx.dirty_paths(root, exclude=())
    runtime = {path for path in paths if any(path_matches(path, state) for state in SPEC_STATE_PATHS)}
    if incoming:
        ignored = {path for path in runtime if not gitx.stdout(root, "diff", "--name-only", incoming, "--", path)}
    else:
        ignored = runtime - package._tracked_paths(root, sorted(runtime))
    return [path for path in paths if path not in ignored]


def _branch_entries(worktrees: list[dict], branch: str) -> list[dict]:
    return [entry for entry in worktrees if entry["branch"] == f"refs/heads/{branch}"]


def _target_worktree(root: Path, branch: str, target: str) -> Path | None:
    if branch == target or not (worktrees := gitx.worktrees(root)):
        raise ValueError(f"cannot resolve worktrees for delivery from {branch} into {target}")
    delivery_entries, target_entries = (_branch_entries(worktrees, name) for name in (branch, target))
    for role, name, entries in (("delivery", branch, delivery_entries), ("target", target, target_entries)):
        if len(entries) > 1:
            paths = ", ".join(str(e["path"]) for e in entries)
            raise ValueError(f"multiple worktrees are bound to {role} branch {name}: {paths}")
    delivery = delivery_entries[0]["path"].resolve() if delivery_entries else None
    if delivery != gitx.toplevel(root) or not delivery:
        raise ValueError(f"delivery must run from the bound worktree {delivery}; current worktree is {root}")
    target_worktree = target_entries[0]["path"] if target_entries else None
    primary = worktrees[0]["path"].resolve()
    if not target_worktree and delivery != primary and delivery.parent != (primary / ".spec/worktrees").resolve():
        detail = f"cannot switch external worktree {delivery} to {target}; check out {target} in {primary} first"
        raise HandoffBlocked("external-worktree", detail)
    if target_worktree and (dirty := _dirty(target_worktree, f"{target}...{branch}")):
        detail = "\n".join(f"  - {p}" for p in dirty)
        raise HandoffBlocked("target-dirty", f"target worktree is not clean: {target_worktree}\n{detail}")
    return target_worktree


def _cleanup_delivery(
    anchor: Path, branch: str, *, delivered: tuple[Path, str] | None = None, prepared: bool = False
) -> tuple[list[dict], list[str]]:
    worktrees, removed = gitx.worktrees(anchor, check=True), []
    primary, target = worktrees[0]["path"].resolve(), gitx.branch(anchor)
    for entry in _branch_entries(worktrees[1:], branch):
        path = entry["path"].resolve()
        if path == anchor.resolve():
            continue
        try:
            if entry.get("locked") or entry.get("prunable"):
                raise ValueError("worktree is locked or unavailable")
            if delivered:
                if (path, entry.get("head")) != delivered:
                    raise ValueError("delivery worktree changed before cleanup")
                local_evidence.preserve_quick_archives(path)
            if _branch_entries(gitx.worktrees(anchor, check=True), branch) != [entry]:
                raise ValueError("worktree changed before cleanup")
            warning = local_evidence.removal_warning(
                primary, path, branch, target, prepared=prepared and bool(delivered)
            )
            if not warning:
                gitx.git(anchor, "worktree", "remove", str(path))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            warning = (getattr(exc, "stderr", None) or "").strip() or str(exc)
        removed.append(dict(path=str(path), removed=not warning, **({"warning": warning} if warning else {})))
    with suppress(OSError):
        (anchor / ".spec/worktrees").rmdir()
    warnings = [f"cleanup: {r['path']}: {r['warning']}" for r in removed if not r["removed"]]
    if not warnings:
        tip = delivered[1] if delivered else ""
        res = _delete_local(anchor, branch, tip) if tip else gitx.git(anchor, "branch", "-d", branch, check=False)
        if res.returncode:
            warnings.append(f"cleanup: {branch}: {res.stderr.strip()}")
    return removed, warnings


def _delete_local(root: Path, branch: str, tip: str) -> subprocess.CompletedProcess:
    # The local receive-pack applies the lease and rejects a checked-out ref.
    ref = f"refs/heads/{branch}"
    receive = "git -c receive.denyCurrentBranch=refuse -c receive.denyDeleteCurrent=refuse receive-pack"
    options = (f"--receive-pack={receive}", f"--force-with-lease={ref}:{tip}")
    return gitx.git(root, "send-pack", *options, str(root), f":{ref}", check=False)


def _cleanup_history(root: Path, head: str, *, skip: str = "") -> list[str]:
    warnings = []
    primary = package.primary_root(root)
    guarded = {item["branch"] for item in package.inventory(primary, include_archived=False)}
    guarded.update(entry["branch"].removeprefix("refs/heads/") for entry in gitx.worktrees(root, check=True))
    fields = "--format=%(refname) %(objectname) %(symref)"
    refs = gitx.stdout(root, "for-each-ref", fields, "--merged", head, "refs/heads/spec/")
    for line in refs.splitlines():
        ref, tip, *symbolic = line.split()
        branch = ref.removeprefix("refs/heads/")
        if branch == skip:
            continue
        slug = branch.removeprefix("spec/")
        try:
            if symbolic or branch in guarded or not package.SLUG_RE.fullmatch(slug):
                raise ValueError("protected ref or unverified Spec branch kept")
            _check_archive(primary, slug, branch, tip, False, history=True)
            if (result := _delete_local(root, branch, tip)).returncode:
                raise ValueError(result.stderr.strip() or "local ref deletion failed")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            warnings.append(f"cleanup: {branch} at {tip}: {exc}")
    return warnings


def _destination(root: Path, *, require_remote: bool) -> tuple[str, str]:
    remotes = gitx.stdout(root, "remote").splitlines()
    remote = "origin" if "origin" in remotes else next(iter(remotes), "")
    if remote:
        try:
            result = gitx.git(root, "ls-remote", "--symref", remote, "HEAD", check=False, timeout=20, remote=True)
        except subprocess.TimeoutExpired as exc:
            raise HandoffBlocked("remote-unavailable", "Git remote HEAD lookup timed out") from exc
        for line in result.stdout.splitlines() if result.returncode == 0 else ():
            if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
                return remote, line[16:-5]
    if require_remote:
        if remote:
            raise HandoffBlocked("remote-unavailable", "Git remote HEAD is unavailable or has no default branch")
        raise HandoffBlocked("remote-missing", "no Git remote is configured")
    if default := gitx.default_branch(root):
        return remote, default
    raise HandoffBlocked("target-unknown", "cannot resolve the delivery main branch")


def _check_binding(branch: str, bound: str) -> None:
    if bound != branch or branch in package.PROTECTED:
        raise ValueError(f"delivery requires the package branch {bound} on a non-protected ref (at {branch})")


def preflight(root: Path, slug: str, spec_text: str, globs: list[str]) -> None:
    """Reject topology or residual dirt before archiving."""
    branch = gitx.branch(root)
    _check_binding(branch, package.extract_branch(spec_text))
    finish, _ = package.effective_finish(package.package_dir(root, slug), spec_text)
    _, target = _destination(root, require_remote=finish == "push")
    _target_worktree(root, branch, target)
    scope = (*globs, f".spec/specs/{slug}")
    if residual := [path for path in _dirty(root) if not any(path_matches(path, pattern) for pattern in scope)]:
        paths = ", ".join(residual[:10])
        raise HandoffBlocked("residual-dirty", f"delivery would leave changes outside task boundary: {paths}")


def _check_archive(root: Path, slug: str, branch: str, source: str, pushing: bool, *, history: bool = False) -> Path:
    archive, spec, tasks = package.read_archived_package(root, slug)
    if package.package_kind(spec) == "quick":
        raise ValueError("quick delivery has no commit to merge or push")
    _check_binding(branch, package.extract_branch(spec))
    commit, receipt = package.delivery_receipt(root, slug, source)
    if history or receipt or package.latest_gate(archive, execution=True).get("product_tree"):
        if not receipt or commit != source:
            raise ValueError("the branch tip has no verified delivery receipt for this package")
        tree = package.staged_product_tree(root, revision=commit)
        if errors := gate.archive_proof_errors(archive, spec, tasks, tree, receipt):
            raise ValueError("; ".join(errors))
    finish, requested = package.effective_finish(archive, spec)
    if finish == "commit" and requested != finish:
        raise ValueError("this package was authorized for local commit only; no handoff is pending")
    if finish == "merge" and pushing and not package.handoff_completed(archive, "merge"):
        raise ValueError("merge recovery cannot implicitly authorize a push")
    return archive


def _remote_head(root: Path, remote: str, ref: str) -> str:
    return gitx.git(root, "ls-remote", "--refs", remote, ref, remote=True, timeout=20).stdout.partition("\t")[0]


def _push_head(root: Path, remote: str, branch: str, head: str) -> None:
    ref = f"refs/heads/{branch}"
    gitx.git(root, "push", "--no-follow-tags", remote, f"{head}:{ref}", remote=True)
    if _remote_head(root, remote, ref) != head:
        raise ValueError(f"remote {branch} does not contain the delivered head")


def deliver(root: Path, slug: str | None, push_enabled: bool) -> dict:
    with gitx.package_lock(root, "delivery"):
        return _deliver(root, slug, push_enabled)


def _deliver(root: Path, slug: str | None, push_enabled: bool) -> dict:
    branch, source = gitx.branch(root), gitx.head(root)
    if not branch or not source:
        raise ValueError("push requires a named branch with commits")
    local_evidence.ensure_runtime_ignores(root)
    if _dirty(root):
        raise ValueError("working tree is not clean. Commit the reviewed changes before delivery.")
    archive = _check_archive(root, slug, branch, source, push_enabled) if slug else None
    if archive:
        archive = package.primary_root(root) / archive.relative_to(root) if local_evidence.is_local(root) else None
    remote, target = _destination(root, require_remote=push_enabled)
    direct = slug is None and (branch == target or branch in package.PROTECTED)
    upstream = _remote_head(root, remote, f"refs/heads/{branch if direct else target}") if push_enabled else ""
    outgoing = f"{upstream}..{source}"
    published = bool(upstream and not direct and not gitx.stdout(root, "rev-list", "-n", "1", outgoing))
    if slug is None:
        base = gitx.stdout(root, "merge-base", source, upstream or f"refs/heads/{target}")
        if issues := package.cleanup_issues(root, base, ("**",)):
            raise ValueError("\n".join(issues))
    target_wt = None if direct else _target_worktree(root, branch, target)
    if push_enabled and not published:
        _push_head(root, remote, branch, source)
    if direct:
        warnings = _cleanup_history(root, source) if push_enabled and branch == target else []
        result = dict(branch=branch, target=branch, head=source, merged=False, pushed=push_enabled)
        return dict(result, warnings=warnings) if warnings else result
    if gitx.head(root) != source or gitx.branch(root) != branch or _dirty(root):
        raise ValueError("Review the delivery checkout before retrying. It changed during publication.")
    merge_wt = target_wt or root
    try:
        if target_wt is None:
            gitx.git(merge_wt, "checkout", "--no-overwrite-ignore", target)
        head = upstream
        if not published:
            title = f"Merge Spec delivery {slug or branch}"
            gitx.git(merge_wt, "merge", "--no-ff", "--no-overwrite-ignore", "-m", title, source)
            head = gitx.head(merge_wt)
        if push_enabled:
            if not published:
                _push_head(merge_wt, remote, target, head)
            elif _remote_head(merge_wt, remote, f"refs/heads/{target}") != head:
                raise ValueError(f"Remote {target} changed before cleanup; reverify the published head.")
            ref = f"refs/heads/{branch}"
            if _remote_head(merge_wt, remote, ref):
                lease = f"--force-with-lease={ref}:{source}"
                deleted = gitx.git(merge_wt, "push", lease, remote, f":{ref}", check=False, remote=True)
                if deleted.returncode:
                    message = f"Pushed {target} at {head} but could not delete remote {branch} at {source}."
                    raise ValueError(f"{message}\n{deleted.stderr.strip()}")
    except Exception:
        # Abort an incomplete merge; leave a completed merge for a push retry.
        gitx.git(merge_wt, "merge", "--abort", check=False)
        if target_wt is None and gitx.branch(root) == target:
            gitx.git(root, "checkout", "--no-overwrite-ignore", branch, check=False)
        raise
    if archive and archive.is_dir() and not (push_enabled and package.handoff_completed(archive, "push")):
        finish = "push" if push_enabled else "merge"
        package.append_run(archive, {"kind": "handoff", "finish": finish, "ts": package.now()})
    removed, warnings = _cleanup_delivery(merge_wt, branch, delivered=(root.resolve(), source), prepared=slug is None)
    if push_enabled:
        warnings.extend(_cleanup_history(merge_wt, head, skip=branch))
    cleanup = {key: value for key, value in dict(worktrees=removed, warnings=warnings).items() if value}
    return dict(branch=branch, target=target, merged=True, pushed=push_enabled, head=head, **cleanup)
