"""Spec v3 markdown parsing, path-glob matching, and task-graph helpers."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

SLUG_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_[a-z0-9][a-z0-9_-]*$")
TASK_RE = re.compile(r"^-\s*\[([ x!>])\]\s+(.+)$")
TASK_BLOCK_RE = re.compile(r"(?ms)^-\s*\[([ x!>])\]\s+(.+?)\n(.*?)(?=^-\s*\[[ x!>]\]\s+|^##\s+|\Z)")
PROTECTED = {"main", "master", "develop"}


def specs_root(root: Path) -> Path:
    return root / ".spec" / "specs"


def package_dir(root: Path, slug: str) -> Path:
    if not SLUG_RE.fullmatch(slug):
        raise ValueError("invalid Development Record slug")
    return specs_root(root) / slug


# Hot-path read cache for the (spec.md, tasks.md) pair.  Entries are keyed by
# the package directory and validated against each file's (st_mtime_ns,
# st_size) stamp, so an in-place rewrite is always visible to the next read.
_READ_PACKAGE_CACHE: dict[Path, tuple[tuple, str, str]] = {}


def _file_stamp(info: os.stat_result) -> tuple[int, ...]:
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def read_package(root: Path, slug: str) -> tuple[Path, str, str]:
    directory = package_dir(root, slug)
    spec_path = directory / "spec.md"
    tasks_path = directory / "tasks.md"
    spec_info, tasks_info = spec_path.stat(), tasks_path.stat()
    stamps = (_file_stamp(spec_info), _file_stamp(tasks_info))
    cached = _READ_PACKAGE_CACHE.get(directory)
    if cached is not None and cached[0] == stamps:
        return directory, cached[1], cached[2]
    spec = spec_path.read_text(encoding="utf-8")
    tasks = tasks_path.read_text(encoding="utf-8")
    _READ_PACKAGE_CACHE[directory] = (stamps, spec, tasks)
    return directory, spec, tasks


def read_archived_package(root: Path, slug: str) -> tuple[Path, str, str]:
    """Read a delivered package from the archive tree."""
    directory = specs_root(root) / "archive" / slug
    return (
        directory,
        (directory / "spec.md").read_text(encoding="utf-8"),
        (directory / "tasks.md").read_text(encoding="utf-8"),
    )


def section(spec: str, name: str) -> list[str]:
    lines = spec.splitlines()
    try:
        start = next(index for index, line in enumerate(lines) if line.strip() == f"## {name}") + 1
    except StopIteration:
        return []
    result = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        if line.startswith("- "):
            result.append(line[2:].strip())
    return result


def field(line: str, key: str) -> str:
    match = re.search(rf"(?:^|\|)\s*{re.escape(key)}:\s*([^|]*)", line)
    return match.group(1).strip() if match else ""


def package_kind(spec: str) -> str:
    """Return the declared package kind; packages without one are standard."""
    match = re.search(r"(?m)^- kind:\s*([a-z][a-z-]*)\s*$", spec)
    return match.group(1) if match else "standard"


def package_review_required(spec: str) -> bool:
    """Return True when ## Goal declares `- review: required`."""
    return any(re.fullmatch(r"review:\s*required", line) for line in section(spec, "Goal"))


def repair_origin(spec: str) -> str:
    """Return the archived slug a repair package refers to, if declared."""
    match = re.search(r"(?m)^- repair-of:\s*`?([^\s`|]+)`?", spec)
    return match.group(1) if match else ""


def extract_branch(spec: str) -> str:
    match = re.search(r"^- branch:\s*`?([^\s`;]+)`?", spec, re.MULTILINE)
    if not match:
        raise ValueError("v3 spec requires branch: <non-protected-branch>")
    branch = match.group(1)
    if (branch in PROTECTED or branch.startswith("release/")) and package_kind(spec) != "quick":
        raise ValueError("a task package cannot bind a protected branch")
    return branch


def parse_charter(spec: str) -> dict[str, str]:
    pattern = re.compile(r"V(\d+)(?:\s+[^:]+)?:\s*([^|]+)")
    return {f"V{m[1]}": m[2].strip() for line in section(spec, "Charter") if (m := pattern.match(line))}


def amend_authorized(by: str, v2: str) -> bool:
    """Whether an amendment authority satisfies the package's own V2.

    A strict package accepts only ``user <reference>``. Adjacent work accepts
    the same vocabulary ``decide`` and plan.lint accept for reversible forks:
    ``V<n>``, ``F<n>`` or ``user <reference>``.
    """
    value = by.strip()
    if not value:
        return False
    if v2 == "strict":
        return bool(re.fullmatch(r"user \S.*", value))
    return bool(re.fullmatch(r"(V[1-7]|F\d+|user .+)", value))


def scope_patterns(spec: str, include: bool = True) -> list[str]:
    """Return normalized Scope.in / Scope.out globs.

    A scope line may carry several comma-separated patterns.  Treating the
    whole line as one pattern silently made every multi-path scope unusable.
    """
    prefix = "in:" if include else "out:"
    result: list[str] = []
    for line in section(spec, "Scope"):
        if not line.startswith(prefix):
            continue
        for item in line[len(prefix) :].split(","):
            pattern = item.strip()
            if pattern:
                result.append(pattern)
    return result


def parse_forks(spec: str) -> list[dict[str, str]]:
    result = []
    for line in section(spec, "Forks"):
        match = re.match(r"(F\d+)\s*\|(.*)", line)
        if match:
            result.append(
                {
                    "id": match.group(1),
                    "text": match.group(2),
                    "pick": field(line, "pick"),
                    "by": field(line, "by"),
                    "reversal": field(line, "reversal"),
                }
            )
    return result


def parse_ledger(spec: str, name: str, prefix: str) -> list[dict[str, str]]:
    result = []
    for line in section(spec, name):
        match = re.match(rf"({prefix}\d+)\s*\|(.*)", line)
        if match:
            result.append({"id": match.group(1), "text": match.group(2)})
    return result


def criteria(spec: str) -> list[tuple[str, str, str]]:
    result = []
    for line in section(spec, "Criteria"):
        parts = [part.strip() for part in line.split("|")]
        if len(parts) == 3:
            result.append((parts[0], parts[1], parts[2]))
    return result


def goal_fingerprint(spec: str) -> str:
    """Bind the problem definition independently of decisions and parked items."""
    return hashlib.sha256("\n".join(section(spec, "Goal")).encode()).hexdigest()


@dataclass
class Task:
    id: str
    title: str
    checked: bool
    blocked: bool
    boundary: str
    verify: str
    expect: str
    depends_on: tuple[str, ...]
    origin: str
    block: str

    @property
    def command(self) -> str:
        match = re.search(r"`([^`]+)`", self.verify)
        return match.group(1).strip() if match else ""

    @property
    def globs(self) -> tuple[str, ...]:
        return tuple(item.strip() for item in self.boundary.split(",") if item.strip())


def parse_tasks(content: str) -> list[Task]:
    records = []
    for match in TASK_BLOCK_RE.finditer(content):
        marker, title, block = match.groups()
        values = {}
        for detail in re.finditer(r"(?m)^\s*-\s*([a-z-]+):\s*(.*)$", block):
            values[detail.group(1)] = detail.group(2).strip()
        task_id = values.get("id", f"task_{len(records) + 1:04d}")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", task_id):
            raise ValueError(f"invalid task id: {task_id}")
        records.append(
            Task(
                task_id,
                title.strip(),
                marker.lower() == "x",
                marker == "!",
                values.get("boundary", ""),
                values.get("verify", ""),
                values.get("expect", ""),
                tuple(part.strip() for part in values.get("depends-on", "").split(",") if part.strip()),
                values.get("origin", "planned"),
                block,
            )
        )
    ids = [record.id for record in records]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate task id")
    return records


def dependency_errors(records: list[Task]) -> list[str]:
    known = {record.id for record in records}
    errors = [
        f"{record.id}: unknown dependency {dep}" for record in records for dep in record.depends_on if dep not in known
    ]
    visiting, visited = set(), set()

    def visit(task_id: str) -> None:
        if task_id in visiting:
            errors.append(f"dependency cycle: {task_id}")
            return
        if task_id in visited:
            return
        visiting.add(task_id)
        for dep in next(record for record in records if record.id == task_id).depends_on:
            if dep in known:
                visit(dep)
        visiting.remove(task_id)
        visited.add(task_id)

    for record in records:
        visit(record.id)
    return errors


def ready_tasks(records: list[Task]) -> list[Task]:
    if dependency_errors(records):
        return []
    done = {record.id for record in records if record.checked}
    return [
        record
        for record in records
        if not record.checked
        and not record.blocked
        and record.command
        and record.globs
        and all(dep in done for dep in record.depends_on)
    ]


def topological_tasks(records: list[Task]) -> list[Task]:
    """Return a stable dependency order for a valid task graph."""
    errors = dependency_errors(records)
    if errors:
        raise ValueError("; ".join(errors))
    pending = {record.id: record for record in records}
    completed: set[str] = set()
    ordered: list[Task] = []
    while pending:
        ready = next(
            (
                record
                for record in records
                if record.id in pending and all(dep in completed for dep in record.depends_on)
            ),
            None,
        )
        if ready is None:
            raise ValueError("dependency cycle")
        ordered.append(ready)
        completed.add(ready.id)
        del pending[ready.id]
    return ordered


def render_task_marks(tasks: str, marks: dict[str, str]) -> str:
    def render(match: re.Match) -> str:
        identifier = re.search(r"(?m)^\s*- id:\s*(\S+)\s*$", match[3])
        if not identifier or identifier[1] not in marks:
            return match[0]
        return tasks[match.start() : match.start(1)] + marks[identifier[1]] + tasks[match.end(1) : match.end()]

    return TASK_BLOCK_RE.sub(render, tasks)


def _portable_path(value: str) -> str:
    return value.replace(os.sep, "/") if os.sep != "/" else value


def path_matches(path: str, pattern: str) -> bool:
    """Match a repository path using component-aware POSIX glob semantics.

    A single ``*`` never crosses ``/``; only ``**`` spans directories. A
    wildcard-free pattern names a file or a directory subtree.
    """
    path_parts = [part for part in _portable_path(path).split("/") if part]
    pattern_clean = _portable_path(pattern.removeprefix("new:")).rstrip("/")
    pattern_parts = [part for part in pattern_clean.split("/") if part]
    if not pattern_parts:
        return False
    if not any(char in pattern_clean for char in "*?["):
        return path_parts[: len(pattern_parts)] == pattern_parts

    memo: dict[tuple[int, int], bool] = {}

    def match(path_index: int, pattern_index: int) -> bool:
        key = (path_index, pattern_index)
        if key in memo:
            return memo[key]
        if pattern_index == len(pattern_parts):
            result = path_index == len(path_parts)
        elif pattern_parts[pattern_index] == "**":
            result = match(path_index, pattern_index + 1) or (
                path_index < len(path_parts) and match(path_index + 1, pattern_index)
            )
        else:
            result = (
                path_index < len(path_parts)
                and fnmatch.fnmatchcase(path_parts[path_index], pattern_parts[pattern_index])
                and match(path_index + 1, pattern_index + 1)
            )
        memo[key] = result
        return result

    return match(0, 0)


def _comp_ends(seg: str) -> tuple[str, str]:
    first = min((seg.find(c) for c in "*?[" if c in seg), default=len(seg))
    last = max((seg.rfind(c) for c in "*?]" if c in seg), default=-1)
    return seg[:first], seg[last + 1 :]


def _comp_overlap(a: str, b: str) -> bool:
    ga, gb = any(c in a for c in "*?["), any(c in b for c in "*?[")
    if not ga and not gb:
        return a == b
    if not ga or not gb:
        return fnmatch.fnmatchcase(a, b) if not ga else fnmatch.fnmatchcase(b, a)
    p1, s1 = _comp_ends(a)
    p2, s2 = _comp_ends(b)
    return (p1.startswith(p2) or p2.startswith(p1)) and (s1.endswith(s2) or s2.endswith(s1))


def _parts(pattern: str) -> list[str]:
    return [s for s in _portable_path(pattern.removeprefix("new:")).rstrip("/").split("/") if s]


def glob_overlap(pattern_a: str, pattern_b: str) -> bool:
    """Conservative component-wise overlap check for two Spec boundary globs."""
    pa, pb = _parts(pattern_a), _parts(pattern_b)
    if not pa or not pb:
        return False
    la = not any(any(c in s for c in "*?[") for s in pa)
    lb = not any(any(c in s for c in "*?[") for s in pb)
    memo: dict[tuple[int, int], bool] = {}

    def match(i: int, j: int) -> bool:
        if (i, j) in memo:
            return memo[(i, j)]
        if i == len(pa) and j == len(pb):
            res = True
        elif i == len(pa) or j == len(pb):
            res = (la or all(s == "**" for s in pb[j:])) if i == len(pa) else (lb or all(s == "**" for s in pa[i:]))
        elif pa[i] == "**" or pb[j] == "**":
            res = (pa[i] == "**" and match(i + 1, j)) or (pb[j] == "**" and match(i, j + 1)) or match(i + 1, j + 1)
        else:
            res = _comp_overlap(pa[i], pb[j]) and match(i + 1, j + 1)
        memo[(i, j)] = res
        return res

    return match(0, 0)


def boundaries_overlap(globs_a: tuple[str, ...], globs_b: tuple[str, ...]) -> bool:
    return any(glob_overlap(a, b) for a in globs_a for b in globs_b)


def parallel_waves(ready: list[Task]) -> tuple[list[list[str]], dict[str, list[str]]]:
    """Partition ready tasks into disjoint-boundary parallel waves and per-task conflict lists."""
    conflicts = {t.id: [u.id for u in ready if u.id != t.id and boundaries_overlap(t.globs, u.globs)] for t in ready}
    remaining, waves = list(ready), []
    while remaining:
        wave, next_rem = [], []
        for task in remaining:
            if any(task.id in conflicts[c] for c in wave):
                next_rem.append(task)
            else:
                wave.append(task.id)
        waves.append(wave)
        remaining = next_rem
    return waves, conflicts
