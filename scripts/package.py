"""Spec v3 disk model: package resolution, Git tree snapshots, and compatibility re-exports."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path

import gitx
import ledger
import local_evidence

# isort: off
from ledger import _RUNS_CACHE, ASSERTION, HANDOFF_CHOICES, HANDOFF_ID, OBJECT_ADDRESS, PARK_CHOICES  # noqa: F401
from ledger import RUN_DURATION, TEMP_ROOT, VOLATILE_OUTPUT, _checkpoint_receipts, _freeze_path  # noqa: F401
from ledger import _freeze_valid, append_run, checkpoint_receipt, clear_freeze, criteria_status  # noqa: F401
from ledger import delivery_receipt, effective_finish, failure_signature, frozen_charter, frozen_commands  # noqa: F401
from ledger import gate_actions, handoff_completed, latest_gate, latest_runs, now, package_baseline  # noqa: F401
from ledger import park_decisions, pending_parked, record_digest, require_execution_started, runs  # noqa: F401
from ledger import seal_freeze, subprocess_output, task_records, verify_groups, worktree_receipt  # noqa: F401
from pkg_parse import _READ_PACKAGE_CACHE, PROTECTED, SLUG_RE, TASK_BLOCK_RE, TASK_RE, Task, _file_stamp  # noqa: F401
from pkg_parse import _portable_path, amend_authorized, criteria, dependency_errors, extract_branch, field  # noqa: F401
from pkg_parse import goal_fingerprint, package_dir, package_kind, package_review_required, parse_charter  # noqa: F401
from pkg_parse import parse_forks, parse_ledger, parse_tasks, path_matches, read_archived_package  # noqa: F401
from pkg_parse import read_package, ready_tasks, render_task_marks, repair_origin, scope_patterns  # noqa: F401
from pkg_parse import section, specs_root, topological_tasks  # noqa: F401
# isort: on


def resolve_root(start: str | Path = ".") -> Path:
    current = Path(start).resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".spec" / "specs").is_dir():
            return candidate
        if (candidate / ".git").exists():
            break
    raise ValueError("no .spec/specs tree found from the current directory")


def primary_root(root: Path) -> Path:
    """Return the primary worktree root for shared `.spec` state.

    Linked spec worktrees own their package trees, but the repo-level charter
    (`.spec/charter.md`) belongs to the primary checkout,
    which `git worktree list` always reports first.
    """
    result = gitx.git(root, "worktree", "list", "--porcelain", check=False)
    if result.returncode != 0:
        return root
    first = next(
        (line.removeprefix("worktree ") for line in result.stdout.splitlines() if line.startswith("worktree ")),
        "",
    )
    return Path(first).resolve() if first else root


def inventory(root: Path) -> list[dict]:
    """Read-only machine inventory of active and archived v3 packages.

    This is a plain disk projection for tooling and dashboards; lifecycle
    next-action semantics stay with route.py, never here.
    """
    result = []
    for archived in (False, True):
        base = specs_root(root) / "archive" if archived else specs_root(root)
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not child.is_dir() or (not archived and child.name == "archive"):
                continue
            if not (child / "spec.md").is_file() or not (child / "tasks.md").is_file():
                continue
            spec = (child / "spec.md").read_text(encoding="utf-8")
            if "spec-format: 3" not in spec:
                # Frozen pre-v3 packages stay untouched on disk but are not
                # inventory entries; same membership test as check_all.
                continue
            text = (child / "tasks.md").read_text(encoding="utf-8")
            records = parse_tasks(text) if archived else task_records(child, text)
            latest = latest_runs(child)
            proven = {task.id for task in records if task.checked and latest.get(task.id, {}).get("exit") == 0}
            criterion = criteria(spec)
            try:
                branch = extract_branch(spec)
            except ValueError:
                branch = ""
            result.append(
                {
                    "slug": child.name,
                    "archived": archived,
                    "branch": branch,
                    "frozen": bool(re.search(r"(?m)^- frozen:", spec)),
                    "tasks": {
                        "total": len(records),
                        "checked": sum(1 for record in records if record.checked),
                    },
                    "criteria": {
                        "total": len(criterion),
                        "passed": sum(task in proven for _key, _text, task in criterion),
                    },
                }
            )
    return result


def worktree_packages(root: Path) -> list[dict]:
    """Active packages bound inside other worktrees of the same repository."""
    found = []
    current = gitx.toplevel(root)
    for entry in gitx.worktrees(root):
        path = entry["path"]
        if current is not None and path.resolve() == current:
            continue
        specs = path / ".spec" / "specs"
        if not specs.is_dir():
            continue
        for child in sorted(specs.iterdir()):
            if not child.is_dir() or child.name == "archive":
                continue
            try:
                branch = extract_branch((child / "spec.md").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            found.append({"slug": child.name, "branch": branch, "worktree": str(path)})
    return found


def resolve_slug(root: Path, explicit: str | None = None, *, allow_unbound: bool = False) -> str:
    packages = sorted(path.name for path in specs_root(root).iterdir() if path.is_dir() and path.name != "archive")
    if explicit:
        if explicit not in packages:
            raise ValueError(f"active package not found: {explicit}")
        return explicit
    branch = gitx.branch(root)
    matches = []
    for slug in packages:
        try:
            if extract_branch((specs_root(root) / slug / "spec.md").read_text(encoding="utf-8")) == branch:
                matches.append(slug)
        except (OSError, ValueError):
            continue
    if len(matches) == 1:
        return matches[0]
    if not branch and len(packages) == 1 and gitx.toplevel(root) is None:
        return packages[0]
    if not matches:
        if allow_unbound:
            unbound = [
                s
                for s in packages
                if (p := specs_root(root) / s / "spec.md").is_file()
                and "spec-format: 3" in (t := p.read_text(encoding="utf-8"))
                and not re.search(r"(?m)^- branch:", t)
            ]
            if len(unbound) == 1:
                return unbound[0]
        elsewhere = worktree_packages(root)
        hint = ""
        if packages:
            hint += "; local packages: " + ", ".join(packages)
        if elsewhere:
            hint += "; active in worktrees: " + ", ".join(f"{item['slug']} @ {item['worktree']}" for item in elsewhere)
        raise ValueError(f"current branch does not bind one active v3 package{hint}")
    raise ValueError("multiple active packages bind the current branch: " + ", ".join(matches))


def _scan_archived_branches(root: Path) -> dict[str, str]:
    """Linear archive scan returning slug -> bound branch for parseable specs."""
    archive = specs_root(root) / "archive"
    branches: dict[str, str] = {}
    if not archive.is_dir():
        return branches
    for child in sorted(archive.iterdir()):
        if not child.is_dir():
            continue
        try:
            branches[child.name] = extract_branch((child / "spec.md").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return branches


def archived_branch_index(root: Path) -> dict[str, str]:
    """Disk-cached archive branch index (slug -> bound branch).

    The cache at `.spec/cache/archive-index.json` is valid while the archive
    directory's ``st_mtime_ns`` is unchanged and the stored entry count still
    describes the stored mapping; otherwise rescan and write back.  Writing is
    best effort: a read-only tree just pays the scan on every call.
    """
    archive = specs_root(root) / "archive"
    if not archive.is_dir():
        return {}
    try:
        archive_ns = archive.stat().st_mtime_ns
    except OSError:
        return {}
    cache = root / ".spec" / "cache" / "archive-index.json"
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        branches = data["branches"]
        if (
            data.get("archive_ns") == archive_ns
            and data.get("count") == len(branches)
            and isinstance(branches, dict)
            and all(isinstance(key, str) and isinstance(value, str) for key, value in branches.items())
        ):
            return branches
    except (OSError, ValueError, TypeError, KeyError):
        pass
    branches = _scan_archived_branches(root)
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({"archive_ns": archive_ns, "count": len(branches), "branches": branches}, sort_keys=True),
            encoding="utf-8",
        )
    except OSError:
        pass
    return branches


def resolve_archived_slug(root: Path, explicit: str | None = None, *, latest_quick: bool = False) -> str:
    if explicit:
        if not SLUG_RE.fullmatch(explicit):
            raise ValueError("invalid Development Record slug")
        archive = specs_root(root) / "archive"
        known = {path.name for path in archive.iterdir() if path.is_dir()} if archive.is_dir() else set()
        if explicit not in known:
            raise ValueError(f"archived package not found: {explicit}")
        return explicit
    branch = gitx.branch(root)
    matches = sorted(slug for slug, bound in archived_branch_index(root).items() if bound == branch)
    if len(matches) == 1:
        return matches[0]
    if latest_quick and matches and all("_quick-" in slug for slug in matches):
        return matches[-1]
    if not matches:
        raise ValueError("no archived package binds the current branch")
    raise ValueError("multiple archived packages bind the current branch: " + ", ".join(matches))


def resolve_parked(root: Path, slug: str, identifier: str, choice: str, by: str, reason: str) -> dict:
    tree_fp = tree_fingerprint(root) if identifier == HANDOFF_ID else None
    return ledger.resolve_parked(root, slug, identifier, choice, by, reason, tree_fp=tree_fp)


_SNAPSHOT_CONFIG = tuple(
    part
    for option in (
        "core.fileMode=true",
        "core.ignoreStat=false",
        "core.fsmonitor=false",
        "core.trustctime=true",
        "core.checkStat=default",
        "core.splitIndex=false",
    )
    for part in ("-c", option)
)


def product_path(name: bytes) -> bool:
    return name.startswith(b".spec/architecture/") or not (name == b".spec" or name.startswith(b".spec/"))


def _index_paths(root: Path, env: dict, *args: str) -> list[bytes]:
    data = gitx.git(root, *_SNAPSHOT_CONFIG, *args, "-z", env=env, text=False).stdout
    return [name for name in data.split(b"\0") if name]


def _with_index_paths(root: Path, env: dict, paths: list[bytes], *args: str) -> None:
    if paths:
        gitx.git(root, *_SNAPSHOT_CONFIG, *args, env=env, text=False, input=b"\0".join(paths) + b"\0")


def _update_index(root: Path, env: dict, flag: str, paths: list[bytes]) -> None:
    _with_index_paths(root, env, paths, "update-index", flag, "-z", "--stdin")


def _product_entries(root: Path, env: dict) -> list[tuple[bytes, bytes, bytes]]:
    entries, excluded = [], []
    for entry in _index_paths(root, env, "ls-files", "-v", "--stage"):
        metadata, name = entry.split(b"\t", 1)
        tag, mode, _object, stage = metadata.split()
        if not product_path(name):
            excluded.append(name)
        elif stage != b"0":
            raise ValueError(f"unmerged product path: {os.fsdecode(name)}")
        else:
            entries.append((tag, mode, name))
    _update_index(root, env, "--force-remove", excluded)
    return entries


def _write_tree(root: Path, env: dict) -> str:
    return gitx.git(root, *_SNAPSHOT_CONFIG, "write-tree", env=env).stdout.strip()


def staged_product_tree(root: Path, *, index_file: Path | None = None, revision: str | None = None) -> str:
    """The Git product tree at the actual commit boundary, not its working copy."""
    with gitx.temporary_index(root, index_file=index_file, revision=revision) as env:
        _product_entries(root, env)
        return _write_tree(root, env)


def refresh_product_tree(root: Path, env: dict, depth: int = 0) -> tuple[str, str]:
    """Update only changed index entries; the second ID includes unpackaged nested dirt."""
    entries = _product_entries(root, env)
    _update_index(root, env, "--no-assume-unchanged", [name for tag, _, name in entries if tag.islower()])
    present = [name for tag, _, name in entries if tag.upper() == b"S" and os.path.lexists(root / os.fsdecode(name))]
    _update_index(root, env, "--no-skip-worktree", present)
    paths = set(_index_paths(root, env, "diff-files", "--name-only", "--ignore-submodules=none"))
    untracked = _index_paths(root, env, "ls-files", "--others", "--exclude-standard")
    paths.update(name.rstrip(b"/") for name in untracked)
    nested = {name for _, mode, name in entries if mode == b"160000"}
    nested.update(name.rstrip(b"/") for name in untracked if name.endswith(b"/"))
    supplements = []
    for name in sorted(filter(product_path, nested)):
        folder = root / os.fsdecode(name)
        if not (folder / ".git").exists():
            continue
        head = gitx.git(folder, "rev-parse", "--verify", "HEAD^{tree}", check=False)
        if head.returncode:
            paths.discard(name)
        if depth < 8:
            current = tree_fingerprint(folder, depth + 1)
            baseline = staged_product_tree(folder, revision="HEAD") if not head.returncode else ""
            if current != baseline:
                supplements.append((name, current))
    selected, removed = [], []
    for name in sorted(filter(product_path, paths)):
        try:
            kind = stat.S_IFMT((root / os.fsdecode(name)).lstat().st_mode)
        except (FileNotFoundError, NotADirectoryError):
            kind = 0
        if kind in (0, stat.S_IFREG, stat.S_IFLNK, stat.S_IFDIR):
            selected.append(name)
        else:
            removed.append(name)
            supplements.append((name, str(kind)))
    _update_index(root, env, "--force-remove", removed)
    add = ("--literal-pathspecs", "add", "-A", "--sparse", "--pathspec-from-file=-", "--pathspec-file-nul")
    _with_index_paths(root, env, selected, *add)
    tree = _write_tree(root, env)
    if not supplements:
        return tree, tree
    extra = hashlib.sha256(b"\0".join(name + b"\0" + value.encode() for name, value in supplements)).hexdigest()
    return tree, f"{tree}:{extra}"


def tree_fingerprint(root: Path, depth: int = 0) -> str:
    with gitx.temporary_index(root) as env:
        return refresh_product_tree(root, env, depth)[1]


def product_delta(root: Path, env: dict, head: str) -> list[bytes]:
    paths = _index_paths(root, env, "diff", "--cached", "--name-only", "--no-renames", head)
    return [name for name in paths if product_path(name)]


def owned_product_tree(root: Path, env: dict, patterns: tuple[str, ...], head: str) -> str:
    paths = product_delta(root, env, head)
    outside = [name for name in paths if not any(path_matches(os.fsdecode(name), pattern) for pattern in patterns)]
    restore = (
        "--literal-pathspecs",
        "restore",
        f"--source={head}",
        "--staged",
        "--pathspec-from-file=-",
        "--pathspec-file-nul",
    )
    _with_index_paths(root, env, outside, *restore)
    return _write_tree(root, env)


def candidate_product_tree(root: Path, records: list[Task]) -> str:
    patterns = tuple(pattern for task in records for pattern in task.globs)
    with gitx.temporary_index(root) as env:
        refresh_product_tree(root, env)
        return owned_product_tree(root, env, patterns, gitx.head(root))


def changed_paths(root: Path, base: str | None = None) -> list[str]:
    """Include checkpointed changes from *base*, plus untracked files."""
    args = ["diff", "--name-only", "--no-renames", "-z", base or "HEAD"]
    tracked = [os.fsdecode(name) for name in gitx.git(root, *args, check=False, text=False).stdout.split(b"\0") if name]
    untracked = [
        os.fsdecode(name)
        for name in gitx.git(root, "ls-files", "--others", "--exclude-standard", "-z", text=False).stdout.split(b"\0")
        if name
    ]
    return sorted(set(tracked + untracked))


def revision_summary(root: Path, slug: str) -> dict:
    """Structured revision summary of the bound package against its plan-go baseline.

    Anchor is the recorded baseline head compared to the current worktree, so
    checkpoint commits and uncommitted edits are both visible in one view.
    """
    package, _spec, tasks = read_package(root, slug)
    base = str(package_baseline(package).get("head") or "")
    if not base:
        raise ValueError("package has not passed plan-go")
    files = []
    for line in gitx.git(root, "diff", "--name-status", base, check=False).stdout.splitlines():
        parts = line.split("\t")
        if not parts[-1].startswith(".spec/"):
            files.append({"status": parts[0], "path": parts[-1]})
    for path in gitx.git(root, "ls-files", "--others", "--exclude-standard").stdout.splitlines():
        if path.strip() and not path.startswith(".spec/"):
            files.append({"status": "??", "path": path})
    files.sort(key=lambda item: item["path"])

    baseline = package_baseline(package)
    old_ids = set(baseline.get("task_ids") or [])
    records = parse_tasks(tasks)
    new_ids = {record.id for record in records}
    return {
        "slug": slug,
        "baseline": base,
        "files": files,
        "spec": {
            "added": max(0, len(_spec.splitlines()) - int(baseline.get("spec_lines") or 0)),
            "removed": max(0, int(baseline.get("spec_lines") or 0) - len(_spec.splitlines())),
            "changed": hashlib.sha256(_spec.encode()).hexdigest() != baseline.get("spec_fp"),
        },
        "tasks": {
            "added": max(0, len(tasks.splitlines()) - int(baseline.get("tasks_lines") or 0)),
            "removed": max(0, int(baseline.get("tasks_lines") or 0) - len(tasks.splitlines())),
            "changed": hashlib.sha256(tasks.encode()).hexdigest() != baseline.get("tasks_fp"),
        },
        "task_ids": {
            "added": sorted(new_ids - old_ids),
            "removed": sorted(old_ids - new_ids),
        },
    }


def foreign_index_paths(root: Path, patterns: tuple[str, ...], *, local: bool) -> list[str]:
    """Never consume or silently unstage someone else's index entries."""
    result = gitx.git(root, "diff", "--cached", "--name-only", "--no-renames", "-z", text=False)
    paths = (os.fsdecode(raw) for raw in result.stdout.split(b"\0") if raw)
    return [
        path
        for path in paths
        if not any(path_matches(path, pattern) for pattern in patterns)
        and not (local and local_evidence.is_evidence_path(path))
    ]


_GIT_PATH_CHUNK = 200


def _tracked_paths(root: Path, candidates: list[str]) -> set[str]:
    """Batched index lookup: one `ls-files` per 200-path chunk (ARG_MAX guard)."""
    tracked: set[str] = set()
    for start in range(0, len(candidates), _GIT_PATH_CHUNK):
        chunk = candidates[start : start + _GIT_PATH_CHUNK]
        out = gitx.git(root, "--literal-pathspecs", "ls-files", "-z", "--", *chunk, text=False).stdout
        tracked.update(os.fsdecode(name) for name in out.split(b"\0") if name)
    return tracked


def _ignored_paths(root: Path, candidates: list[str]) -> set[str]:
    """Batched ignore lookup: one `check-ignore --stdin` per chunk; exit 1,
    empty out means nothing in the chunk is ignored."""
    ignored: set[str] = set()
    for start in range(0, len(candidates), _GIT_PATH_CHUNK):
        chunk = candidates[start : start + _GIT_PATH_CHUNK]
        payload = b"\0".join(os.fsencode(path) for path in chunk) + b"\0"
        result = gitx.git(root, "check-ignore", "-z", "--stdin", check=False, text=False, input=payload)
        ignored.update(os.fsdecode(name) for name in result.stdout.split(b"\0") if name)
    return ignored


def git_add_paths(root: Path, paths: list[str]) -> None:
    """Stage only concrete changed paths admitted by the requested patterns.

    Pattern matching stays in Python; the per-path `ls-files --error-unmatch` /
    `check-ignore -q` pairs collapse into at most one batched call per chunk
    per question, so a wide boundary no longer costs two git processes per
    changed file.  Selection semantics are unchanged: a path is admitted when
    it is tracked or not ignored.
    """
    changed = gitx.dirty_paths(root, exclude=())
    candidates = sorted(path for path in changed if any(path_matches(path, pattern) for pattern in paths if pattern))
    if any(local_evidence.is_evidence_path(path) for path in candidates) and local_evidence.is_local(root):
        candidates = [path for path in candidates if not local_evidence.is_evidence_path(path)]
    if not candidates:
        return
    tracked = _tracked_paths(root, candidates).intersection(candidates)
    untracked = [path for path in candidates if path not in tracked and os.path.lexists(root / path)]
    ignored = _ignored_paths(root, untracked)
    selected = sorted(tracked.union(path for path in untracked if path not in ignored))
    if selected:
        gitx.git(root, "--literal-pathspecs", "add", "-A", "--", *selected)


def checkpoint_paths(root: Path, slug: str, patterns: tuple[str, ...]) -> tuple[tuple[str, ...], bool]:
    paths = (*patterns, f".spec/specs/{slug}")
    local = local_evidence.is_local(root)
    foreign = foreign_index_paths(root, paths, local=local)
    if foreign:
        raise ValueError("staged path outside the task boundary: " + ", ".join(foreign))
    return paths, local


def checkpoint_commit(root: Path, slug: str, title: str, patterns: tuple[str, ...] = (), *, receipt: str = "") -> str:
    paths, local = checkpoint_paths(root, slug, patterns)
    if local:
        local_evidence.ensure(root)
        local_evidence.untrack(root)
    git_add_paths(root, list(paths))
    status = gitx.git(root, "diff", "--cached", "--quiet", check=False)
    if status.returncode == 0 and not receipt:
        return ""
    message = f"wip({slug}): {title}\n\nSpec: {slug}\n"
    if receipt:
        message += f"Spec-Verify: {receipt}\n"
    gitx.git(root, "commit", *(["--allow-empty"] if receipt else []), "-m", message)
    return gitx.head(root)
