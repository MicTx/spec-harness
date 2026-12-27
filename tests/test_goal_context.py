"""The outcome and binding constraints survive handoffs without replaying the proposed fix."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import route

from tests.v3_support import SCRIPTS, cli, make_package, repo

sys.path.insert(0, str(SCRIPTS.parent / "hooks"))
from spec_hook import handle  # noqa: E402

GOAL = "Prevent duplicate exports"
OUTCOME = "超时重试后只生成一份文件"
CONSTRAINTS = "Keep API v1: CSV | JSON"
SUGGESTION = "Maybe disable double clicks"


def _draft(root: Path) -> Path:
    repo(root)
    path = make_package(root) / "spec.md"
    source = path.read_text().replace("## Goal", "## Background\n- goal: stale\n- constraints: stale\n## Goal")
    source = source.replace("Change the fixture value", GOAL).replace("Test v3", SUGGESTION)
    path.write_text(source.replace("The command passes", f"{OUTCOME}\n- constraints: {CONSTRAINTS}"))
    return path


def _json(root, *args):
    result = cli(root, *args)
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def _text(root, *args):
    return subprocess.check_output([sys.executable, str(SCRIPTS / "spec.py"), *args], cwd=root, text=True)


def _assert_context(text):
    for field in (GOAL, OUTCOME, CONSTRAINTS):
        assert text.count(field) == 1, text
    assert SUGGESTION not in text and "stale" not in text


def test_only_goal_section_drives_cli_handoffs(tmp_path):
    _draft(tmp_path)
    assert _json(tmp_path, "next")["done_means"] == OUTCOME
    assert _json(tmp_path, "plan-go")["next"]["constraints"] == CONSTRAINTS
    for args in (("next",), ("status",), ("next", "--task", "task-value"), ("review", "--context")):
        card = _json(tmp_path, *args)
        # Keep the established goal shape of each CLI surface.
        assert card["goal"] == (GOAL if "--task" in args else f"goal: {GOAL}")
        assert card["done_means"] == OUTCOME and card["constraints"] == CONSTRAINTS
        assert SUGGESTION not in json.dumps(card)
        text = _text(tmp_path, *args)
        _assert_context(text)
        if "--context" in args:
            assert "C1 Fixture works" in text
        elif "--task" not in args:
            assert len(text.rstrip()) <= route.BRIEF_BUDGET


def test_draft_refresh_and_compact_keep_the_latest_outcome(tmp_path):
    path = _draft(tmp_path)
    event = {"cwd": str(tmp_path), "session_id": "planning"}
    _assert_context(handle("prompt", event).context)
    assert not handle("prompt", event).context
    path.write_text(path.read_text().replace(OUTCOME, "A revised outcome"))
    assert "A revised outcome" in handle("prompt", event).context
    path.write_text(path.read_text().replace("A revised outcome", OUTCOME))
    _json(tmp_path, "plan-go")
    handle("pre_compact", dict(event, pending=["Constraints: stale", "Done when: stale", "retain this clue"]))
    context = handle("start", dict(event, source="compact")).context
    _assert_context(context)
    assert "retain this clue" in context and len(context) <= route.BRIEF_BUDGET
    _json(tmp_path, "verify", "task-value")
    followup = handle("stop", event)
    assert followup.block and "spec.py check" in followup.reason
    _assert_context(followup.reason)


@pytest.mark.parametrize("field", ("goal", "done means", "constraints"))
def test_ambiguous_fields_cannot_freeze(tmp_path, field):
    path = _draft(tmp_path)
    path.write_text(path.read_text().replace("## Goal\n", f"## Goal\n- {field}: another value\n"))
    result = cli(tmp_path, "plan-lint", "--static")
    assert result.returncode == 1
    assert any(gap["rule"] == "PLAN-004" and field in gap["detail"] for gap in json.loads(result.stdout)["gaps"])


def test_second_goal_section_is_not_a_silent_override(tmp_path):
    path = _draft(tmp_path)
    path.write_text(path.read_text() + "\n## Goal\n- constraints: Drop API v1\n")
    result = cli(tmp_path, "plan-go")
    assert result.returncode == 1
    assert any(gap["rule"] == "PLAN-004" and "Goal" in gap["detail"] for gap in json.loads(result.stdout)["gaps"])
    assert "frozen:" not in path.read_text()


def test_changed_constraints_cannot_redirect_a_worker_or_reviewer(tmp_path):
    path = _draft(tmp_path)
    _json(tmp_path, "plan-go")
    original = path.read_text()
    path.write_text(original.replace(CONSTRAINTS, "Drop API v1"))
    card = _json(tmp_path, "next")
    assert card["state"] == "check-failed" and card["gate"]["action"]["action"] == "restore-plan"
    assert not card["ready"] and "Drop API v1" not in json.dumps(card)
    for args in (("next", "--task", "task-value"), ("review", "--context"), ("review", "--pass", "--by", "r", "ok")):
        result = cli(tmp_path, *args)
        assert result.returncode == 1 and "problem definition changed" in result.stderr
    path.write_text(original)
    assert _json(tmp_path, "next")["state"] == "run"


def test_long_goal_fields_stay_bounded_and_do_not_hide_the_action(tmp_path):
    path = _draft(tmp_path)
    source = path.read_text()
    for field in (GOAL, OUTCOME, CONSTRAINTS):
        source = source.replace(field, field + "\x1b" + "x" * 1200)
    path.write_text(source)
    _json(tmp_path, "plan-go")
    brief = handle("start", {"cwd": str(tmp_path), "source": "compact"}).context
    _assert_context(brief)
    assert len(brief) <= route.BRIEF_BUDGET and "\x1b" not in brief
    assert "Next: task-value" in brief and "verify: test -f app.py" in brief
    assert _json(tmp_path, "next")["done_means"].endswith("x" * 1200)


@pytest.mark.parametrize("done", [None, OUTCOME])
def test_quick_deduplicates_implicit_success_without_losing_explicit_outcome(tmp_path, done):
    repo(tmp_path)
    flags = ("--done", done) if done else ()
    _json(tmp_path, "quick", GOAL, *flags, "--path", "app.py", "--verify", "test -s app.py")
    assert _json(tmp_path, "next")["done_means"] == (done or GOAL)
    brief = _text(tmp_path, "next")
    assert brief.count(GOAL) == 1 and (OUTCOME in brief) == bool(done)


def test_busy_brief_keeps_the_outcome_ahead_of_worker_notes_and_advisory_clues():
    card = dict(
        slug="busy",
        state="run",
        task={"id": "task-retry", "title": "Investigate retry", "verify": "python3 test_exports.py"},
        workers={f"task-{i}": dict(worker=f"agent-{i}", state="running", note="n" * 300) for i in range(12)},
        parallel_wave=["task-retry", "task-ui"],
        goal=f"goal: {GOAL}",
        done_means=OUTCOME,
        constraints=CONSTRAINTS,
        failures=["Retry failed " + "f" * 300],
        recovery={"pending": ["advisory" * 20] * 5},
    )
    brief = route.render_brief(card, route.BRIEF_BUDGET)
    _assert_context(brief)
    for anchor in ("Next: task-retry", "python3 test_exports.py", "Retry failed", "Parallel: task-retry", "agent-0"):
        assert anchor in brief
    assert len(brief) <= route.BRIEF_BUDGET


def test_failed_attempt_preserves_outcome_and_constraints_once(tmp_path):
    path = _draft(tmp_path)
    tasks = path.parent / "tasks.md"
    tasks.write_text(tasks.read_text().replace("test -f app.py", "grep -qx 'VALUE = 0' app.py"))
    _json(tmp_path, "plan-go")
    (tmp_path / "app.py").write_text("VALUE = 2\n")
    assert cli(tmp_path, "verify", "task-value").returncode == 1
    reason = handle("stop", {"cwd": str(tmp_path)}).reason
    _assert_context(reason)
    assert "C1 Fixture works" in reason and "Next: task-value" in reason and "runs.jsonl" in reason
    assert len(reason) <= route.BRIEF_BUDGET
