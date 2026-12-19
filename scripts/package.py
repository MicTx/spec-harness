"""Spec v3 disk model: package resolution, Git tree snapshots, and compatibility re-exports."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from urllib.parse import unquote

import gitx
import ledger
import local_evidence

# isort: off
from ledger import _RUNS_CACHE, ASSERTION, HANDOFF_CHOICES, HANDOFF_ID, OBJECT_ADDRESS, PARK_CHOICES  # noqa: F401
from ledger import RUN_DURATION, TEMP_ROOT, VOLATILE_OUTPUT, _checkpoint_receipts, _freeze_path  # noqa: F401
from ledger import _freeze_valid, append_run, atomic_write_text, checkpoint_receipt, clear_freeze  # noqa: F401
from ledger import criteria_status, delivery_receipt, effective_finish, failure_signature  # noqa: F401
from ledger import frozen_charter, frozen_commands, gate_actions, handoff_completed, latest_gate  # noqa: F401
from ledger import latest_runs, now, package_baseline  # noqa: F401
from ledger import park_decisions, pending_parked, record_digest, require_execution_started, runs  # noqa: F401
from ledger import seal_freeze, subprocess_output, task_records, verify_groups, worktree_receipt  # noqa: F401
from pkg_parse import _READ_PACKAGE_CACHE, PROTECTED, SLUG_RE, TASK_BLOCK_RE, TASK_RE, Task, _file_stamp  # noqa: F401
from pkg_parse import _portable_path, amend_authorized, boundaries_overlap, criteria, dependency_errors  # noqa: F401
from pkg_parse import extract_branch, field, glob_overlap, goal_fingerprint, package_dir, package_kind  # noqa: F401
from pkg_parse import package_review_required, parallel_waves, parse_charter, parse_forks, parse_ledger  # noqa: F401
from pkg_parse import parse_tasks, path_matches, read_archived_package, read_package, ready_tasks  # noqa: F401
from pkg_parse import render_task_marks, repair_origin, scope_patterns, section, specs_root, topological_tasks  # noqa: F401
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
    """Return the primary worktree root for shared `.spec` state."""
    return entries[0]["path"].resolve() if (entries := gitx.worktrees(root)) else root


def inventory(root: Path) -> list[dict]:
    """Read-only machine inventory of active and archived v3 packages."""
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
                continue
            text = (child / "tasks.md").read_text(encoding="utf-8")
            records = parse_tasks(text) if archived else task_records(child, text)
            proven = {t.id for t in records if t.checked and latest_runs(child).get(t.id, {}).get("exit") == 0}
            criterion = criteria(spec)
            try:
                branch = extract_branch(spec)
            except ValueError:
                branch = ""
            result.append(
                dict(
                    slug=child.name,
                    archived=archived,
                    branch=branch,
                    frozen=bool(re.search(r"(?m)^- frozen:", spec)),
                    tasks={"total": len(records), "checked": sum(1 for r in records if r.checked)},
                    criteria={"total": len(criterion), "passed": sum(t in proven for _k, _t, t in criterion)},
                )
            )
    return result


def worktree_packages(root: Path) -> list[dict]:
    """Active packages bound inside other worktrees of the same repository."""
    found, current = [], gitx.toplevel(root)
    for entry in gitx.worktrees(root):
        path = entry["path"]
        if (current is not None and path.resolve() == current) or not (specs := path / ".spec" / "specs").is_dir():
            continue
        for child in sorted(specs.iterdir()):
            if child.is_dir() and child.name != "archive":
                try:
                    branch = extract_branch((child / "spec.md").read_text(encoding="utf-8"))
                    found.append({"slug": child.name, "branch": branch, "worktree": str(path)})
                except (OSError, ValueError):
                    continue
    return found


def resolve_slug(root: Path, explicit: str | None = None, *, allow_unbound: bool = False) -> str:
    packages = sorted(path.name for path in specs_root(root).iterdir() if path.is_dir() and path.name != "archive")
    if explicit:
        if explicit not in packages:
            raise ValueError(f"active package not found: {explicit}")
        return explicit
    branch, matches = gitx.branch(root), []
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
        parts = ["current branch does not bind one active v3 package"]
        if packages:
            parts.append("local packages: " + ", ".join(packages))
        if elsewhere:
            parts.append("active in worktrees: " + ", ".join(f"{i['slug']} @ {i['worktree']}" for i in elsewhere))
        raise ValueError("; ".join(parts))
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
    """Disk-cached archive branch index keyed by archive dir mtime and entry count."""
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


class NoArchivedPackage(ValueError):
    """No archive binds the requested branch; unpackaged work may remain."""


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
        raise NoArchivedPackage("no archived package binds the current branch")
    raise ValueError("multiple archived packages bind the current branch: " + ", ".join(matches))


def resolve_parked(root: Path, slug: str, identifier: str, choice: str, by: str, reason: str) -> dict:
    tree_fp = tree_fingerprint(root) if identifier == HANDOFF_ID else None
    return ledger.resolve_parked(root, slug, identifier, choice, by, reason, tree_fp=tree_fp)


_SNAPSHOT_CONFIG = (
    "-c",
    "core.fileMode=true",
    "-c",
    "core.ignoreStat=false",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.trustctime=true",
    "-c",
    "core.checkStat=default",
    "-c",
    "core.splitIndex=false",
)


def product_path(name: bytes) -> bool:
    return name.startswith((b".spec/architecture/", b".spec/skills/")) or not (
        name == b".spec" or name.startswith(b".spec/")
    )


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
    _with_index_paths(
        root,
        env,
        selected,
        "--literal-pathspecs",
        "add",
        "-A",
        "--sparse",
        "--pathspec-from-file=-",
        "--pathspec-file-nul",
    )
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
    outside = [n for n in product_delta(root, env, head) if not any(path_matches(os.fsdecode(n), p) for p in patterns)]
    _with_index_paths(
        root,
        env,
        outside,
        "--literal-pathspecs",
        "restore",
        f"--source={head}",
        "--staged",
        "--pathspec-from-file=-",
        "--pathspec-file-nul",
    )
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
    others = gitx.git(root, "ls-files", "--others", "--exclude-standard", "-z", text=False).stdout
    return sorted(set(tracked).union(os.fsdecode(n) for n in others.split(b"\0") if n))


def cleanup_issues(root: Path, base: str, patterns) -> list[str]:
    """Inspect only changed product files owned by this task, never unlink user data."""
    issues = []
    for name in changed_paths(root, base):
        if not product_path(os.fsencode(name)) or not any(path_matches(name, g) for g in patterns):
            continue
        path = root / name
        if not path.is_file() or path.resolve() != path:
            continue
        if name.endswith((".rej", ".orig", ".swp", "~")) or path.name == ".DS_Store":
            issues.append(f"cleanup required: {name}")
        if path.suffix.lower() == ".md":
            old = gitx.git(root, "show", f"{base}:{name}", check=False).stdout
            text = re.sub(r"(?ms)^```.*?^```[ \t]*$|`[^`\n]*`", "", path.read_text(errors="replace"))
            for link in re.findall(r"\]\(([^/\s:#?)][^\s:#?)]*)(?:[#?][^)]*)?\)", text):
                if f"]({link}" not in old and not (path.parent / unquote(link)).exists():
                    issues.append(f"broken local link in {name}: {link}")
    return issues


def revision_summary(root: Path, slug: str) -> dict:
    """Structured revision summary of the bound package against its plan-go baseline."""
    package, _spec, tasks = read_package(root, slug)
    if not (base := str(package_baseline(package).get("head") or "")):
        raise ValueError("package has not passed plan-go")
    files = []
    for line in gitx.git(root, "diff", "--name-status", base, check=False).stdout.splitlines():
        parts = line.split("\t")
        if product_path(os.fsencode(parts[-1])):
            files.append({"status": parts[0], "path": parts[-1]})
    for path in gitx.git(root, "ls-files", "--others", "--exclude-standard").stdout.splitlines():
        if path.strip() and product_path(os.fsencode(path)):
            files.append({"status": "??", "path": path})
    files.sort(key=lambda item: item["path"])
    baseline = package_baseline(package)
    old_ids, new_ids = set(baseline.get("task_ids") or []), {r.id for r in parse_tasks(tasks)}
    s0, t0 = int(baseline.get("spec_lines") or 0), int(baseline.get("tasks_lines") or 0)
    s1, t1 = len(_spec.splitlines()), len(tasks.splitlines())
    return dict(
        slug=slug,
        baseline=base,
        files=files,
        spec={
            "added": max(0, s1 - s0),
            "removed": max(0, s0 - s1),
            "changed": hashlib.sha256(_spec.encode()).hexdigest() != baseline.get("spec_fp"),
        },
        tasks={
            "added": max(0, t1 - t0),
            "removed": max(0, t0 - t1),
            "changed": hashlib.sha256(tasks.encode()).hexdigest() != baseline.get("tasks_fp"),
        },
        task_ids={"added": sorted(new_ids - old_ids), "removed": sorted(old_ids - new_ids)},
    )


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


def _chunked_git_paths(root: Path, candidates: list[str], *, use_stdin: bool, args: tuple[str, ...]) -> set[str]:
    found: set[str] = set()
    for start in range(0, len(candidates), _GIT_PATH_CHUNK):
        chunk = candidates[start : start + _GIT_PATH_CHUNK]
        if use_stdin:
            res = gitx.git(
                root, *args, check=False, text=False, input=b"\0".join(os.fsencode(p) for p in chunk) + b"\0"
            )
        else:
            res = gitx.git(root, *args, "--", *chunk, text=False)
        found.update(os.fsdecode(name) for name in res.stdout.split(b"\0") if name)
    return found


def _tracked_paths(root: Path, candidates: list[str]) -> set[str]:
    return _chunked_git_paths(root, candidates, use_stdin=False, args=("--literal-pathspecs", "ls-files", "-z"))


def _ignored_paths(root: Path, candidates: list[str]) -> set[str]:
    return _chunked_git_paths(root, candidates, use_stdin=True, args=("check-ignore", "-z", "--stdin"))


def git_add_paths(root: Path, paths: list[str]) -> None:
    """Stage concrete changed paths admitted by the requested patterns."""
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
    if issues := cleanup_issues(root, gitx.head(root), patterns):
        raise ValueError("; ".join(issues))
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


def _blob_at(repo_root: Path, tree_or_rev: str, rel: str, env: dict | None = None) -> tuple[str, bytes] | None:
    kw = {"env": env} if env is not None else {}
    res = gitx.git(repo_root, "ls-tree", "-z", tree_or_rev, "--", rel, check=False, text=False, **kw)
    if res.returncode or not res.stdout:
        return None
    meta = res.stdout.split(b"\0", 1)[0].split(b"\t", 1)[0].split()
    mode, oid = meta[0].decode("ascii"), meta[2].decode("ascii")
    data = gitx.git(repo_root, "cat-file", "blob", oid, text=False, **kw).stdout
    return mode, data


def _merge_three_way(
    root: Path, source: str, path_str: str, base_head: str, merge_base: str, w_mode: str, w_data: bytes
) -> bytes:
    ours = _blob_at(root, base_head, path_str)
    base = _blob_at(root, merge_base, path_str)
    if ours is None or ours[0] != w_mode or w_mode == "120000":
        raise ValueError(f"merge conflict landing {source} on {path_str}")
    if ours[1] == w_data:
        return w_data
    base_data = base[1] if base and base[0] == w_mode else b""
    if b"\x00" in ours[1] or b"\x00" in base_data or b"\x00" in w_data:
        raise ValueError(f"merge conflict landing {source} on {path_str}")
    with tempfile.TemporaryDirectory(prefix="spec-merge-") as tmp:
        files = [Path(tmp) / n for n in ("ours", "base", "theirs")]
        for fp, content in zip(files, (ours[1], base_data, w_data)):
            fp.write_bytes(content)
        merged = gitx.git(root, "merge-file", "-p", *(str(f) for f in files), check=False, text=False)
        if merged.returncode != 0:
            raise ValueError(f"merge conflict landing {source} on {path_str}")
        return merged.stdout


def collect_slice(
    root: Path, source: str, base_head: str, patterns: tuple[str, ...]
) -> dict[str, tuple[str, bytes] | None]:
    """Extract and boundary-audit changes from an isolated worker worktree or Git revision."""
    cand = Path(source)
    if not cand.is_absolute():
        cand = Path.cwd() / source if (Path.cwd() / source).exists() else root / source
    if cand.is_dir():
        if not (cand / ".git").exists():
            raise ValueError(f"invalid --from source (not a Git worktree or commit): {source}")
        if (src_dir := cand.resolve()) == root.resolve():
            raise ValueError("--from source cannot be the package root itself")
        with gitx.temporary_index(src_dir) as s_env:
            src_tree, _ = refresh_product_tree(src_dir, s_env)
            src_head = gitx.head(src_dir)
            mb = gitx.git(root, "merge-base", base_head, src_head, check=False)
            if mb.returncode != 0:
                for oid in gitx.stdout(src_dir, "rev-list", "--max-count=64", "HEAD").splitlines():
                    mb = gitx.git(root, "merge-base", base_head, oid, check=False)
                    if mb.returncode == 0:
                        break
            if mb.returncode != 0:
                raise ValueError(f"cannot find common base between package HEAD and {source}")
            return _extract_slice(root, src_dir, source, base_head, mb.stdout.strip(), src_tree, patterns, s_env)
    if (rev := gitx.git(root, "rev-parse", "--verify", f"{source}^{{commit}}", check=False)).returncode:
        raise ValueError(f"invalid --from source (not a Git worktree or commit): {source}")
    oid = rev.stdout.strip()
    if (mb := gitx.git(root, "merge-base", base_head, oid, check=False)).returncode:
        raise ValueError(f"cannot find common base between package HEAD and {source}")
    src_tree = gitx.stdout(root, "rev-parse", f"{oid}^{{tree}}")
    return _extract_slice(root, root, source, base_head, mb.stdout.strip(), src_tree, patterns, None)


def _raw_entries(repo: Path, base: str, tree: str, env: dict | None = None) -> dict[str, tuple[bytes, bytes, bytes]]:
    kw = {"env": env} if env is not None else {}
    raw = gitx.git(repo, "diff-tree", "-r", "--no-renames", "--raw", "-z", base, tree, text=False, **kw).stdout
    items, entries = [p for p in raw.split(b"\0") if p], {}
    for i in range(0, len(items) - 1, 2):
        meta, pb = items[i].lstrip(b":").split(), items[i + 1]
        if product_path(pb):
            ps = os.fsdecode(pb)
            if b"160000" in (meta[0], meta[1]):
                raise ValueError(f"unsupported gitlink change in --from: {ps}")
            entries[ps] = (meta[4], meta[1], meta[3])
    return entries


def _extract_slice(
    root: Path,
    src_dir: Path,
    source: str,
    base_head: str,
    merge_base: str,
    src_tree: str,
    patterns: tuple[str, ...],
    s_env: dict | None,
) -> dict[str, tuple[str, bytes] | None]:
    kw = {"env": s_env} if s_env is not None else {}
    entries = _raw_entries(src_dir, merge_base, src_tree, s_env)
    if outside := [p for p in entries if not any(path_matches(p, pat) for pat in patterns)]:
        raise ValueError("worker changed path outside task boundary: " + ", ".join(sorted(outside)[:10]))
    if not entries:
        raise ValueError(f"no changes found in --from {source} within task boundary")
    hc = set()
    if merge_base != base_head:
        out = gitx.git(
            root, "diff-tree", "-r", "--no-renames", "--name-only", "-z", merge_base, base_head, text=False
        ).stdout
        hc = {os.fsdecode(p) for p in out.split(b"\0") if p}
    ops, root_res = {}, root.resolve()
    for ps, (status, new_mode, new_oid) in entries.items():
        if status == b"D":
            if ps in hc and _blob_at(root, base_head, ps) is not None:
                raise ValueError(f"merge conflict landing {source} on {ps}")
            ops[ps] = None
            continue
        ms = new_mode.decode("ascii")
        data = gitx.git(src_dir, "cat-file", "blob", new_oid.decode("ascii"), text=False, **kw).stdout
        if ms == "120000":
            tgt = data.decode("utf-8", "replace")
            if Path(tgt).is_absolute() or not (root_res / ps).parent.joinpath(tgt).resolve().is_relative_to(root_res):
                raise ValueError(f"unsafe symlink target in --from: {ps}")
        ops[ps] = (ms, _merge_three_way(root, source, ps, base_head, merge_base, ms, data) if ps in hc else data)
    return ops


def stage_slice_tree(root: Path, env: dict, slice_ops: dict[str, tuple[str, bytes] | None]) -> str:
    for rel, op in slice_ops.items():
        if op is None:
            gitx.git(root, "update-index", "--force-remove", "--", rel, env=env)
        else:
            oid = (
                gitx.git(root, "hash-object", "-w", "--stdin", env=env, text=False, input=op[1])
                .stdout.decode("ascii")
                .strip()
            )
            gitx.git(root, "update-index", "--add", "--cacheinfo", f"{op[0]},{oid},{rel}", env=env)
    return _write_tree(root, env)


def apply_slice(root: Path, slice_ops: dict[str, tuple[str, bytes] | None]) -> dict[str, tuple[str, bytes] | None]:
    prior: dict[str, tuple[str, bytes] | None] = {}
    for rel, op in slice_ops.items():
        dest = root / rel
        if dest.is_symlink():
            prior[rel] = ("120000", os.readlink(dest).encode("utf-8"))
        elif dest.is_file():
            prior[rel] = ("100755" if dest.stat().st_mode & 0o111 else "100644", dest.read_bytes())
        else:
            prior[rel] = None
        if op is None:
            dest.unlink(missing_ok=True)
            continue
        mode_str, data = op
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_symlink() or dest.exists():
            dest.unlink()
        if mode_str == "120000":
            dest.symlink_to(data.decode("utf-8"))
        else:
            dest.write_bytes(data)
            dest.chmod(0o755 if mode_str == "100755" else 0o644)
    return prior
