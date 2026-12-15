"""Local worker leases. Only verified checkpoints advance the task graph."""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path

import gitx
import package as pkg


def snapshot(directory: Path, records: list) -> dict:
    if not (directory.parents[2] / ".git").exists():
        return {}
    path = gitx.lock_dir(directory.parents[2]) / f"{directory.name}.json"
    if not path.exists():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, dict) or any(not isinstance(r, dict) for r in rows.values()):
        raise ValueError(f"invalid worker state: {path}")
    workers = {}
    ready = {t.id for t in pkg.ready_tasks(records)}
    for task in records:
        if task.checked or task.id not in rows:
            continue
        row = rows[task.id]
        if not isinstance(row.get("expires"), (int, float)) or not row.get("token"):
            raise ValueError(f"invalid worker lease: {task.id}")
        if task.id not in ready or row["generation"] != generation(directory, task):
            row["state"] = "released"
        elif row["expires"] <= time.time() and row["state"] != "released":
            row["state"] = "expired"
        workers[task.id] = row
    return workers


def generation(directory, task):
    changes = [r for r in pkg.runs(directory) if r.get("task") == task.id and r.get("kind") in ("amend", "unblock")]
    return pkg.record_digest([pkg.package_baseline(directory), task.command, task.globs, changes])


def active(row: dict) -> bool:
    return bool(row) and row["state"] not in ("expired", "released")


def available(task, workers: dict) -> bool:
    return not active(workers.get(task.id, {})) and not any(
        active(w) and pkg.boundaries_overlap(task.globs, w["boundary"]) for w in workers.values()
    )


def authorize(task, workers: dict, token: str | None) -> str | None:
    row = workers.get(task.id, {})
    if token is not None or active(row):
        if not active(row) or row["token"] != token or row["boundary"] != list(task.globs):
            raise ValueError(f"{task.id}: missing, stale or invalid worker token")
        return row["source"]
    if not available(task, workers):
        raise ValueError(f"{task.id}: boundary conflicts with a worker claim")
    return None


def update(root: Path, slug: str, args) -> dict:
    # Claims serialize with landing. Reports wait only for their task and short lease writes.
    guard = slug if args.command == "claim" else pkg.record_digest([slug, args.task_id])
    with gitx.package_lock(root, guard), gitx.package_lock(root, f"{slug}.leases"):
        directory, spec, tasks = pkg.require_execution_started(root, slug)
        records = pkg.task_records(directory, tasks)
        if pkg.package_baseline(directory).get("finish") == "worktree" or pkg.frozen_commands(directory, spec, records):
            raise ValueError("requires a frozen standard plan without drift")
        workers = snapshot(directory, records)
        ready = pkg.ready_tasks(records)
        key = args.task_id if args.task_id is not None else next((t.id for t in ready if available(t, workers)), None)
        task = next((t for t in ready if t.id == key), None)
        if not task or not 1 <= args.ttl <= 86400:
            raise ValueError("requires a ready task and ttl of 1..86400 seconds")
        row = workers.get(key, {})
        if args.command == "claim":
            if not args.worker.strip() or not available(task, workers):
                raise ValueError("worker required and task boundary must be free")
            previous = row.get("source") or row.get("previous_source")
            row = dict(worker=args.worker, token=secrets.token_hex(16), boundary=list(task.globs))
            if previous:
                row["previous_source"] = previous
            row["generation"] = generation(directory, task)
        else:
            authorize(task, workers, args.token)
            if args.worker and args.worker.strip():
                row["worker"] = args.worker
        now = time.time()
        note = args.note if args.note is not None else row.get("note", "")
        row.update(state=args.state, note=note, updated=now, expires=now + args.ttl)
        row["source"] = args.source or row.get("source")
        workers[key] = row
        pkg.atomic_write_text(gitx.lock_dir(root) / f"{slug}.json", json.dumps(workers))
        return dict(task=key, **row)
