from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

from tests.v3_support import SCRIPTS, SLUG, cli, git, repo

sys.path.insert(0, str(SCRIPTS))
import gitx  # noqa: E402
import ledger  # noqa: E402
import package  # noqa: E402
import pkg_parse  # noqa: E402
import route  # noqa: E402


def _parallel_repo(root: Path, *, overlap: bool = False, depend: bool = False) -> Path:
    repo(root)
    (root / "a.py").write_text("A = 0\n", encoding="utf-8")
    (root / "b.py").write_text("B = 0\n", encoding="utf-8")
    (root / "shared.py").write_text("L1 = 0\nL2 = 0\nL3 = 0\nL4 = 0\nL5 = 0\n", encoding="utf-8")
    git(root, "add", "a.py", "b.py", "shared.py")
    git(root, "commit", "-qm", "seed parallel files")

    pkg = root / ".spec" / "specs" / SLUG
    pkg.mkdir(parents=True)
    (pkg / "spec.md").write_text(
        f"""# Parallel Fixture
<!-- spec-format: 3 -->
## Goal
- goal: Update modules A and B independently
- literal ask: Parallel execution fixture
- done means: Both modules report updated values
## Charter
- V1 priority: quality > maintainability > speed > cost | card
- V2 scope: adjacent-fixes | charter.md
- V3 verification: project | charter.md
- V4 finish: commit | charter.md
- V5 dependencies: none-new | charter.md
- V6 compatibility: break-ok | charter.md
- V7 blocked: park-and-continue | charter.md
## Scope
- in: a.py
- in: b.py
- in: shared.py
- in: tests/**
- out: publication
## Assumptions
- A1 | modules exist | probe: `test -f a.py` | CONFIRMED
## Forks
- F1 | when: publication | a) park b) publish | pick: a | by: user current | reversal: irreversible
## Criteria
- C1 | Module A updated | task-a
- C2 | Module B updated | task-b
## Decisions
## Parked
## Binding
- branch: `spec/{SLUG}`
""",
        encoding="utf-8",
    )
    b_boundary = "a.py, b.py" if overlap else "b.py"
    b_dep = "  - depends-on: task-a\n" if depend else ""
    (pkg / "tasks.md").write_text(
        f"""- [ ] Update module A
  - id: task-a
  - boundary: a.py
  - verify: `python3 -B -c "ns={{}}; exec(open('a.py').read(), ns); assert ns['A'] == 1"`
  - expect: red

- [ ] Update module B
  - id: task-b
  - boundary: {b_boundary}
{b_dep}  - verify: `python3 -B -c "ns={{}}; exec(open('b.py').read(), ns); assert ns['B'] == 2"`
  - expect: red
""",
        encoding="utf-8",
    )
    return pkg


def _run_text(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "spec.py"), "--root", str(root), *args],
        cwd=root,
        capture_output=True,
        text=True,
    )


def _new_worktree(root: Path, dest: Path, ref: str = "HEAD") -> Path:
    git(root, "worktree", "add", "--detach", str(dest), ref)
    git(dest, "config", "user.email", "worker@example.invalid")
    git(dest, "config", "user.name", "Worker")
    return dest


def test_glob_overlap_and_parallel_waves() -> None:
    assert pkg_parse.glob_overlap("src/a.py", "src/a.py")
    assert pkg_parse.glob_overlap("new:src/a.py", "src/a.py")
    assert pkg_parse.glob_overlap("src", "src/sub/a.py")
    assert pkg_parse.glob_overlap("src/**/*.py", "src/sub/mod.py")
    assert pkg_parse.glob_overlap("src/*.py", "src/foo.py")
    assert not pkg_parse.glob_overlap("src/a.py", "src/b.py")
    assert not pkg_parse.glob_overlap("pkg_a/**", "pkg_b/**")
    assert not pkg_parse.glob_overlap("*.py", "*.md")

    tasks = pkg_parse.parse_tasks(
        """- [ ] T1
  - id: t1
  - boundary: a.py
  - verify: `true`

- [ ] T2
  - id: t2
  - boundary: a.py, src/**
  - verify: `true`

- [ ] T3
  - id: t3
  - boundary: b.py
  - verify: `true`
"""
    )
    waves, conflicts = pkg_parse.parallel_waves(tasks)
    assert waves == [["t1", "t3"], ["t2"]]
    assert conflicts["t1"] == ["t2"]
    assert conflicts["t2"] == ["t1"]
    assert conflicts["t3"] == []


def test_plan_lint_overlap_warning_and_probe_retention(tmp_path: Path) -> None:
    pkg = _parallel_repo(tmp_path, overlap=True, depend=False)
    lint = cli(tmp_path, "plan-lint")
    assert lint.returncode == 0, lint.stderr
    data = json.loads(lint.stdout)
    assert data["ready"] is True
    warnings = [g for g in data["gaps"] if g["rule"] == "PLAN-002" and g.get("severity") == "warning"]
    assert warnings
    # Baseline probe still ran despite PLAN-002 warning.
    assert sorted(data["durations"]) == ["task-a", "task-b"]

    # If an expect: red probe unexpectedly passes green, PLAN-001 still blocks readiness even with PLAN-002 warning.
    (tmp_path / "a.py").write_text("A = 1\n", encoding="utf-8")
    lint_fail = cli(tmp_path, "plan-lint")
    assert lint_fail.returncode == 1
    assert any(g["rule"] == "PLAN-001" for g in json.loads(lint_fail.stdout)["gaps"])

    # Adding depends-on removes the overlap warning between dependent tasks.
    (tmp_path / "a.py").write_text("A = 0\n", encoding="utf-8")
    (pkg / "tasks.md").write_text(
        (pkg / "tasks.md")
        .read_text(encoding="utf-8")
        .replace("  - boundary: a.py, b.py\n", "  - boundary: a.py, b.py\n  - depends-on: task-a\n"),
        encoding="utf-8",
    )
    clean_lint = cli(tmp_path, "plan-lint", "--static")
    assert clean_lint.returncode == 0
    assert json.loads(clean_lint.stdout)["gaps"] == []


def test_next_parallel_wave_brief_and_task_brief(tmp_path: Path) -> None:
    _parallel_repo(tmp_path)
    assert cli(tmp_path, "plan-go").returncode == 0

    nxt = json.loads(cli(tmp_path, "next").stdout)
    assert nxt["parallel_wave"] == ["task-a", "task-b"]
    by_id = {card["id"]: card for card in nxt["ready_tasks"]}
    assert set(by_id) == {"task-a", "task-b"}
    assert by_id["task-a"]["conflicts_with"] == []
    assert by_id["task-a"]["criteria"] == [{"id": "C1", "text": "Module A updated"}]

    brief = route.render_brief(nxt, route.BRIEF_BUDGET)
    assert len(brief) <= route.BRIEF_BUDGET
    assert "Parallel: task-a, task-b (next --task <id>; verify <id> --from <dir|rev>)" in brief

    # Single ready task must not render Parallel: line.
    serial_nxt = dict(nxt, parallel_wave=["task-a"])
    assert "Parallel:" not in route.render_brief(serial_nxt, route.BRIEF_BUDGET)

    tb_json = json.loads(cli(tmp_path, "next", "--task", "task-b").stdout)
    assert tb_json["id"] == "task-b"
    assert tb_json["status"] == "ready"
    assert tb_json["boundary"] == ["b.py"]
    assert tb_json["land_command"] == "spec.py verify task-b --from <worker-dir-or-rev>"

    tb_text = _run_text(tmp_path, "next", "--task", "task-b")
    assert tb_text.returncode == 0
    assert "Task task-b" in tb_text.stdout
    assert "Boundary (edit ONLY these paths" in tb_text.stdout
    assert "Land: spec.py verify task-b --from <worker-dir-or-rev>" in tb_text.stdout

    missing = cli(tmp_path, "next", "--task", "task-missing")
    assert missing.returncode == 1
    assert "unknown task id: task-missing" in missing.stderr


def test_verify_from_worktree_dual_workers_and_check_archive(tmp_path: Path) -> None:
    pkg = _parallel_repo(tmp_path)
    assert cli(tmp_path, "plan-go").returncode == 0

    wt_a = _new_worktree(tmp_path, tmp_path / ".workers" / "a")
    wt_b = _new_worktree(tmp_path, tmp_path / ".workers" / "b")
    # Worker A commits inside its worktree; Worker B leaves uncommitted edits.
    (wt_a / "a.py").write_text("A = 1\n", encoding="utf-8")
    git(wt_a, "add", "a.py")
    git(wt_a, "commit", "-qm", "worker a")
    (wt_b / "b.py").write_text("B = 2\n", encoding="utf-8")

    res_a = cli(tmp_path, "verify", "task-a", "--from", str(wt_a))
    assert res_a.returncode == 0, res_a.stderr
    res_b = cli(tmp_path, "verify", "task-b", "--from", str(wt_b))
    assert res_b.returncode == 0, res_b.stderr

    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "A = 1\n"
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "B = 2\n"
    rows = [r for r in package.runs(pkg) if r.get("kind") == "run"]
    assert [r["source"] for r in rows] == [str(wt_a), str(wt_b)]
    assert all(r["checkpoint"] for r in rows)

    checked = cli(tmp_path, "check")
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["passed"] is True


def test_verify_from_rev_and_separate_clone_after_sibling_commit(tmp_path: Path) -> None:
    _parallel_repo(tmp_path)
    assert cli(tmp_path, "plan-go").returncode == 0

    # Clone B before task-a lands (simulates isolated clone / workspace: "branch").
    clone_b = tmp_path / ".spec" / "worktrees" / "clone-b"
    subprocess.run(["git", "clone", "-q", str(tmp_path), str(clone_b)], check=True)
    git(clone_b, "config", "user.email", "clone@example.invalid")
    git(clone_b, "config", "user.name", "Clone")

    # Worker A lands via a branch revision ref.
    base_head = gitx.head(tmp_path)
    wt_a = _new_worktree(tmp_path, tmp_path / ".spec" / "worktrees" / "wt-a")
    git(wt_a, "checkout", "-qb", "worker/a", base_head)
    (wt_a / "a.py").write_text("A = 1\n", encoding="utf-8")
    git(wt_a, "add", "a.py")
    git(wt_a, "commit", "-qm", "worker a rev")
    assert cli(tmp_path, "verify", "task-a", "--from", "worker/a").returncode == 0

    # Clone B commits in isolation against the pre-landing base HEAD and lands cleanly.
    (clone_b / "b.py").write_text("B = 2\n", encoding="utf-8")
    git(clone_b, "add", "b.py")
    git(clone_b, "commit", "-qm", "clone b")
    res_b = cli(tmp_path, "verify", "task-b", "--from", str(clone_b))
    assert res_b.returncode == 0, res_b.stderr
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "B = 2\n"


def test_verify_from_fail_closed_and_clean_root_on_failure(tmp_path: Path) -> None:
    pkg = _parallel_repo(tmp_path)
    assert cli(tmp_path, "plan-go").returncode == 0

    # 1) Out-of-boundary change in worker fails closed without touching root or recording run.
    wt_bad = _new_worktree(tmp_path, tmp_path / ".spec" / "worktrees" / "wt-bad")
    (wt_bad / "a.py").write_text("A = 1\n", encoding="utf-8")
    (wt_bad / "b.py").write_text("B = 999\n", encoding="utf-8")
    bad = cli(tmp_path, "verify", "task-a", "--from", str(wt_bad))
    assert bad.returncode == 1
    assert "outside task boundary" in bad.stderr
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "A = 0\n"
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "B = 0\n"

    # 2) Failing verify in candidate tree keeps package root clean and records source + directive.
    wt_fail = _new_worktree(tmp_path, tmp_path / ".spec" / "worktrees" / "wt-fail")
    (wt_fail / "a.py").write_text("A = 99\n", encoding="utf-8")
    fail_res = cli(tmp_path, "verify", "task-a", "--from", str(wt_fail))
    assert fail_res.returncode == 1
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "A = 0\n"
    assert gitx.dirty_paths(tmp_path) == []
    last_run = [r for r in package.runs(pkg) if r.get("kind") == "run"][-1]
    assert last_run["source"] == str(wt_fail)
    assert last_run["exit"] != 0
    assert last_run["directive"]

    # 3) Sibling task-b still lands cleanly.
    wt_b = _new_worktree(tmp_path, tmp_path / ".spec" / "worktrees" / "wt-b")
    (wt_b / "b.py").write_text("B = 2\n", encoding="utf-8")
    assert cli(tmp_path, "verify", "task-b", "--from", str(wt_b)).returncode == 0


def test_verify_from_three_way_merge_and_conflict(tmp_path: Path) -> None:
    repo(tmp_path)
    (tmp_path / "shared.py").write_text("TOP = 0\nMID = 0\nBOT = 0\n", encoding="utf-8")
    git(tmp_path, "add", "shared.py")
    git(tmp_path, "commit", "-qm", "seed shared")

    pkg = tmp_path / ".spec" / "specs" / SLUG
    pkg.mkdir(parents=True)
    (pkg / "spec.md").write_text(
        f"""# Merge Fixture
<!-- spec-format: 3 -->
## Goal
- goal: Merge disjoint edits in shared.py
- literal ask: 3-way merge test
- done means: Both constants updated
## Charter
- V1 priority: quality > maintainability > speed > cost | card
- V2 scope: adjacent-fixes | charter.md
- V3 verification: project | charter.md
- V4 finish: commit | charter.md
- V5 dependencies: none-new | charter.md
- V6 compatibility: break-ok | charter.md
- V7 blocked: park-and-continue | charter.md
## Scope
- in: shared.py
- out: publication
## Assumptions
- A1 | shared exists | probe: `test -f shared.py` | CONFIRMED
## Forks
- F1 | when: publication | a) park b) publish | pick: a | by: user current | reversal: irreversible
## Criteria
- C1 | TOP updated | task-top
- C2 | BOT updated | task-bot
## Decisions
## Parked
## Binding
- branch: `spec/{SLUG}`
""",
        encoding="utf-8",
    )
    (pkg / "tasks.md").write_text(
        """- [ ] Update TOP
  - id: task-top
  - boundary: shared.py
  - verify: `python3 -B -c "ns={}; exec(open('shared.py').read(), ns); assert ns['TOP'] == 1"`

- [ ] Update BOT
  - id: task-bot
  - boundary: shared.py
  - verify: `python3 -B -c "ns={}; exec(open('shared.py').read(), ns); assert ns['BOT'] == 2"`
""",
        encoding="utf-8",
    )
    assert cli(tmp_path, "plan-go").returncode == 0
    wt_top = _new_worktree(tmp_path, tmp_path / ".spec" / "worktrees" / "wt-top")
    wt_bot = _new_worktree(tmp_path, tmp_path / ".spec" / "worktrees" / "wt-bot")
    wt_conflict = _new_worktree(tmp_path, tmp_path / ".spec" / "worktrees" / "wt-conflict")

    (wt_top / "shared.py").write_text("TOP = 1\nMID = 0\nBOT = 0\n", encoding="utf-8")
    (wt_bot / "shared.py").write_text("TOP = 0\nMID = 0\nBOT = 2\n", encoding="utf-8")
    (wt_conflict / "shared.py").write_text("TOP = 9\nMID = 0\nBOT = 0\n", encoding="utf-8")

    # Non-conflicting TOP + BOT edits 3-way merge cleanly.
    assert cli(tmp_path, "verify", "task-top", "--from", str(wt_top)).returncode == 0
    # Conflict on TOP aborts cleanly without mutating shared.py.
    conf = cli(tmp_path, "verify", "task-bot", "--from", str(wt_conflict))
    assert conf.returncode == 1
    assert "merge conflict" in conf.stderr
    assert (tmp_path / "shared.py").read_text(encoding="utf-8") == "TOP = 1\nMID = 0\nBOT = 0\n"
    # Non-conflicting BOT still lands via 3-way merge.
    assert cli(tmp_path, "verify", "task-bot", "--from", str(wt_bot)).returncode == 0
    assert (tmp_path / "shared.py").read_text(encoding="utf-8") == "TOP = 1\nMID = 0\nBOT = 2\n"


def test_verify_from_cli_validation_errors(tmp_path: Path) -> None:
    _parallel_repo(tmp_path)
    assert cli(tmp_path, "plan-go").returncode == 0
    wt_clean = _new_worktree(tmp_path, tmp_path / ".spec" / "worktrees" / "wt-clean")

    assert "--from requires exactly one task id" in cli(tmp_path, "verify", "--all", "--from", str(wt_clean)).stderr
    r_two = cli(tmp_path, "verify", "task-a", "task-b", "--from", str(wt_clean))
    assert "--from requires exactly one task id" in r_two.stderr
    assert "cannot be the package root" in cli(tmp_path, "verify", "task-a", "--from", str(tmp_path)).stderr
    assert "no changes found" in cli(tmp_path, "verify", "task-a", "--from", str(wt_clean)).stderr

    # Dirty boundary in package root blocks --from landing.
    (tmp_path / "a.py").write_text("A = 1\n", encoding="utf-8")
    dirty_err = cli(tmp_path, "verify", "task-a", "--from", str(wt_clean)).stderr
    assert "uncommitted changes inside task boundary" in dirty_err


def test_atomic_write_text_and_package_lock(tmp_path: Path) -> None:
    repo(tmp_path)
    target = tmp_path / "sub" / "state.json"
    ledger.atomic_write_text(target, '{"ok": 1}\n')
    assert target.read_text(encoding="utf-8") == '{"ok": 1}\n'
    assert [p.name for p in target.parent.iterdir()] == ["state.json"]

    link = tmp_path / "link.json"
    link.symlink_to(target)
    try:
        ledger.atomic_write_text(link, "{}\n")
    except ValueError as exc:
        assert "symlink" in str(exc)
    else:
        raise AssertionError("expected symlink rejection")

    order: list[str] = []

    def hold(label: str) -> None:
        with gitx.package_lock(tmp_path, SLUG):
            order.append(f"{label}:enter")
            time.sleep(0.05)
            order.append(f"{label}:exit")

    t1 = threading.Thread(target=hold, args=("t1",))
    t2 = threading.Thread(target=hold, args=("t2",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert order in (["t1:enter", "t1:exit", "t2:enter", "t2:exit"], ["t2:enter", "t2:exit", "t1:enter", "t1:exit"])
