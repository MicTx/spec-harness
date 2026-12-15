"""Exercise the coordinator through new CLI processes, including competing writers."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.test_parallel_execution import _new_worktree, _parallel_repo
from tests.v3_support import cli


def _ok(root: Path, *args: str) -> dict:
    result = cli(root, *args)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _denied(root: Path, *args: str) -> None:
    result = cli(root, *args)
    assert result.returncode == 1 and "Traceback" not in result.stderr, result.stdout + result.stderr


def _claim(root: Path, task: str, worker: str, *args: str) -> str:
    return _ok(root, "claim", task, "--worker", worker, *args)["token"]


def _report(root: Path, task: str, token: str, state: str, *args: str) -> None:
    _ok(root, "report", task, "--token", token, "--state", state, *args)


@pytest.mark.parametrize("other", ["task-a", "task-b"])
def test_concurrent_claims_exclude_same_task_and_overlapping_boundary(tmp_path: Path, other: str) -> None:
    pkg = _parallel_repo(tmp_path, overlap=True)
    _ok(tmp_path, "plan-go")
    start = threading.Barrier(2, timeout=10)

    def claim(task: str, worker: str):
        start.wait()
        return cli(tmp_path, "claim", task, "--worker", worker)

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(claim, "task-a", "one"), pool.submit(claim, other, "two")]
        results = [req.result() for req in requests]
    assert sorted(r.returncode for r in results) == [0, 1], [r.stderr for r in results]
    winner = next(json.loads(r.stdout) for r in results if not r.returncode)
    view = _ok(tmp_path, "next")
    assert not view["ready"] and not view["parallel_wave"] and not view["ready_tasks"]
    assert len(view["workers"]) == 1
    (taken,) = view["workers"]
    assert view["workers"][taken]["token"] == winner["token"]
    (tmp_path / "a.py").write_text("A = 1\n")
    (tmp_path / "b.py").write_text("B = 2\n")
    before = (pkg / "runs.jsonl").read_bytes()
    for task in ("task-a", "task-b", "--all"):
        _denied(tmp_path, "verify", task)
    assert (pkg / "runs.jsonl").read_bytes() == before
    _report(tmp_path, taken, winner["token"], "released")
    assert _ok(tmp_path, "next")["ready"] == ["task-a", "task-b"]
    _denied(tmp_path, "verify", taken, "--token", winner["token"])


def test_reclaim_fences_stale_worker_and_preserves_recoverable_source(tmp_path: Path) -> None:
    _parallel_repo(tmp_path)
    _denied(tmp_path, "claim", "task-a", "--worker", "early")
    _ok(tmp_path, "plan-go")
    _denied(tmp_path, "claim", "task-a", "--worker", "invalid", "--ttl", "0")
    _denied(tmp_path, "report", "task-a", "--token", "", "--state", "running")
    source = _new_worktree(tmp_path, tmp_path / ".spec/worktrees/old worker")
    (source / "a.py").write_text("A = 1\n")
    old = _claim(tmp_path, "task-a", "old", "--source", str(source), "--ttl", "1")
    time.sleep(1.1)
    status = _ok(tmp_path, "status")
    expired = status["workers"]["task-a"]
    assert expired["state"] == "expired" and expired["source"] == str(source)
    assert "task-a" in status["ready"]
    _denied(tmp_path, "verify", "task-a", "--token", old)
    fresh = _claim(tmp_path, "task-a", "replacement", "--source", expired["source"])
    assert fresh and fresh != old
    _denied(tmp_path, "report", "task-a", "--token", old, "--state", "released")
    _denied(tmp_path, "verify", "task-a", "--token", old)
    impostor = _new_worktree(tmp_path, tmp_path / ".spec/worktrees/impostor")
    (impostor / "a.py").write_text("A = 1  # same check, different source\n")
    _denied(tmp_path, "verify", "task-a", "--token", fresh, "--from", str(impostor))
    _ok(tmp_path, "verify", "task-a", "--token", fresh)
    assert (tmp_path / "a.py").read_text() == "A = 1\n"
    _denied(tmp_path, "claim", "task-a", "--worker", "late")


def test_refill_while_sibling_runs_then_archive_only_verified_work(tmp_path: Path) -> None:
    pkg = _parallel_repo(tmp_path)
    spec = pkg / "spec.md"
    spec.write_text(spec.read_text().replace("## Decisions", "- C3 | Shared change | task-c\n## Decisions"))
    with (pkg / "tasks.md").open("a") as stream:
        stream.write(
            """
- [ ] Update shared module
  - id: task-c
  - boundary: shared.py
  - depends-on: task-a
  - verify: `grep -qx 'DONE = 1' shared.py`
"""
        )
    _ok(tmp_path, "plan-go")
    main = _claim(tmp_path, "task-a", "coordinator")
    worker = _claim(tmp_path, "task-b", "thread-b")
    _denied(tmp_path, "claim", "task-c", "--worker", "early")
    _denied(tmp_path, "report", "task-b", "--token", main, "--state", "released")
    source = _new_worktree(tmp_path, tmp_path / ".spec/worktrees/b")
    _report(tmp_path, "task-b", worker, "running", "--source", str(source), "--ttl", "300")
    _report(tmp_path, "task-b", worker, "blocked", "--note", "needs fixture")
    state = _ok(tmp_path, "status")["workers"]["task-b"]
    assert state["worker"] == "thread-b" and state["source"] == str(source)
    assert state["note"] == "needs fixture" and state["state"] == "blocked"
    (tmp_path / "a.py").write_text("A = 1\n")
    _denied(tmp_path, "verify", "--all", "--token", main)
    _ok(tmp_path, "verify", "task-a", "--token", main)
    view = _ok(tmp_path, "next")
    assert view["parallel_wave"] == view["ready"] == ["task-c"]
    assert view["workers"]["task-b"]["token"] == worker
    refill = _claim(tmp_path, "task-c", "coordinator")
    (tmp_path / "shared.py").write_text("DONE = 1\n")
    _ok(tmp_path, "verify", "task-c", "--token", refill)
    (source / "b.py").write_text("B = 99\n")
    _report(tmp_path, "task-b", worker, "submitted")
    assert _ok(tmp_path, "status")["workers"]["task-b"]["state"] == "submitted"
    _denied(tmp_path, "check", "--check-only")
    failed = cli(tmp_path, "verify", "task-b", "--token", worker)
    assert failed.returncode == 1 and json.loads(failed.stdout)["results"][0]["exit"] != 0
    assert (tmp_path / "b.py").read_text() == "B = 0\n"
    assert _ok(tmp_path, "next", "--task", "task-b")["directive"]
    _report(tmp_path, "task-b", worker, "running")
    (source / "b.py").write_text("B = 2\n")
    _report(tmp_path, "task-b", worker, "submitted")
    _ok(tmp_path, "verify", "task-b", "--token", worker)
    assert (tmp_path / "b.py").read_text() == "B = 2\n"
    _denied(tmp_path, "report", "task-b", "--token", worker, "--state", "running")
    assert not _ok(tmp_path, "next").get("workers")
    assert _ok(tmp_path, "check")["passed"]
    assert _ok(tmp_path, "status")["state"] == "delivered"


def test_auto_claim_skips_busy_tasks_and_refills_released_worker(tmp_path: Path) -> None:
    _parallel_repo(tmp_path)
    _ok(tmp_path, "plan-go")
    first = _ok(tmp_path, "claim", "--worker", "main")
    second = _ok(tmp_path, "claim", "--worker", "child")
    assert (first["task"], second["task"]) == ("task-a", "task-b")
    assert first["token"] and first["token"] != second["token"]
    _report(tmp_path, "task-a", first["token"], "blocked", "--note", "worker suspended")
    _denied(tmp_path, "claim", "--worker", "spare")
    _report(tmp_path, "task-a", first["token"], "released")
    third = _ok(tmp_path, "claim", "--worker", "spare")
    assert third["task"] == "task-a" and third["token"] != first["token"]
    assert _ok(tmp_path, "status")["workers"]["task-b"]["token"] == second["token"]


def test_verification_failure_cap_does_not_strand_a_worker(tmp_path: Path) -> None:
    _parallel_repo(tmp_path, depend=True)
    _ok(tmp_path, "plan-go")
    token = _claim(tmp_path, "task-a", "child")
    for _ in range(4):
        failed = cli(tmp_path, "verify", "task-a", "--token", token)
        assert failed.returncode == 1
    assert json.loads(failed.stdout)["results"][0]["blocked"]
    assert _ok(tmp_path, "status")["workers"]["task-a"]["state"] == "released"
    assert "unblock task-a" in _ok(tmp_path, "next")["next"]
    _denied(tmp_path, "claim", "--worker", "replacement")
    _ok(tmp_path, "unblock", "task-a", "--reason", "identified incorrect fixture")
    _denied(tmp_path, "report", "task-a", "--token", token, "--state", "running")
    assert _ok(tmp_path, "claim", "--worker", "replacement")["task"] == "task-a"


def test_recursive_boundaries_reserve_nested_files(tmp_path: Path) -> None:
    pkg = _parallel_repo(tmp_path)
    spec, tasks = pkg / "spec.md", pkg / "tasks.md"
    spec.write_text(spec.read_text().replace("## Scope", "## Scope\n- in: src/**"))
    tasks.write_text(
        tasks.read_text()
        .replace("boundary: a.py", "boundary: a.py, new:src/**/config.py")
        .replace("boundary: b.py", "boundary: b.py, new:src/a/b/config.py")
    )
    _ok(tmp_path, "plan-go")
    assert _ok(tmp_path, "next")["parallel_wave"] == ["task-a"]
    _claim(tmp_path, "task-a", "main")
    _denied(tmp_path, "claim", "task-b", "--worker", "child")
    assert _ok(tmp_path, "next", "--task", "task-b")["status"] == "conflict"


def test_sibling_heartbeat_during_slow_verification(tmp_path: Path) -> None:
    pkg = _parallel_repo(tmp_path)
    tasks = pkg / "tasks.md"
    pause = "if test -f .git/slow; then touch .git/started; while test -f .git/slow; do sleep 0.05; done; fi; "
    tasks.write_text(tasks.read_text().replace("verify: `python3", f"verify: `{pause}python3", 1))
    _ok(tmp_path, "plan-go")
    a = _claim(tmp_path, "task-a", "main")
    b = _claim(tmp_path, "task-b", "child")
    (tmp_path / "a.py").write_text("A = 1\n")
    flag = tmp_path / ".git/slow"
    flag.touch()
    with ThreadPoolExecutor(max_workers=2) as pool:
        verify = pool.submit(_ok, tmp_path, "verify", "task-a", "--token", a)
        try:
            deadline = time.monotonic() + 10
            while not (tmp_path / ".git/started").exists():
                assert time.monotonic() < deadline and not verify.done()
                time.sleep(0.05)
            heartbeat = pool.submit(_report, tmp_path, "task-b", b, "running", "--note", "still working")
            heartbeat.result(timeout=5)
            assert not verify.done()
            assert _ok(tmp_path, "status")["workers"]["task-b"]["note"] == "still working"
        finally:
            flag.unlink()
        assert verify.result()["ready"]
    assert _ok(tmp_path, "next")["workers"]["task-b"]["token"] == b


def test_parallel_reports_survive_restart_and_amendment_fences_old_token(tmp_path: Path) -> None:
    _parallel_repo(tmp_path)
    _ok(tmp_path, "plan-go")
    a, b = (_claim(tmp_path, task, task) for task in ("task-a", "task-b"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(_report, tmp_path, "task-a", a, "running", "--worker", "thread-1", "--note", "testing")
        two = pool.submit(_report, tmp_path, "task-b", b, "blocked", "--source", "worker-b")
        one.result()
        two.result()
    _report(tmp_path, "task-a", a, "running")
    workers = _ok(tmp_path, "status")["workers"]
    assert workers["task-a"]["note"] == "testing" and workers["task-a"]["worker"] == "thread-1"
    assert workers["task-b"]["state"] == "blocked"
    assert "source mismatch" in cli(tmp_path, "verify", "task-b", "--token", b, "--from", "other").stderr
    change = tmp_path / ".git/revision.md"
    change.write_text(
        "- [ ] Verify updated A\n  - id: task-a\n  - boundary: a.py\n  - verify: `grep -qx 'A = 1' a.py`\n"
    )
    _ok(tmp_path, "plan-amend", "--revise", "--file", str(change), "--by", "V2")
    _denied(tmp_path, "report", "task-a", "--token", a, "--state", "submitted")
    assert _ok(tmp_path, "claim", "--worker", "new")["task"] == "task-a"
    assert _ok(tmp_path, "next")["workers"]["task-b"]["token"] == b
