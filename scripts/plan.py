"""Thick planning: deterministic lint, Go binding and execution amendments."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import charter
import gitx
from local_evidence import ensure_runtime_ignores, ignore_package, prune_quick_exclude

# isort: off
from package import SLUG_RE, TASK_RE, amend_authorized, append_run, boundaries_overlap, criteria, dependency_errors
from package import extract_branch, foreign_index_paths, frozen_charter, goal_fields, goal_fingerprint, now
from package import package_baseline, package_dir, package_kind, package_review_required, parse_charter, parse_forks
from package import parse_tasks, path_matches, primary_root, product_path, read_package, repair_origin
from package import require_execution_started, runs, scope_patterns, seal_freeze, specs_root, staged_product_tree
from package import tree_fingerprint

# isort: on
from runtime_budget import project_verify_timeout

VALID_ORIGINS = {"planned", "emergent", "support"}


def _irreversible_token(path: str) -> str:
    clean = path.lower().replace("\\", "/").removeprefix("new:").strip("/")
    name = clean.split("/")[-1]
    for tok in ("migrations", ".github/workflows", "release"):
        if clean == tok or clean.startswith(tok + "/") or f"/{tok}/" in clean:
            return tok
    _irrev_names = {"pyproject.toml", "package.json", "uv.lock", "poetry.lock", "package-lock.json", ".env"}
    if name in _irrev_names or name.startswith(".env."):
        return name
    if re.fullmatch(r"requirements(?:[-_.].*)?\.(?:txt|in)|(?:.*[-_.])?(?:secret|credential)s?(?:\.[^/]+)?", name):
        return name
    return ""


def _gap(rule: str, detail: str, ask: str, task: str | None = None) -> dict:
    return {"rule": rule, **({"task": task} if task else {}), "detail": detail, "ask": ask}


def _is_trivial_verify(command: str) -> bool:
    s = command.strip()
    if re.fullmatch(r"(?:true|:|exit\s+0)", s):
        return True
    return not any(op in s for op in ("&&", "||", ";", "|")) and bool(re.match(r"^(?:echo|printf)(?:\s|$)", s))


def _literal_prefix(pattern: str) -> str:
    clean = pattern.removeprefix("new:").rstrip("/")
    positions = [clean.find(char) for char in "*?[" if char in clean]
    cut = min(positions) if positions else len(clean)
    return clean[:cut].rstrip("/")


def _scope_covers(pattern: str, scopes: list[str]) -> bool:
    """Best-effort deterministic containment check for glob boundaries."""
    clean = pattern.removeprefix("new:").rstrip("/")
    if not any(char in clean for char in "*?["):
        return any(path_matches(clean, scope) for scope in scopes)
    prefix, b_parts = _literal_prefix(clean), clean.split("/")
    for scope in scopes:
        base = scope.removeprefix("new:").rstrip("/")
        if base == clean or base in {"**", "**/*"}:
            return True
        if not any(char in base for char in "*?[") and (prefix == base or prefix.startswith(base + "/")):
            return True
        if base.startswith("**/") and "**" not in base[3:]:
            tail = base[3:]
            if tail == clean.split("/")[-1] or (tail.startswith("*.") and clean.endswith(tail[1:])):
                return True
        elif base.endswith("/**"):
            rt = base[:-3].rstrip("/")
            if prefix == rt or prefix.startswith(rt + "/"):
                return True
        elif "**" not in clean and "**" not in base and len(s_parts := base.split("/")) == len(b_parts):
            if all(_component_covers(sp, bp) for sp, bp in zip(s_parts, b_parts)):
                return True
    return False


def _component_covers(scope: str, boundary: str) -> bool:
    if scope == boundary or scope == "*":
        return True
    if scope.startswith("*.") and boundary.endswith(scope[1:]):
        return True
    return not any(char in boundary for char in "*?[") and Path(boundary).match(scope)


def _normalise_command_path(token: str) -> str:
    """Reduce one verify token to the repo path it names, or "" for non-paths."""
    value = token.strip().strip("'\"")
    if "=" in value and value.split("=", 1)[0].startswith("--"):
        value = value.split("=", 1)[1]
    value = value.removeprefix("./")
    value = value.split("::", 1)[0] if "::" in value else value
    return os.path.normpath(value) if value and not value.startswith("-") else ""


def _command_path_tokens(command: str) -> set[str]:
    """Whole path tokens a verify command reads; substrings never count."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    return {path for path in (_normalise_command_path(token) for token in tokens) if path}


def _verify(root: Path, command: str, package: Path | None = None) -> tuple[int, float, str]:
    """Reuse a passing record only for the exact command and current tree."""
    if package is not None:
        fingerprint = tree_fingerprint(root)
        for record in runs(package):
            if (
                record.get("kind") in ("run", "baseline")
                and record.get("cmd") == command
                and record.get("exit") == 0
                and record.get("tree_fp") == fingerprint
            ):
                return 0, 0.0, ""
    started = time.monotonic()
    timeout = project_verify_timeout()
    try:
        wrapper = os.environ.get("SPEC_VERIFY_WRAPPER", "").strip()
        args = [*shlex.split(wrapper), "sh", "-c", command] if wrapper else command
        completed = subprocess.run(args, shell=not wrapper, cwd=root, capture_output=True, timeout=timeout)
        return completed.returncode, round(time.monotonic() - started, 3), ""
    except subprocess.TimeoutExpired:
        return 124, round(time.monotonic() - started, 3), f"verify timed out after {timeout}s"


def _charter_gaps(values: dict) -> list[dict]:
    gaps = []
    for index, allowed in charter.ALLOWED.items():
        value = values.get(index, "")
        if value not in allowed:
            msg = f"unknown charter value {index}={value}; use one of: " + ", ".join(sorted(allowed))
            gaps.append(_gap("PLAN-003", msg, "Pick a value from the charter vocabulary."))
    priority = values.get("V1", "")
    if not priority or len([part for part in priority.split(">") if part.strip()]) < 2:
        gaps.append(_gap("PLAN-003", "V1 priority has no ordering", "Order at least two priorities."))
    return gaps


def lint(
    root: Path,
    slug: str,
    static: bool = False,
    record: bool = False,
    *,
    contents: tuple[str, str] | None = None,
    policy: dict | None = None,
) -> dict:
    """Validate disk truth, or a read-only candidate before a planning edit."""
    if contents is not None and (not static or record):
        raise ValueError("candidate contents require static=True and record=False")
    package, spec, tasks = read_package(root, slug)
    if contents is not None:
        spec, tasks = contents
    gaps: list[dict] = []

    def add(rule: str, detail: str, ask: str, task_id: str | None = None) -> None:
        gaps.append(_gap(rule, detail, ask, task_id))

    if "spec-format: 3" not in spec:
        add("PLAN-004", "package is not spec-format: 3", "Use the v3 format; migration is not supported.")
        return {"ready": False, "gaps": gaps}
    policy = policy or package_baseline(package).get("charter") or charter.resolve(root, spec)
    gaps.extend(_charter_gaps(policy))
    scope = scope_patterns(spec)
    if not scope:
        add("PLAN-002", "Scope.in is empty", "List the paths this package may change.")
    goal = goal_fields(spec)
    if sum(line.strip() == "## Goal" for line in spec.splitlines()) > 1:
        add("PLAN-004", "Multiple Goal sections", "Keep one ## Goal section.")
    for name in ("goal", "done means", "constraints"):
        if (name != "constraints" or name in goal) and not goal.get(name):
            add("PLAN-004", f"Goal.{name} is missing, empty or repeated", "State it once in ## Goal.")
    if package_kind(spec) == "repair":
        # Repair packages keep thin planning but must stay anchored to a real archived delivery.
        origin = repair_origin(spec)
        if not origin:
            add("PLAN-004", "kind: repair requires repair-of: <archived-slug>", "Name the archived package.")
        elif not SLUG_RE.fullmatch(origin) or not (specs_root(primary_root(root)) / "archive" / origin).is_dir():
            add("PLAN-004", f"repair-of must name an existing archived package: {origin}", "Fix the slug.")

    try:
        records = parse_tasks(tasks)
    except ValueError as exc:
        return {"ready": False, "gaps": [_gap("PLAN-004", str(exc), "Give every task one unique stable id.")]}
    if not records:
        add("PLAN-004", "no tasks", "Write executable task cards.")
    gaps.extend(_gap("PLAN-005", error, "Close the task dependency graph.") for error in dependency_errors(records))
    known_ids = {record.id for record in records}
    spec_refs = re.sub(r"(?m)^\s*-\s*literal ask:.*$", "", spec)
    for token in sorted(set(re.findall(r"\btask-[a-z0-9][a-z0-9-]*", spec_refs))):
        if token not in known_ids:
            add("PLAN-004", f"spec.md references unknown task {token}", "Point at an existing task id.")
    criterion_lines = criteria(spec)
    criterion_ids = {key for key, _, _ in criterion_lines}
    missing = not criterion_lines or any(not k or not t for k, t, _ in criterion_lines)
    if missing or len(criterion_ids) != len(criterion_lines):
        add("PLAN-004", "Criteria are missing, empty or duplicated", "Use unique observable criteria.")
    criteria_tasks = [task_id for _key, _text, task_id in criterion_lines]
    for task_id in criteria_tasks:
        if task_id not in known_ids:
            add("PLAN-004", f"unknown criterion task {task_id}", "Point every criterion at a task.")
    durations: dict[str, float] = {}
    tracked_files = gitx.git(root, "ls-files", "-z", text=False).stdout.split(b"\0")
    tracked_paths = [os.fsdecode(path) for path in tracked_files if path]
    forks = parse_forks(spec)
    for task in records:
        if task.origin not in VALID_ORIGINS:
            add("PLAN-004", f"invalid origin {task.origin}", "Use planned, emergent, or support.", task.id)
        if not task.globs:
            add("PLAN-002", "empty boundary", "List the exact files this task may change.", task.id)
        for pattern in task.globs:
            clean = pattern.removeprefix("new:")
            if not pattern.startswith("new:") and not any(path_matches(p, clean) for p in tracked_paths):
                add("PLAN-002", f"{clean} matches 0 tracked files", "Use a tracked path or prefix new:.", task.id)
            if scope and not _scope_covers(pattern, scope):
                add("PLAN-002", f"{clean} outside Scope.in", "Amend scope or move the task boundary.", task.id)
            token = _irreversible_token(clean)
            if token and not any(token in fork["text"] or clean in fork["text"] for fork in forks):
                msg = f"{clean} is an irreversible surface with no matching fork"
                add("PLAN-003", msg, "Add an F with user pre-authorization.", task.id)
        if task.id not in criteria_tasks and task.origin not in {"support", "emergent"}:
            add("PLAN-004", "task not covered by Criteria", "Link from Criteria or mark origin: support.", task.id)
        if re.search(r"(?m)^\s*-\s*expect:", task.block) and task.expect not in {"red", "green"}:
            add("PLAN-001", "invalid expect", "Use red or green, or omit the baseline probe.", task.id)
        if not task.command or task.verify != f"`{task.command}`":
            add("PLAN-001", "invalid verify", "Provide exactly one backticked command.", task.id)
        elif task.origin != "support" and _is_trivial_verify(task.command):
            add("PLAN-001", "trivial verify command", "Check observable behavior.", task.id)
    by_id = {record.id: record for record in records}
    ancestors_map: dict[str, set[str]] = {}
    for task in records:
        ancestors: set[str] = set()
        stack = list(task.depends_on)
        while stack:
            dep = stack.pop()
            if dep not in ancestors and dep in by_id:
                ancestors.add(dep)
                stack.extend(by_id[dep].depends_on)
        ancestors_map[task.id] = ancestors
        tokens = _command_path_tokens(task.command)
        for other in records:
            if task.id == other.id:
                continue
            for pattern in other.globs:
                if (
                    pattern.startswith("new:")
                    and _normalise_command_path(pattern[4:]) in tokens
                    and other.id not in ancestors
                ):
                    msg = f"{task.id} reads {other.id}'s new file before it exists"
                    add("PLAN-005", msg, "Add depends-on for the producer task.", task.id)
    for i, first in enumerate(records):
        for second in records[i + 1 :]:
            if (
                first.id not in ancestors_map[second.id]
                and second.id not in ancestors_map[first.id]
                and boundaries_overlap(first.globs, second.globs)
            ):
                msg = f"overlapping boundaries with independent task {second.id}; tasks will serialize"
                gaps.append(
                    dict(_gap("PLAN-002", msg, "Split boundaries or add depends-on.", first.id), severity="warning")
                )
    for fork in forks:
        if not fork["pick"] or not fork["by"]:
            add("PLAN-003", fork["id"], "Choose an option and cite its authority.")
        elif ("不可逆" in fork["reversal"] or "irreversible" in fork["reversal"].lower()) and not re.fullmatch(
            r"user .+", fork["by"]
        ):
            add("PLAN-003", fork["id"], "Irreversible choices require user authority.")
        elif not re.fullmatch(r"(V[1-7]|F\d+|user .+)", fork["by"]):
            add("PLAN-003", fork["id"], "Cite V<n>, F<n>, or user <reference>.")
    if all(g.get("severity") == "warning" for g in gaps) and not static:
        for task in records:
            baseline = {"kind": "baseline", "task": task.id, "cmd": task.command, "ts": now()}
            if task.expect:
                code, duration, detail = _verify(root, task.command, package)
                durations[task.id] = duration
                if (task.expect == "green") != (code == 0):
                    gaps.append(
                        _gap("PLAN-001", detail or f"expect {task.expect}, exit {code}", "Check verify.", task.id)
                    )
                if duration > 120:
                    gaps.append(
                        dict(
                            _gap("PLAN-001", f"verify took {duration}s", "Narrow verify.", task.id), severity="warning"
                        )
                    )
                if record:
                    baseline.update(exit=code, expect=task.expect, duration=duration, tree_fp=tree_fingerprint(root))
            if record:
                append_run(package, baseline)
    return {"ready": all(gap.get("severity") == "warning" for gap in gaps), "gaps": gaps, "durations": durations}


def _is_linked_worktree(root: Path) -> bool:
    """Return True when root is a linked Git worktree rather than the primary checkout."""
    res = gitx.git(root, "rev-parse", "--git-dir", "--git-common-dir", check=False)
    lines = res.stdout.splitlines() if res.returncode == 0 else []
    return len(lines) == 2 and (root / lines[0]).resolve() != (root / lines[1]).resolve()


def _spec_worktree(root: Path, slug: str, branch: str, base: str = "") -> Path:
    """Create (or reuse) the linked worktree that executes the package."""
    target = root / ".spec" / "worktrees" / slug
    ensure_runtime_ignores(root)
    registered = {entry["path"].resolve(): entry["branch"] for entry in gitx.worktrees(root)}
    existing = registered.get(target.resolve())
    if target.exists() or existing:
        if existing != f"refs/heads/{branch}":
            raise ValueError(f"worktree path is not bound to {branch}: {target}")
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    ref = [base] if base else []
    result = gitx.git(root, "worktree", "add", str(target), "-b", branch, *ref, check=False)
    if result.returncode != 0 and "already exists" in result.stderr:
        result = gitx.git(root, "worktree", "add", str(target), branch, check=False)
    if result.returncode != 0:
        raise ValueError(result.stderr.strip() or "git worktree add failed")
    return target


def start_quick(root: Path, slug: str | None, goal: str, done: str, paths: list[str], verify: str) -> dict:
    fields = (goal, done, verify)
    if any(not value.strip() or not value.isprintable() for value in fields) or "|" in done or "`" in verify:
        raise ValueError("quick requires a one-line goal, criterion, and verify command")
    if not 1 <= len(paths) <= 2 or len(set(paths)) != len(paths):
        raise ValueError("quick requires one or two exact product files")
    head, branch = gitx.head(root), gitx.branch(root)
    if not head or not branch or gitx.git(root, "diff", "--cached", "--quiet", check=False).returncode:
        raise ValueError("quick requires a named checkout with a clean index")
    if tree_fingerprint(root) != staged_product_tree(root, revision=head):
        raise ValueError("quick requires a clean product checkout; keep existing changes and use a standard plan")
    if any(path.is_symlink() for path in (root / ".spec", specs_root(root), specs_root(root) / "archive")):
        raise ValueError("quick evidence directories must not be symlinked")
    for active in specs_root(root).glob("*/spec.md"):
        text = active.read_text(encoding="utf-8")
        if not re.search(r"(?m)^- branch:", text) or extract_branch(text) == branch:
            raise ValueError("finish the existing package or draft before starting quick")
    patterns = []
    for path in paths:
        current = root / path
        unsafe = any(p.startswith(".") or p in {"package-lock.json", "poetry.lock", "uv.lock"} for p in path.split("/"))
        if (
            not re.fullmatch(r"[\w.+/-]+", path)
            or any(part in {"", ".", "..", ".git", ".spec", ".github"} for part in path.split("/"))
            or unsafe
            or _irreversible_token(path)
            or path.lower().endswith((".pem", ".key", ".p12", ".pfx"))
            or current.resolve() != current
            or (current.exists() and not current.is_file())
        ):
            raise ValueError(f"{path} requires a standard plan or is not an exact regular-file path")
        tracked = (
            gitx.git(root, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", path, check=False).returncode
            == 0
        )
        if not tracked and gitx.git(root, "check-ignore", "-q", "--", path, check=False).returncode == 0:
            raise ValueError(f"{path} is ignored by Git")
        patterns.append(path if tracked else "new:" + path)
    slug = slug or f"{now()[:10]}_quick-{time.time_ns()}"
    directory = package_dir(root, slug)
    if (specs_root(root) / "archive" / slug).exists() or directory.exists():
        raise ValueError("quick package name is already in use")
    ignore_package(root, slug)
    directory.mkdir(parents=True, exist_ok=False)
    boundary = ", ".join(patterns)
    (directory / "spec.md").write_text(
        f"# Quick fix\n<!-- spec-format: 3 -->\n\n## Goal\n- kind: quick\n- goal: {goal}\n- done means: {done}\n"
        f"## Scope\n- in: {boundary}\n## Criteria\n- C1 | {done} | task-fix\n",
        encoding="utf-8",
    )
    (directory / "tasks.md").write_text(
        f"- [ ] Verify the fix\n  - id: task-fix\n  - boundary: {boundary}\n  - verify: `{verify}`\n", encoding="utf-8"
    )
    try:
        result = go(root, slug, quick=True)
    finally:
        if not locals().get("result", {}).get("ready"):
            shutil.rmtree(directory, ignore_errors=True)
            prune_quick_exclude(root, slug)
    return result


def go(root: Path, slug: str, *, quick: bool = False) -> dict:
    package, spec, _tasks = read_package(root, slug)
    if (package_kind(spec) == "quick") != quick:
        raise ValueError("quick packages must be frozen through spec.py quick")
    policy = charter.resolve(root, spec)
    if package_baseline(package):
        raise ValueError("package is already frozen by plan-go")
    if re.search(r"(?m)^- frozen:", spec):
        raise ValueError("package already carries a frozen marker")
    if not (current := gitx.branch(root)):
        raise ValueError("plan-go requires a named branch")
    bound = extract_branch(spec) if re.search(r"(?m)^- branch:", spec) else ""
    if bound and current != bound:
        raise ValueError(f"package is bound to {bound}, current branch is {current}")
    branch = bound or current
    for other in specs_root(root).glob("*/spec.md"):
        if other.parent != package:
            text = other.read_text(encoding="utf-8")
            if re.search(r"(?m)^- frozen:", text) and extract_branch(text) == branch:
                raise ValueError(f"branch already binds active package {other.parent.name}")
    worktree: Path | None = None
    if not bound and not quick and (current in {"main", "master", "develop"} or current.startswith("release/")):
        branch = f"spec/{slug}"
        if not (gate := lint(root, slug, static=True, policy=policy))["ready"]:
            return gate
        wt_host = primary_root(root) if _is_linked_worktree(root) else root
        worktree = _spec_worktree(wt_host, slug, branch, gitx.head(root))
        destination = worktree / ".spec" / "specs" / slug
        if destination.exists():
            raise ValueError(f"worktree package already exists: {destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(package), str(destination))
        spec = spec.rstrip() + f"\n\n## Binding\n- branch: `{branch}`\n"
        (destination / "spec.md").write_text(spec, encoding="utf-8")
        bound, root, package = branch, worktree, destination
    result = lint(root, slug, record=True, policy=policy)
    if not result["ready"]:
        return {**result, **({"worktree": str(worktree)} if worktree else {})}
    cards = parse_tasks(_tasks)
    if not quick:
        allowed = tuple(g.removeprefix("new:") for t in cards for g in t.globs) + (f".spec/specs/{slug}",)
        if foreign := foreign_index_paths(root, allowed, local=False):
            raise ValueError("staged path outside task boundaries before plan-go: " + ", ".join(foreign[:5]))
    ensure_runtime_ignores(root)
    frozen_spec = (
        spec.rstrip() + f"\n\n## Binding\n- branch: `{branch}`\n- frozen: {now()}\n"
        if not bound
        else re.sub(r"(?m)^(- branch:.*)$", rf"\1\n- frozen: {now()}", spec, count=1)
    )
    (package / "spec.md").write_text(frozen_spec, encoding="utf-8")
    frozen_tasks = (package / "tasks.md").read_text(encoding="utf-8")
    row = dict(
        kind="baseline",
        task="package",
        evidence_kernel=1,
        branch=branch,
        head=gitx.head(root),
        dirty=[p for p in gitx.dirty_paths(root, exclude=()) if product_path(os.fsencode(p))],
        task_ids=[t.id for t in cards],
        task_boundaries={t.id: list(t.globs) for t in cards},
        task_depends={t.id: list(t.depends_on) for t in cards},
        criteria=criteria(frozen_spec),
        goal_fp=goal_fingerprint(frozen_spec),
        finish="worktree" if quick else policy["V4"],
        review_required=package_review_required(frozen_spec),
        charter=policy,
        charter_overrides=parse_charter(frozen_spec),
        spec_lines=len(frozen_spec.splitlines()),
        tasks_lines=len(frozen_tasks.splitlines()),
        spec_fp=hashlib.sha256(frozen_spec.encode()).hexdigest(),
        tasks_fp=hashlib.sha256(frozen_tasks.encode()).hexdigest(),
        ts=now(),
    )
    append_run(package, row)
    seal_freeze(package)
    return {"ready": True, "slug": slug, "branch": branch, **({"worktree": str(worktree)} if worktree else {})}


def _revised_task_block(existing, replacement) -> str:
    """Keep frozen identity fields and require fresh evidence for the revised check."""
    lines = [
        f"- [ ] {replacement.title}",
        f"  - id: {existing.id}",
        f"  - boundary: {existing.boundary}",
        f"  - verify: {replacement.verify}",
    ]
    if expected := replacement.expect or existing.expect:
        lines.append(f"  - expect: {expected}")
    if existing.depends_on:
        lines.append("  - depends-on: " + ", ".join(existing.depends_on))
    return "\n".join([*lines, f"  - origin: {existing.origin}"])


def _replace_task_block(tasks: str, task_id: str, block: str) -> str:
    """Swap one card's block in place, keeping the file's trailing blank lines."""
    lines = tasks.splitlines()
    idxs = [index for index, line in enumerate(lines) if TASK_RE.match(line)]
    for pos, index in enumerate(idxs):
        end = idxs[pos + 1] if pos + 1 < len(idxs) else len(lines)
        chunk = lines[index:end]
        if re.search(rf"(?m)^\s*- id:\s*{re.escape(task_id)}\s*$", "\n".join(chunk)):
            tail = []
            for line in reversed(chunk):
                if line.strip():
                    break
                tail.append(line)
            lines[index:end] = block.splitlines() + tail[::-1]
            return "\n".join(lines) + "\n"
    raise ValueError(f"task not found: {task_id}")


def _revise_task(root: Path, slug: str, task_text: str, by: str) -> dict:
    """Replace one check under V2; retain identity and force re-verification."""
    package, spec, tasks = require_execution_started(root, slug)
    v2, authority = frozen_charter(package, spec).get("V2", "strict"), by.strip()
    if not authority:
        raise ValueError("plan-amend --revise requires --by: V<n>/F<n> or user <reference>")
    if not amend_authorized(authority, v2):
        allowed = "user <reference>" if v2 == "strict" else "V<n>, F<n> or user <reference>"
        raise ValueError(f"charter V2={v2} does not accept --by {authority!r}; use {allowed}")
    replacements = parse_tasks(task_text)
    if len(replacements) != 1:
        raise ValueError("plan-amend --revise replaces exactly one existing task card")
    rep = replacements[0]
    if not rep.command or rep.verify != f"`{rep.command}`":
        raise ValueError("plan-amend --revise requires one executable complete backticked verify command")
    existing = next((r for r in parse_tasks(tasks) if r.id == rep.id), None)
    if existing is None:
        raise ValueError(f"unknown task id: {rep.id}")
    updated = _replace_task_block(tasks, existing.id, _revised_task_block(existing, rep))
    if not (checked := lint(root, slug, static=True, contents=(spec, updated)))["ready"]:
        return checked
    (package / "tasks.md").write_text(updated, encoding="utf-8")
    _append_amend(package, existing.id, rep.command, existing, authority)
    return checked


def _append_amend(package: Path, task_id: str, cmd: str, source_task, authority: str) -> None:
    append_run(
        package,
        {
            "kind": "amend",
            "task": task_id,
            "cmd": cmd,
            "boundary": list(source_task.globs),
            "depends": list(source_task.depends_on),
            "by": authority,
            "ts": now(),
        },
    )


def amend(root: Path, slug: str, task_text: str, revise: bool = False, by: str = "") -> dict:
    if package_kind(read_package(root, slug)[1]) == "quick":
        raise ValueError("quick scope and proof are fixed; use a standard package for expanded work")
    if revise:
        return _revise_task(root, slug, task_text, by)
    package, spec, tasks = require_execution_started(root, slug)
    v2, authority = frozen_charter(package, spec).get("V2", "strict"), by.strip() or "V2"
    if not amend_authorized(authority, v2):
        raise ValueError(f"charter V2={v2} does not authorize emergent tasks by {authority}")
    addition = task_text.strip()
    if not re.search(r"(?m)^[ \t]*- origin:\s*support\s*$", addition):
        addition = re.sub(r"(?m)^([ \t]*- origin:).*$", r"\1 emergent", addition)
        if "- origin:" not in addition:
            addition += "\n  - origin: emergent"
    added = parse_tasks(addition)
    if (
        len(added) != 1
        or not added[0].command
        or not addition.startswith("- [ ] ")
        or added[0].verify != f"`{added[0].command}`"
    ):
        raise ValueError("plan-amend adds exactly one unchecked task with one complete backticked verify")
    updated = tasks.rstrip() + "\n" + addition + "\n"
    if (checked := lint(root, slug, static=True, contents=(spec, updated)))["ready"]:
        _append_amend(package, added[0].id, added[0].command, added[0], authority)
        (package / "tasks.md").write_text(updated, encoding="utf-8")
    return checked
