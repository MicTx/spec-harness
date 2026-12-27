"""Read-only next-action projection for CLI and host hooks."""

from __future__ import annotations

import os
from pathlib import Path

import charter
import coordination
import gate
import gitx
import local_evidence
from memory import GOAL_LABELS, last_failures, progress_tuple, snapshot_pending, snapshot_read

# isort: off
from package import HANDOFF_CHOICES, HANDOFF_ID, PARK_CHOICES, criteria_status, delivery_receipt, effective_finish
from package import extract_branch, frozen_charter, gate_actions, goal_error, goal_fields, handoff_completed
from package import latest_gate, latest_runs
from package import package_baseline, package_dir, package_kind, parallel_waves, park_decisions, pending_parked
from package import read_archived_package, read_package, ready_tasks, repair_origin, resolve_archived_slug, resolve_slug
from package import runs, task_records, tree_fingerprint, worktree_packages, worktree_receipt
# isort: on

STAGE_FOR_STATE = {
    "plan": "plan",
    "run": "run",
    "deliver": "check",
    "check-failed": "check",
    "stalled": "run",
    "parked-only": "plan",
    "push": "push",
    "delivered": "done",
    "elsewhere": "run",
}

VERIFY_TRUNCATION_NOTE = "[verify truncated; run spec.py next --json]"
VERIFY_BRIEF_LIMIT = 120
BRIEF_BUDGET = 900

RECOVERY_PENDING_LIMIT = 5
RECOVERY_DIRECTIVE_LIMIT = 400
UNBOUND_NEXT = "No package binds this branch. Run /spec <goal> to plan one; spec.py list has the inventory."
UNPACKAGED_NEXT = "Clean task debris, sync affected docs, verify and commit by topic, then run spec.py push --prepared."


def _gate_action(item: dict) -> str:
    subject = _single_line(item.get("subject"), 80)
    return {
        "bound-worktree": f"Use the package's bound worktree ({subject}); do not move user changes.",
        "restore-plan": "Restore the frozen plan or apply an authorized amendment before verifying.",
        "isolate-change": f"Inspect ownership of {subject}; leave user changes intact and isolate the delivery.",
        "fix-verify": f"Investigate and fix the failing verify for {subject} within its task boundary.",
        "unblock": f'Investigate {subject}; then use spec.py unblock {subject} --reason "<new evidence>".',
        "run-review": "Run an independent review with spec.py review --context, then record --pass or --fail.",
        "run-task": f"Implement and verify {subject}.",
        "plan": "Restore or update the plan to match the package charter.",
        "inspect": "Inspect what mutated the tree during verification and clean/scope it.",
        "inspect-delivery": "Inspect the delivery failure details and resolve within the charter.",
    }.get(item.get("action"), "Inspect the recorded delivery evidence and repair within the charter.")


def _single_line(value: object, limit: int) -> str:
    """Render untrusted ledger text as bounded, single-line prose."""
    if not isinstance(value, str):
        return ""
    cleaned = "".join(char if char.isprintable() else " " for char in value)
    return _truncate_line(" ".join(cleaned.split()), limit)


def goal_context(spec: str, baseline: dict, *, labelled: bool = True) -> dict:
    """Preserve the CLI's labelled goal and the worker's plain goal without echoing the raw ask."""
    if error := goal_error(spec, baseline):
        raise ValueError(error)
    fields = goal_fields(spec)
    goal = fields.get("goal", "")
    title = f"goal: {goal}" if labelled and goal else goal
    return dict(goal=title, done_means=fields.get("done means", ""), constraints=fields.get("constraints", ""))


def goal_lines(card: dict, limit: int | None = None, *, labelled: bool = True) -> list[str]:
    fields = {key: card.get(key) or "" for key in GOAL_LABELS}
    if labelled:
        fields["goal"] = fields["goal"].removeprefix("goal: ")
    if fields["done_means"] == fields["goal"]:
        del fields["done_means"]
    return [f"{GOAL_LABELS[k]}: {_single_line(v, limit or len(v))}" for k, v in fields.items() if v]


def _latest_failed_run(package: Path, task_id: str, command: str = "") -> dict:
    record = latest_runs(package).get(task_id, {})
    return record if record.get("exit") not in (None, 0) and record.get("cmd") in (None, "", command) else {}


def _recovery_projection(
    package: Path, *, task: dict | None, blocked: list[dict], final_failed: dict | None = None
) -> dict:
    """Project pending clues for the ready task and current failure directives."""
    recovery: dict = {"pending": snapshot_pending(package, task)}
    source = task or (blocked[0] if blocked else final_failed)
    if source:
        record = _latest_failed_run(package, source["id"], source.get("verify", ""))
        directive = _single_line(record.get("directive"), RECOVERY_DIRECTIVE_LIMIT)
        if directive:
            recovery["directive"] = directive
            recovery["task"] = source["id"]
        if record:
            recovery["evidence"] = f".spec/specs/{package.name}/runs.jsonl"
            if not task and not blocked and final_failed:
                recovery["task"] = source["id"]
                recovery["final_failed"] = True
    if blocked:
        recovery["blocked"] = [item["id"] for item in blocked]
    return recovery


def _reset_recommended(package: Path, state: str, row_count: int) -> bool:
    if state not in {"run", "deliver", "check-failed"}:
        return False
    try:
        threshold = int(os.environ.get("SPEC_RESET_THRESHOLD", "6").strip())
    except ValueError:
        threshold = 6
    starts = snapshot_read(package).get("turn_started")
    if threshold <= 0 or not isinstance(starts, dict) or not starts:
        return False
    start = list(starts.values())[-1]
    if type(start) is not int or not (0 <= start <= row_count):
        return False
    churn = sum(
        1
        for r in runs(package)[start:]
        if r.get("kind", "run") == "run" and (bool(r.get("checkpoint")) or r.get("exit") not in (None, 0))
    )
    return churn >= threshold


def decide(root: Path, slug: str | None = None) -> dict:
    selected = slug or resolve_slug(root)
    package, spec, tasks = read_package(root, selected)
    records = task_records(package, tasks)
    baseline = package_baseline(package)
    frozen = bool(baseline)
    head = gitx.head(root)
    ledger = latest_gate(package) if frozen else {}
    active_gate = latest_gate(package, execution=True) if ledger.get("probe") else ledger
    fp = tree_fingerprint(root) if frozen and (ledger or active_gate) else ""
    workers = coordination.snapshot(package, records) if frozen else {}
    ready = [t for t in ready_tasks(records) if coordination.available(t, workers)] if frozen else []
    try:
        goal = goal_context(spec, baseline)
    except ValueError as exc:
        goal = {}
        ledger = {"findings": [gate.finding("plan-integrity", str(exc), action="restore-plan")]}
    if frozen:
        try:
            bound = extract_branch(spec)
        except ValueError:
            bound = "the recorded branch"
        if gitx.branch(root) != bound:
            issue = gate.finding("branch-binding", f"branch binding: expected {bound}", bound, action="bound-worktree")
            ledger = {"findings": [issue]}
    parked = pending_parked(package, spec)
    finish, requested = effective_finish(package, spec)
    quick = finish == "worktree"
    if (
        active_gate.get("head") == head
        and active_gate.get("tree_fp") in (None, fp)
        and finish == requested
        and any(item.get("code") == "handoff-blocked" for item in active_gate.get("findings", []))
    ):
        problem = next(item for item in active_gate["findings"] if item["code"] == "handoff-blocked")
        status = "waiting" if park_decisions(package).get(HANDOFF_ID, {}).get("choice") == "wait" else "open"
        parked.append(dict(id=HANDOFF_ID, text=problem["detail"], status=status))
    if ledger.get("head") and (ledger["head"] != head or (ledger.get("tree_fp") and ledger["tree_fp"] != fp)):
        ledger = {}
    if (
        ledger.get("probe")
        and ledger.get("passed")
        and active_gate.get("head") == head
        and active_gate.get("passed") is False
        and active_gate.get("tree_fp") in (None, fp)
    ):
        ledger = active_gate
    unfinished = {task.id for task in records if not task.checked}
    actions = [
        item
        for item in gate_actions(ledger)
        if item["code"] not in {"evidence-refresh", "recovery-exhausted", "ui-proof", "ui-heuristic"}
        and (item["action"] != "run-task" or item["subject"] in unfinished)
        and (item["action"] != "choose-handoff" or finish == requested)
    ]
    primary = actions[0] if actions else None
    evidence_failures = last_failures(package)
    latest = criteria_status(spec, package, records)
    progress = progress_tuple(package, head, sum(task.checked for task in records))
    gate_failures = [item["detail"] for item in actions] if "findings" in ledger else ledger.get("errors", [])
    decision_only = (
        parked
        and (not primary or primary["owner"] == "user")
        and not (evidence_failures or any(task.blocked for task in records))
    )
    if not frozen:
        state = "plan"
    elif primary and (quick or primary["action"] in {"bound-worktree", "restore-plan", "isolate-change"}):
        state, ready = "check-failed", []
    elif ready or any(coordination.active(w) for w in workers.values()):
        state = "run"
    elif decision_only:
        state = "parked-only"
    elif primary or gate_failures and "findings" not in ledger:
        state = "check-failed"
    elif evidence_failures or not records or not all(t.checked for t in records):
        state = "stalled"
    else:
        state = "deliver"
    decisions = [
        dict(
            item,
            recommended="wait",
            options=[dict(id=k, consequence=v) for k, v in choices.items()],
            evidence=f".spec/specs/{selected}/runs.jsonl",
            attempted=active_gate.get("errors", []),
        )
        for item in parked
        if state == "parked-only" and item["status"] == "open"
        for choices in [HANDOFF_CHOICES if item["id"] == HANDOFF_ID else PARK_CHOICES]
    ]
    task = ready[0] if ready else None
    failures = [f"gate: {item}" for item in gate_failures] + evidence_failures
    blocked = [
        {"id": record.id, "verify": record.command} for record in records if record.blocked and not record.checked
    ]
    final_failed = None
    if frozen and not ready and not blocked:
        for record in records:
            if record.checked and record.command:
                latest_failure = _latest_failed_run(package, record.id, record.command)
                if latest_failure.get("final") is True:
                    final_failed = {"id": record.id, "verify": record.command}
                    break
    waves, conflicts = parallel_waves(ready) if ready else ([], {})
    ready_task_cards = [_card(package, t, latest, conflicts) for t in ready]
    result = dict(
        slug=selected,
        kind=package_kind(spec),
        repair_of=repair_origin(spec),
        state=state,
        stage=STAGE_FOR_STATE.get(state, "run"),
        **goal,
        task=_summary(task) if task else None,
        ready=[record.id for record in ready],
        parallel_wave=waves[0] if waves else [],
        ready_tasks=ready_task_cards,
        workers=workers,
        parked=parked,
        decisions=decisions[:4] if not ready else [],
        criteria=[{"id": k, "text": t, "task": tid, "passed": p} for k, t, tid, p in latest],
        failures=failures,
        gate=dict(
            passed=not gate_failures and not parked,
            errors=gate_failures,
            findings=ledger.get("findings", []),
            action=primary,
        ),
        progress=list(progress[:3]),
        progress_token=list(progress),
        reset_recommended=_reset_recommended(package, state, len(runs(package))),
    )
    result["recovery"] = _recovery_projection(
        package, task=result["task"], blocked=[] if ready else blocked, final_failed=final_failed
    )
    return result


def _task_next(brief: dict) -> str:
    """Keep the public CLI next action complete; only the brief abbreviates."""
    task = brief["task"]
    if brief.get("kind") == "quick":
        paths = ", ".join(path.removeprefix("new:") for path in task["boundary"])
        return f"Edit {paths} here, then run spec.py check."
    return f"{task['id']}: {task['title']}; verify: {task['verify']}"


def _blocked_next(brief: dict) -> str:
    blocked = (brief.get("recovery") or {}).get("blocked") or []
    if blocked:
        commands = "; ".join(f'spec.py unblock {item} --reason "<new evidence>"' for item in blocked[:3])
        ledger = f".spec/specs/{brief['slug']}/runs.jsonl"
        reason = f"Blocked without ready work: {commands}. Evidence ledger: {ledger}."
    else:
        reason = "Report the failure signature and change strategy; the task is blocked without new evidence."
    return reason + " Pick the recovery path yourself; only parked items reach the user."


def _next_for_state(brief: dict) -> str:
    if brief["task"]:
        return _task_next(brief)
    state, recovery = brief["state"], brief.get("recovery") or {}
    if state == "run":
        return "Review workers in spec.py status --json; land submitted work or recover blocked threads."
    if state == "deliver":
        return "Match the evidence to the intended outcome and constraints, then run spec.py check for delivery."
    if state == "parked-only":
        return (
            "Every ask carries its evidence ledger: attempts, recommendation, alternatives and consequences."
            if brief["decisions"]
            else "Keep delivery pending as requested; do not ask again."
        )
    if state == "check-failed":
        if not (item := brief["gate"].get("action")):
            first = _single_line(next(iter(brief["gate"]["errors"]), "delivery gate failed"), 100)
            return f"Recorded diagnostic ({first}); inspect with spec.py check --check-only."
        text = _gate_action(item)
        if item.get("action") == "unblock":
            return text + f" Then run spec.py verify {item.get('subject', '')}."
        return text + (" Then run spec.py check." if item.get("action") not in {"bound-worktree", "plan"} else "")
    if state == "stalled":
        if recovery.get("final_failed"):
            return f"Final verification failed for {recovery['task']}; fix it, then run spec.py check."
        return _blocked_next(brief)
    return (
        "Finish planning: run plan-lint, resolve gaps, then plan-go."
        if state == "plan"
        else "Inspect the package state and continue."
    )


def next_card(
    root: Path, slug: str | None = None, decision: dict | None = None, *, projection: dict | None = None
) -> dict:
    """Project once; a caller may reuse a decision or a finished card."""
    source = projection if projection is not None else decision
    if source is not None and source.get("next"):
        # Already a finished card: return a copy without recomputing anything.
        return dict(source)
    brief = dict(source) if source is not None else decide(root, slug)
    if not isinstance(brief.get("recovery"), dict):
        brief["recovery"] = _recovery_projection(
            package_dir(root, str(brief["slug"])), task=brief.get("task"), blocked=[]
        )
    brief["next"] = _next_for_state(brief)
    directive = (brief.get("recovery") or {}).get("directive")
    if isinstance(directive, str) and directive and "Last failure rung" not in brief["next"]:
        brief["next"] = f"{brief['next']} Last failure rung: {directive}"
    return brief


def _truncate_line(line: str, limit: int) -> str:
    return "" if limit <= 0 else line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def _brief_action(data: dict, limit: int) -> str:
    """Fit prose around an atomic command; never cut a shell command in half."""
    task = data.get("task")
    if task and data.get("kind") == "quick":
        return _truncate_line("Next: " + _task_next(data), limit)
    if task:
        identifier = _single_line(task.get("id"), 80)
        prefix = f"Next: {identifier}"
        command = task.get("verify", "")
        lookup = f"; {VERIFY_TRUNCATION_NOTE}"
        suffix = f"; verify: {command}"
        if (
            not isinstance(command, str)
            or not command.isprintable()
            or len(command) > VERIFY_BRIEF_LIMIT
            or len(prefix + suffix) > limit
        ):
            suffix = lookup
        if len(prefix + suffix) > limit:
            return f"Next: {_truncate_line(identifier, max(1, limit - 41))}; [truncated] spec.py next --json"
        room = limit - len(prefix + suffix) - 2
        title = _single_line(task.get("title"), max(room, 1)) if room >= 8 else ""
        return prefix + (": " + title if title else "") + suffix
    recovery = data.get("recovery") or {}
    blocked = recovery.get("blocked") or []
    if data.get("state") == "stalled" and blocked:
        action = f'Next: spec.py unblock {blocked[0]} --reason "<new evidence>"'
    elif data.get("state") == "stalled" and recovery.get("final_failed"):
        action = f"Next: fix {recovery['task']}; then run spec.py check"
    else:
        action = "Next: " + str(data.get("next") or "").split(" Last failure rung:", 1)[0]
    if len(action) <= limit and action.isprintable():
        return action
    return "Next: [action truncated; run spec.py next --json for full card]"


def render_brief(data: dict, budget: int) -> str:
    if budget <= 0:
        return ""
    recovery = data.get("recovery") or {}
    failures = data.get("failures") or []
    pending = recovery.get("pending") or []
    action = _brief_action(data, min(240, max(0, budget - 32)))
    if len(action) >= budget:
        return _truncate_line(action, budget)
    header = f"Spec {_single_line(data.get('slug'), 80)}: {data.get('state') or ''}"
    lines = [_truncate_line(header, budget - len(action) - 1), action]
    optional = []
    if data.get("worktree"):
        optional.append("Worktree: " + str(data["worktree"]))
    if data.get("reset_recommended"):
        optional.append("Reset: high session churn; start a fresh session and run spec.py next.")
    if failures:
        optional.append("Failure: " + _single_line(failures[0], 180))
    # Share remaining space across the contract before unbounded worker or snapshot text.
    room = budget - sum(len(line) + 1 for line in lines + optional)
    optional.extend(goal_lines(data, max(24, min(150, (room - 48) // 3))))
    wave = data.get("parallel_wave") or []
    if len(wave) >= 2:
        shown = ", ".join(wave[:4]) + (f" +{len(wave) - 4}" if len(wave) > 4 else "")
        optional.append(f"Parallel: {shown} (next --task <id>; verify <id> --from <dir|rev>)")
    for key, row in (data.get("workers") or {}).items():
        optional.append(_single_line(f"{key}: {row['worker']} [{row['state']}] {row['note']}", 120))
    if pending:
        optional.append("Pending: [snapshot; advisory] " + " | ".join(pending[:RECOVERY_PENDING_LIMIT]))
    if directive := recovery.get("directive"):
        optional.append("Recovery: " + _single_line(directive, RECOVERY_DIRECTIVE_LIMIT))
    optional.extend("Failure: " + _single_line(item, 160) for item in failures[1:3])
    optional.extend(f"Parked: {i['id']} {_single_line(i['text'], 160)}" for i in (data.get("parked") or [])[:3])
    for text in optional:
        remaining = budget - sum(map(len, lines)) - len(lines)
        if remaining < 24:
            break
        lines.append(_truncate_line(text, remaining))
    return "\n".join(lines)


def brief(root: Path, slug=None, decision=None, *, projection=None, budget: int | None = None) -> str:
    return render_brief(
        next_card(root, slug, decision, projection=projection), BRIEF_BUDGET if budget is None else budget
    )


def archived_card(root: Path) -> dict | None:
    try:
        slug = resolve_archived_slug(root, latest_quick=True)
        _directory, spec, _tasks = read_archived_package(root, slug)
    except (OSError, ValueError):
        return None
    if "spec-format: 3" not in spec:
        return None
    finish, requested = effective_finish(_directory, spec)
    if finish == "worktree":
        if worktree_receipt(root, slug) == gate.archive_digest(_directory):
            return completion_card(slug, "worktree")
        return dict(slug=slug, state="check-failed", stage="check", archived=False, next="Quick receipt mismatch.")
    if latest_gate(_directory, execution=True).get("product_tree"):
        _, receipt = delivery_receipt(root, slug)
        recorded = any(row.get("kind") == "delivery" for row in runs(_directory))
        if not receipt or local_evidence.is_local(root) and not recorded or receipt != gate.archive_digest(_directory):
            msg = "Delivery receipt is missing or unconfirmed; run spec.py check to resume."
            return dict(slug=slug, state="check-failed", stage="check", archived=False, next=msg)
    pending = finish in {"merge", "push"} and not handoff_completed(_directory, finish)
    return completion_card(slug, finish, pending, requested=requested)


def status_card(root: Path) -> dict:
    """Read-only state report; it also answers when no package binds the branch."""
    try:
        return next_card(root, None)
    except (OSError, ValueError, KeyError):
        pass
    return (
        worktree_card(root)
        or archived_card(root)
        or dict(slug=gitx.branch(root) or "detached HEAD", state="no-package", next=UNBOUND_NEXT)
    )


def worktree_card(root: Path) -> dict | None:
    return (
        dict(
            slug=item["slug"],
            state="elsewhere",
            stage=STAGE_FOR_STATE["elsewhere"],
            worktree=item["worktree"],
            next=f"Active package is in worktree {item['worktree']}; continue there with spec.py next.",
        )
        if len(candidates := worktree_packages(root)) == 1 and (item := candidates[0])
        else None
    )


def completion_card(slug: str, finish: str = "commit", push_failed: bool = False, *, requested: str = "") -> dict:
    if push_failed:
        next_text = f"Delivery archived; run spec.py push to retry the authorized {finish} handoff."
    elif finish == "commit" and requested and requested != finish:
        next_text = "Committed locally by decision; no merge or push performed."
    elif finish == "worktree":
        next_text = "Verified change left in this checkout; no commit made."
    else:
        next_text = f"Delivery complete (V4 {finish}); no active package."
    state = "push" if push_failed else "delivered"
    return dict(slug=slug, state=state, stage=STAGE_FOR_STATE[state], archived=True, next=next_text)


def _summary(task) -> dict:
    return dict(id=task.id, title=task.title, boundary=task.globs, verify=task.command, expect=task.expect)


def _card(package, task, latest, conflicts, *, detailed=False) -> dict:
    criteria = [dict(id=k, text=t, **({"passed": p} if detailed else {})) for k, t, tid, p in latest if tid == task.id]
    failure = _latest_failed_run(package, task.id, task.command)
    directive = _single_line(failure.get("directive"), RECOVERY_DIRECTIVE_LIMIT)
    return dict(
        _summary(task),
        boundary=list(task.globs),
        criteria=criteria,
        directive=directive,
        conflicts_with=conflicts.get(task.id, []),
    )


def task_brief(root: Path, slug: str | None, task_id: str) -> dict:
    """Self-contained cold-start brief for delegating a single task to an isolated worker."""
    selected = slug or resolve_slug(root)
    package, spec, tasks = read_package(root, selected)
    if not (baseline := package_baseline(package)):
        raise ValueError("package has not passed plan-go")
    records = task_records(package, tasks)
    rec = next((item for item in records if item.id == task_id), None)
    if rec is None:
        raise ValueError(f"unknown task id: {task_id}")
    ready = ready_tasks(records)
    _, conflicts = parallel_waves(ready) if ready else ([], {})
    done_ids = {item.id for item in records if item.checked}
    is_ready = any(r.id == rec.id for r in ready)
    status = "checked" if rec.checked else "blocked" if rec.blocked else "ready" if is_ready else "waiting-depends"
    workers = coordination.snapshot(package, records)
    if is_ready and not coordination.available(rec, workers):
        status = "claimed" if coordination.active(workers.get(task_id, {})) else "conflict"
    return dict(
        _card(package, rec, criteria_status(spec, package, records), conflicts, detailed=True),
        slug=selected,
        status=status,
        missing_depends=[dep for dep in rec.depends_on if dep not in done_ids],
        **goal_context(spec, baseline, labelled=False),
        charter=charter.summary_line(root, frozen_charter(package, spec)),
        land_command=f"spec.py verify {rec.id}"
        + (" --token <token>" if status == "claimed" else " --from <worker-dir-or-rev>"),
    )


def render_task_brief(card: dict) -> str:
    lines = [f"Task {card['id']} ({card['slug']}, {card['status']}): {card['title']}"]
    lines.extend(goal_lines(card, labelled=False))
    for key, label in (("charter", "Charter"), ("directive", "Last failure")):
        if card.get(key):
            lines.append(f"{label}: {card[key]}")
    lines.append("Boundary (edit ONLY these paths; outside edits fail landing): " + ", ".join(card["boundary"]))
    if card.get("criteria"):
        lines.append("Criteria: " + "; ".join(f"{c['id']} {c['text']}" for c in card["criteria"]))
    if card.get("missing_depends"):
        lines.append("Missing depends: " + ", ".join(card["missing_depends"]))
    return "\n".join([*lines, f"Verify: {card['verify']}", f"Land: {card['land_command']}"])
