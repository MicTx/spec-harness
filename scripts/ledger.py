"""Spec v3 JSONL ledger, freeze receipts, failure digests, and parked decisions."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import gitx

# isort: off
from pkg_parse import Task, _file_stamp, amend_authorized, criteria, extract_branch, goal_fingerprint, package_dir
from pkg_parse import parse_charter, parse_ledger, parse_tasks, read_package, topological_tasks
# isort: on


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# Hot-path parse cache for runs.jsonl.  Keyed by the jsonl path and validated
# against its (st_mtime_ns, st_size) stamp; append_run rewrites the file, so a
# stale entry invalidates itself and no write-through is needed.
_RUNS_CACHE: dict[Path, tuple[tuple[int, ...], list[dict]]] = {}


def runs(package: Path) -> list[dict]:
    path = package / "runs.jsonl"
    try:
        info = path.stat()
    except FileNotFoundError:
        _RUNS_CACHE.pop(path, None)
        return []
    stamp = _file_stamp(info)
    cached = _RUNS_CACHE.get(path)
    if cached is not None and cached[0] == stamp:
        return list(cached[1])
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    _RUNS_CACHE[path] = (stamp, records)
    return list(records)


def atomic_write_text(path: Path, text: str, *, replace: bool = True) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing to write symlink target: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        install = os.replace if replace else os.link
        install(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def append_run(package: Path, record: dict) -> None:
    payload = (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(package / "runs.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        view = memoryview(payload)
        while view:
            view = view[os.write(fd, view) :]
    finally:
        os.close(fd)


def record_digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def checkpoint_receipt(slug: str, row: dict) -> str:
    return record_digest([slug, {key: value for key, value in row.items() if key != "checkpoint"}])


def archive_digest(directory: Path) -> str:
    names = ("spec.md", "tasks.md", "completion-summary.md")
    files = [(directory / name).read_text(encoding="utf-8") for name in names]
    ledger = [row for row in runs(directory) if row.get("kind") not in {"delivery", "handoff"}]
    return record_digest([directory.name, files, ledger])


def delivery_receipt(root: Path, slug: str, revision: str = "HEAD") -> tuple[str, str]:
    options = ("-1", "--format=%H%x00%B", "--fixed-strings", f"--grep=feat(spec): deliver {slug}", revision)
    commit, _, message = gitx.git(root, "log", *options).stdout.partition("\0")
    match = re.search(r"(?m)^Spec-Proof: ([0-9a-f]{64})$", message)
    return (commit, match[1]) if match and f"Spec: {slug}" in message.splitlines() else ("", "")


def _freeze_path(directory: Path) -> Path:
    root = directory.parents[2]
    if base := gitx.hook_value(root, "freezes"):
        return root / base / directory.name
    return root / gitx.stdout(root, "rev-parse", "--git-path", f"spec-freezes/{directory.name}")


def seal_freeze(directory: Path) -> None:
    target = _freeze_path(directory)
    digest = record_digest([row for row in runs(directory) if row.get("kind") == "baseline"])
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="ascii") as stream:
        stream.write(digest + "\n")


def clear_freeze(root: Path, slug: str) -> bool:
    """Remove an obsolete standard freeze sentinel and prune its empty parent."""
    target = _freeze_path(package_dir(root, slug))
    if not target.is_file():
        return False
    target.unlink()
    (gitx.lock_dir(root) / f"{slug}.json").unlink(missing_ok=True)
    try:
        target.parent.rmdir()
    except OSError:
        pass
    return True


def _freeze_valid(directory: Path, baseline: dict) -> bool:
    if directory.parent.name == "archive" or not baseline:
        return True
    root = directory.parents[2]
    if not (root / ".git").exists() or not (path := _freeze_path(directory)).exists():
        return baseline.get("evidence_kernel") != 1
    digest = record_digest([row for row in runs(directory) if row.get("kind") == "baseline"])
    return path.read_text(encoding="ascii").splitlines()[:1] == [digest]


def worktree_receipt(root: Path, slug: str, digest: str = "") -> str:
    path = _freeze_path(package_dir(root, slug))
    if digest:
        with path.open("a", encoding="ascii") as stream:
            stream.write(digest + "\n")
    lines = path.read_text(encoding="ascii").splitlines() if path.is_file() else []
    return lines[-1] if len(lines) > 1 else ""


def _checkpoint_receipts(directory: Path, baseline: dict) -> dict[str, str]:
    base = str(baseline.get("head", ""))
    if not re.fullmatch(r"[0-9a-f]{40,64}", base):
        return {}
    options = ("-z", "--format=%H%x00%B", "--fixed-strings", f"--grep=Spec: {directory.name}", f"{base}..HEAD")
    log = gitx.git(directory.parents[2], "log", *options, check=False)
    fields = log.stdout.split("\0")
    return {
        commit: match[1]
        for commit, message in zip(fields[::2], fields[1::2])
        if f"Spec: {directory.name}" in message.splitlines()
        if (match := re.search(r"(?m)^Spec-Verify: ([0-9a-f]{64})$", message))
    }


def package_baseline(package: Path) -> dict:
    for record in reversed(runs(package)):
        if record.get("kind") == "baseline" and record.get("task") == "package":
            return record
    return {}


def frozen_charter(directory: Path, spec: str) -> dict[str, str]:
    return package_baseline(directory).get("charter", parse_charter(spec))


def latest_runs(package: Path) -> dict[str, dict]:
    latest = {}
    for record in runs(package):
        if record.get("kind", "run") == "run" and isinstance(record.get("task"), str):
            latest[record["task"]] = record
        if record.get("kind") != "gate" or record.get("final") is not True:
            continue
        for check in record.get("checks", ()):
            if not isinstance(check, dict) or not isinstance(check.get("tasks"), list):
                continue
            for task in check["tasks"]:
                if isinstance(task, str):
                    latest[task] = dict(check, kind="run", task=task, final=True, tree_fp=record.get("tree_fp"))
    return latest


def latest_gate(package: Path, *, execution: bool = False) -> dict:
    return next(
        (row for row in reversed(runs(package)) if row.get("kind") == "gate" and not (execution and row.get("probe"))),
        {},
    )


def gate_actions(row: dict) -> list[dict]:
    priority = {
        "bound-worktree": 0,
        "restore-plan": 0,
        "plan": 0,
        "isolate-change": 0,
        "run-task": 1,
        "fix-verify": 2,
        "unblock": 3,
        "run-review": 4,
        "inspect-delivery": 4,
        "choose-handoff": 6,
    }
    return sorted(
        (item for item in row.get("findings", []) if item.get("severity") == "block"),
        key=lambda item: priority.get(item.get("action"), 4),
    )


def criteria_status(spec: str, package: Path, records: list[Task]) -> list[tuple[str, str, str, bool]]:
    latest = latest_runs(package)
    proven = {task.id for task in records if task.checked and latest.get(task.id, {}).get("exit") == 0}
    return [(key, text, task, task in proven) for key, text, task in criteria(spec)]


def task_records(directory: Path, tasks: str) -> list[Task]:
    """Project active progress from the ordered ledger; markdown marks are a view."""
    baseline = package_baseline(directory)
    state: dict[str, dict] = {}
    for row in runs(directory):
        key, kind = row.get("task"), row.get("kind", "run")
        if kind == "baseline" and key == "package":
            state.clear()
        if not isinstance(key, str):
            continue
        if kind == "run" and not row.get("final"):
            state[key] = row
        elif kind in {"amend", "unblock"}:
            state.pop(key, None)
    if not _freeze_valid(directory, baseline):
        state.clear()
    sealed = baseline.get("evidence_kernel") == 1
    ok = {key: row for key, row in state.items() if type(row.get("exit")) is int and row["exit"] == 0}
    receipts = _checkpoint_receipts(directory, baseline) if sealed and ok else {}
    records = parse_tasks(tasks)
    for task in records:
        row = state.get(task.id, {}) if baseline else {}
        task.checked = (
            task.id in ok
            and row.get("cmd") == task.command
            and not row.get("checkpoint_error")
            and (not sealed or receipts.get(str(row.get("checkpoint"))) == checkpoint_receipt(directory.name, row))
        )
        task.blocked = row.get("cmd") == task.command and row.get("blocked") is True and not task.checked
    return records


def verify_groups(records: list[Task]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for task in topological_tasks(records):
        groups.setdefault(task.command, []).append(task.id)
    return groups


def goal_error(spec: str, baseline: dict) -> str:
    if baseline.get("goal_fp") and goal_fingerprint(spec) != baseline["goal_fp"]:
        return "problem definition changed after plan-go"
    return ""


def frozen_commands(directory: Path, spec: str, records: list[Task], *, legacy: bool = False) -> list[str]:
    baseline = package_baseline(directory)
    if not _freeze_valid(directory, baseline):
        return ["plan-go baseline does not match its Git freeze receipt"]
    frozen = set(baseline.get("task_ids") or [])
    if not baseline.get("goal_fp") or not frozen:
        return []
    errors = [error] if (error := goal_error(spec, baseline)) else []
    checks = (
        (
            not {tuple(r) for r in baseline.get("criteria", [])} <= set(criteria(spec)),
            "acceptance criteria changed after plan-go",
        ),
        (bool(baseline.get("branch") and extract_branch(spec) != baseline["branch"]), "branch changed after plan-go"),
        (
            "task_boundaries" in baseline
            and any(t.id in frozen and list(t.globs) != baseline["task_boundaries"].get(t.id) for t in records),
            "task boundary changed after plan-go; add a new task via plan-amend",
        ),
        (
            "task_depends" in baseline
            and any(t.id in frozen and list(t.depends_on) != baseline["task_depends"].get(t.id) for t in records),
            "task dependencies changed after plan-go",
        ),
    )
    errors.extend(msg for bad, msg in checks if bad)
    declared = baseline.get("charter_overrides", baseline.get("charter"))
    if declared is not None and parse_charter(spec) != declared:
        errors.append("charter changed after plan-go; use an authorized package decision")
    elif declared is None and "finish" in baseline and parse_charter(spec).get("V4", "commit") != baseline["finish"]:
        errors.append("V4 finish changed after plan-go; use a package decision")
    errors.extend(
        f"{name}: removed after plan-go; open a new package" for name in sorted(frozen - {t.id for t in records})
    )
    accepted, amended, old_amends = {}, {}, {}
    v2 = frozen_charter(directory, spec).get("V2", "strict")
    for row in runs(directory):
        task = row.get("task")
        if row.get("kind") == "baseline" and task in frozen:
            accepted[task] = row.get("cmd")
        if row.get("kind") == "amend" and amend_authorized(str(row.get("by", "")), v2):
            amended[task] = row
            old_amends.setdefault(task, set()).add(str(row.get("cmd") or ""))
    for task in records:
        authorization = amended.get(task.id, {})
        skip = task.id not in frozen or not task.command or accepted.get(task.id, task.command) == task.command
        if legacy and (skip or bool({"", task.command} & old_amends.get(task.id, set()))):
            continue
        boundary = authorization.get("boundary", list(task.globs))
        authorized_amend = task.command == authorization.get("cmd") and list(task.globs) == boundary
        if task.id not in frozen and "task_boundaries" in baseline:
            authorized_amend = (
                authorized_amend
                and "boundary" in authorization
                and list(task.depends_on) == authorization.get("depends", [])
            )
        if (
            task.command
            and task.verify == f"`{task.command}`"
            and (task.command == accepted.get(task.id) or authorized_amend)
        ):
            continue
        if task.id not in frozen:
            errors.append(f"{task.id}: added after plan-go; use an authorized plan-amend")
        elif v2 == "strict":
            errors.append(f"{task.id}: verify changed after plan-go")
        else:
            errors.append(f"{task.id}: use plan-amend --revise")
    return errors


def require_execution_started(root: Path, slug: str) -> tuple[Path, str, str]:
    """Require a frozen package on its bound branch before execution."""
    package, spec, tasks = read_package(root, slug)
    if not package_baseline(package):
        raise ValueError("package has not passed plan-go")
    bound = extract_branch(spec)
    current = gitx.branch(root)
    if current != bound:
        raise ValueError(f"package is bound to {bound}, current branch is {current}")
    return package, spec, tasks


HANDOFF_ID = "P0"
HANDOFF_CHOICES = {
    "wait": "Keep the original V4 and leave delivery pending",
    "local-commit": "Commit locally only; no merge or push",
}
PARK_CHOICES = {
    "wait": "Keep this decision pending without asking again",
    "resolve": "Close this parked item with the recorded decision",
}


def park_decisions(directory: Path) -> dict[str, dict]:
    return {
        row["id"]: row
        for row in runs(directory)
        if row.get("kind") == "park-decision" and re.fullmatch(r"user\s+\S.*", str(row.get("by", "")))
    }


def pending_parked(directory: Path, spec: str) -> list[dict]:
    decisions = park_decisions(directory)
    return [
        {**item, "status": "waiting" if decisions.get(item["id"], {}).get("choice") == "wait" else "open"}
        for item in parse_ledger(spec, "Parked", "P")
        if decisions.get(item["id"], {}).get("choice") != "resolve"
    ]


def effective_finish(directory: Path, spec: str) -> tuple[str, str]:
    if package_baseline(directory).get("finish") == "worktree":
        return "worktree", "worktree"
    requested = frozen_charter(directory, spec).get("V4", "commit")
    decision = park_decisions(directory).get(HANDOFF_ID, {})
    if decision.get("choice") == "local-commit" and decision.get("requested") == requested:
        return "commit", requested
    return requested, requested


def handoff_completed(directory: Path, finish: str) -> bool:
    return any(row.get("kind") == "handoff" and row.get("finish") == finish for row in runs(directory))


def resolve_parked(
    root: Path,
    slug: str,
    identifier: str,
    choice: str,
    by: str,
    reason: str,
    *,
    tree_fp: str | None = None,
) -> dict:
    directory, spec, _ = require_execution_started(root, slug)
    if not re.fullmatch(r"user\s+\S.*", by) or not reason or any(c in by + reason for c in "\r\n"):
        raise ValueError("resolving a parked item requires --by 'user <reference>' and a one-line reason")
    previous = park_decisions(directory).get(identifier, {})
    requested = frozen_charter(directory, spec).get("V4", "commit")
    if identifier == HANDOFF_ID:
        if not package_baseline(directory).get("finish"):
            raise ValueError("handoff choice requires a frozen V4; re-plan this legacy package")
        if frozen_commands(directory, spec, parse_tasks(read_package(root, slug)[2])):
            raise ValueError("handoff choice requires an intact frozen plan")
        live = latest_gate(directory, execution=True)
        eligible = (
            bool(tree_fp)
            and live.get("head") == gitx.head(root)
            and live.get("tree_fp") == tree_fp
            and requested in {"merge", "push"}
            and not pending_parked(directory, spec)
            and previous.get("requested", requested) == requested
            and any(
                i.get("code") == "handoff-blocked" and i.get("requested") == requested for i in live.get("findings", [])
            )
        )
        choices = HANDOFF_CHOICES
    else:
        eligible = any(item["id"] == identifier for item in pending_parked(directory, spec))
        choices = PARK_CHOICES
    if not eligible or choice not in choices or previous.get("choice") in {choice, "local-commit", "resolve"}:
        raise ValueError(f"decision {identifier} does not offer {choice or 'an empty choice'} on the current package")
    row = dict(kind="park-decision", id=identifier, choice=choice, by=by, reason=reason, requested=requested, ts=now())
    append_run(directory, row)
    return row


# Leave all semantic components below the runner's temporary root intact.
TEMP_ROOT = re.compile(
    rb"(?<![\w/.-])(?:/private)?(?:/var/folders/[^/\s]+/[^/\s]+/T|/tmp)"
    rb"(?:/(?:pytest-of-[^/\s]+/pytest-\d+|tmp[\w-]+|spec-tree-[\w-]+))?(?=$|[/\s'\":),])"
)
OBJECT_ADDRESS = re.compile(rb"(?<= at )0x[\da-fA-F]{6,}\b")
ASSERTION = re.compile(rb"\b(?:assert|AssertionError)\b")
RUN_DURATION = re.compile(
    rb"\b((?:failed|passed|skipped|errors?|warnings?) in |took )\d+(?:\.\d+)? ?(?:[mun]?s|seconds?|sec)\b"
)
VOLATILE_OUTPUT = (
    (re.compile(rb"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?"), b"<ts>"),
    (re.compile(rb"\b\d\d:\d\d:\d\d(?:\.\d+)?\b"), b"<clock>"),
    (RUN_DURATION, rb"\1<dur>"),
    (re.compile(rb"(?i)\b(pid[=: ]?)\d+"), rb"\1<pid>"),
)


def failure_signature(stdout: bytes, stderr: bytes, outcome: str = "") -> str:
    """Hash bounded tails; preserve exit reason, assertion operands and binary stream boundaries."""
    digest = hashlib.sha256(outcome.encode() + b"\0")
    for stream in (stdout, stderr):
        lines = []
        data = OBJECT_ADDRESS.sub(b"0x<addr>", TEMP_ROOT.sub(b"<tmp>", stream[-8192:]))
        for line in data.splitlines(keepends=True):
            if not ASSERTION.search(line):
                for pattern, replacement in VOLATILE_OUTPUT:
                    line = pattern.sub(replacement, line)
            lines.append(line)
        tail = b"".join(lines)[-4096:]
        digest.update(len(tail).to_bytes(2, "big") + tail)
    return digest.hexdigest()[:16]


def subprocess_output(result: subprocess.CompletedProcess) -> tuple[str, str]:
    return result.stdout.decode("utf-8", "replace"), result.stderr.decode("utf-8", "replace")
