#!/usr/bin/env python3
"""Canonical session hook dispatcher; host protocol lives in adapters.py."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

SCRIPTS = Path(os.environ.get("SPEC_SCRIPTS_DIR", Path(__file__).resolve().parent.parent / "scripts"))
HOOKS = Path(__file__).resolve().parent
for directory in (SCRIPTS, HOOKS):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

SHELLS = {"sh", "bash", "zsh", "dash"}
WRAPPERS = {"command", "exec", "nohup", "sudo"}
GIT_DENY = "Spec owns Git actions while a package is active; use spec.py verify/check or /spec push."
GIT_PROTECT = "Spec protects checkpointed work while a package is active; use spec.py verify/check or /spec push."
# Hard host ceiling for any injected context; the tier budget is usually lower.
CONTEXT_LIMIT = 1500
DELIVER_NEXT = "All work is verified — run spec.py check to deliver."
REPLAN_NEXT = "Replan from the evidence: choose a distinct testable approach and preserve the frozen acceptance."
STOP_EVIDENCE = {"gate", "run", "park", "unblock", "amend", "park-decision"}


@dataclass
class Action:
    context: str = ""
    deny: bool = False
    block: bool = False
    reason: str = ""


def _spec_root(event: dict) -> Path | None:
    """Return the nearest Git root holding `.spec` (stopping at any `.git` boundary)."""
    try:
        current = Path(event.get("cwd") or Path.cwd()).resolve()
    except OSError:
        return None
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate if (candidate / ".spec").exists() else None
    return None


def _runtime():
    """Import the Spec runtime lazily so non-Spec events stay cheap."""
    import charter
    import memory
    import package
    import route

    return charter, memory, package, route


def _active(package, event: dict) -> tuple[Path, str] | None:
    try:
        root = package.resolve_root(event.get("cwd") or Path.cwd())
        return root, package.resolve_slug(root)
    except (OSError, ValueError):
        return None


def _git_dir(root: Path) -> Path | None:
    """Return the repository's git dir, following a worktree gitfile."""
    marker = root / ".git"
    try:
        if marker.is_dir():
            return marker
        if marker.is_file():
            for line in marker.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("gitdir:"):
                    t = Path(line.split(":", 1)[1].strip())
                    return t if t.is_absolute() else (root / t).resolve()
    except OSError:
        return None
    return None


def _head_branch(root: Path) -> str:
    """Return the checked-out branch name without spawning git."""
    if (git_dir := _git_dir(root)) is None:
        return ""
    try:
        head = git_dir.joinpath("HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    return head.split("ref: refs/heads/", 1)[1].strip() if head.startswith("ref: refs/heads/") else ""


def _spec_branch(spec_path: Path, *, active: bool = False) -> str:
    try:
        text = spec_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if not (match := re.search(r"^- branch:\s*`?([^\s`;]+)`?", text, re.MULTILINE)):
        return ""
    branch = match.group(1)
    if re.search(r"(?m)^- kind: quick\s*$", text):
        return branch if active else ""
    return "" if (branch in {"main", "master", "develop"} or branch.startswith("release/")) else branch


def _primary_root(spec_root: Path) -> Path:
    gd = _git_dir(spec_root)
    return (
        gd.parent.parent.parent
        if gd and gd.parent.name == "worktrees" and gd.parent.parent.name == ".git"
        else spec_root
    )


def _archived_pending_handoff(spec_root: Path, child: Path) -> bool:
    try:
        spec_text = (child / "spec.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    match = re.search(r"^- V4(?:\s+[^:]+)?:\s*([^|\n]+)", spec_text, re.MULTILINE)
    if not match and (charter_path := _primary_root(spec_root) / ".spec" / "charter.md").is_file():
        try:
            match = re.search(r"^- V4(?:\s+[^:]+)?:\s*([^|\n]+)", charter_path.read_text("utf-8", "replace"), re.M)
        except OSError:
            match = None
    finish = match.group(1).strip() if match else "commit"
    rows, seen_files = [], set()
    p_arc = _primary_root(spec_root) / ".spec/specs/archive" / child.name / "runs.jsonl"
    for path in (child / "runs.jsonl", spec_root / ".spec/specs/archive" / child.name / "runs.jsonl", p_arc):
        resolved = path.resolve()
        if resolved in seen_files or not path.is_file():
            continue
        seen_files.add(resolved)
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip() and isinstance(row := json.loads(line), dict):
                    rows.append(row)
        except (OSError, ValueError):
            continue
    if any(
        r.get("kind") == "park-decision" and r.get("id") == "P0" and r.get("choice") == "local-commit" for r in rows
    ):
        finish = "commit"
    return finish in {"merge", "push"} and not any(
        r.get("kind") == "handoff" and r.get("finish") == finish for r in rows
    )


def _binding_slugs(spec_root: Path) -> tuple[bool, bool]:
    """Return (active_bound, archived_bound) for the checked-out branch."""
    if not (branch := _head_branch(spec_root)):
        return False, False
    specs = spec_root / ".spec" / "specs"
    try:
        children = list(specs.iterdir())
    except OSError:
        children = []
    active = any(
        c.name != "archive" and c.is_dir() and _spec_branch(c / "spec.md", active=True) == branch for c in children
    )
    seen_archives = set()
    for archive in (specs / "archive", _primary_root(spec_root) / ".spec/specs/archive"):
        try:
            if (resolved := archive.resolve()) in seen_archives:
                continue
            seen_archives.add(resolved)
            archived_children = list(archive.iterdir())
        except OSError:
            continue
        if any(
            c.is_dir() and _spec_branch(c / "spec.md") == branch and _archived_pending_handoff(spec_root, c)
            for c in archived_children
        ):
            return active, True
    return active, False


def _write_state(memory, package_dir: Path, values: dict) -> None:
    state = memory.snapshot_read(package_dir)
    state.update(values)
    memory.atomic_write_text(package_dir / "state.json", json.dumps(state, ensure_ascii=False) + "\n")


_HEREDOC_RE = re.compile(r"(?<!<)<<(?!<)(-?)\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_-]*))")
_HOOK_GIT_ACTIONS = frozenset({"commit", "push", "merge", "am", "cherry-pick", "rebase"})
_BYPASS_VALUE_OPTS = frozenset(
    {"-m", "-F", "-C", "-c", "-t", "--message", "--file", "--author", "--date", "--fixup", "--squash", "--template"}
)


def _strip_heredocs(command: str) -> str:
    if "<<" not in command or len(lines := command.splitlines()) < 2:
        return command
    kept, pending = [], []
    for index, line in enumerate(lines):
        if pending:
            delim, strip_tabs = pending[0]
            if (line.lstrip("\t") if strip_tabs else line) == delim:
                pending.pop(0)
            continue
        kept.append(line)
        for m in _HEREDOC_RE.finditer(line):
            delim, strip_tabs = m.group(2) or m.group(3) or m.group(4) or "", bool(m.group(1))
            if delim and any((r.lstrip("\t") if strip_tabs else r) == delim for r in lines[index + 1 :]):
                pending.append((delim, strip_tabs))
    return "\n".join(kept)


def _shell_segments(command: str, *, keep_parens: bool = False) -> list[list[str]]:
    lexer = shlex.shlex(_strip_heredocs(command), posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace_split, lexer.whitespace = True, " \t\r"
    segments: list[list[str]] = [[]]
    for token in lexer:
        if token and all(char in ";&|()\n" for char in token):
            if segments[-1]:
                segments.append([])
            if keep_parens:
                segments.extend([ch] for ch in token if ch in "()")
                if segments[-1]:
                    segments.append([])
        else:
            segments[-1].append(token)
    return [segment for segment in segments if segment]


_ENV_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")


def _strip_wrappers(tokens: list[str]) -> list[str]:
    index = 0
    while index < len(tokens):
        token = os.path.basename(tokens[index])
        if _ENV_ASSIGN_RE.fullmatch(token):
            index += 1
        elif token == "env":
            index += 1
            while index < len(tokens) and (tokens[index].startswith("-") or _ENV_ASSIGN_RE.fullmatch(tokens[index])):
                index += 1
        elif token in WRAPPERS:
            index += 1
            while index < len(tokens) and tokens[index].startswith("-"):
                index += 1
        else:
            break
    return tokens[index:]


def _shell_payload(tokens: list[str]) -> str:
    for index, token in enumerate(tokens[1:], 1):
        if token.startswith("-") and not token.startswith("--") and "c" in token[1:]:
            return tokens[index + 1] if index + 1 < len(tokens) else ""
    return ""


def _git_action_index(args: list[str]) -> int:
    """Index of the git subcommand token, skipping global options."""
    value_options = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
    index = 0
    while index < len(args):
        token = args[index]
        if token in value_options:
            index += 2
        elif token.startswith("-"):
            index += 1
        else:
            return index
    return -1


def _git_action(args: list[str]) -> str:
    index = _git_action_index(args)
    return args[index] if index >= 0 else ""


def _nearest_git_root(path: Path) -> Path | None:
    try:
        resolved = path.resolve()
    except OSError:
        return None
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _resolve_dir(base: Path | None, target: str) -> Path | None:
    try:
        candidate = Path(target)
        if not candidate.is_absolute():
            if base is None:
                return None
            candidate = base / candidate
        resolved = candidate.resolve()
        return resolved if resolved.is_dir() else None
    except OSError:
        return None


def _is_external_git(args: list[str], cur_dir: Path | None, spec_root: Path | None) -> bool:
    if spec_root is None:
        return False
    try:
        spec_resolved = spec_root.resolve()
    except OSError:
        return False
    spec_git = _git_dir(spec_resolved)
    spec_git_resolved = spec_git.resolve() if spec_git else None
    action_idx = _git_action_index(args)
    global_args = args[:action_idx] if action_idx >= 0 else args
    work_dir, git_dir_arg, index = cur_dir, None, 0
    while index < len(global_args):
        token = global_args[index]
        if token == "-C" and index + 1 < len(global_args):
            if (work_dir := _resolve_dir(work_dir, global_args[index + 1])) is None:
                return False
            index += 2
        elif token.startswith("-C") and len(token) > 2:
            if (work_dir := _resolve_dir(work_dir, token[2:])) is None:
                return False
            index += 1
        elif token == "--git-dir" and index + 1 < len(global_args):
            git_dir_arg, index = global_args[index + 1], index + 2
        elif token.startswith("--git-dir="):
            git_dir_arg, index = token.split("=", 1)[1], index + 1
        elif token in {"-c", "--work-tree", "--namespace", "--exec-path", "--config-env"}:
            index += 2
        else:
            index += 1
    if git_dir_arg:
        gd = _resolve_dir(work_dir or spec_resolved, git_dir_arg)
        if gd is not None and gd != spec_git_resolved and spec_resolved not in (gd, *gd.parents):
            return True
    if work_dir is not None and work_dir.is_dir():
        nearest = _nearest_git_root(work_dir)
        if nearest is None or nearest != spec_resolved:
            return True
    return False


def _git_invocations(
    command: str, spec_root: Path | None = None, cwd: str | Path | None = None, depth: int = 0
) -> list[tuple[str, list[str]]]:
    if depth > 3:
        return []
    result: list[tuple[str, list[str]]] = []
    initial_dir = _resolve_dir(None, str(cwd)) if cwd else None
    if initial_dir is None and spec_root is not None:
        initial_dir = spec_root.resolve()
    dir_stack: list[Path | None] = [initial_dir]
    for segment in _shell_segments(command, keep_parens=True):
        if segment == ["("]:
            dir_stack.append(dir_stack[-1])
            continue
        if segment == [")"]:
            if len(dir_stack) > 1:
                dir_stack.pop()
            continue
        tokens = _strip_wrappers(segment)
        if not tokens:
            continue
        cmd_name = os.path.basename(tokens[0])
        if cmd_name == "cd":
            target_arg = (
                tokens[2] if len(tokens) >= 3 and tokens[1] == "--" else (tokens[1] if len(tokens) >= 2 else "")
            )
            if target_arg and target_arg != "-":
                resolved = _resolve_dir(dir_stack[-1], target_arg)
                if resolved is not None:
                    dir_stack[-1] = resolved
            continue
        if cmd_name in SHELLS:
            payload = _shell_payload(tokens)
            if payload:
                result.extend(_git_invocations(payload, spec_root=spec_root, cwd=dir_stack[-1], depth=depth + 1))
            continue
        if cmd_name not in {"git", "git.exe"}:
            continue
        args = tokens[1:]
        if _is_external_git(args, dir_stack[-1], spec_root):
            continue
        result.append((_git_action(args), args))
    return result


def _git_bypass_reason(invocations: list[tuple[str, list[str]]]) -> str:
    for action, args in invocations:
        action_idx = _git_action_index(args)
        global_args = args[:action_idx] if action_idx >= 0 else args
        gi = 0
        while gi < len(global_args):
            tok = global_args[gi]
            if tok == "-c" and gi + 1 < len(global_args):
                if global_args[gi + 1].lower().startswith("core.hookspath="):
                    return "Spec never permits overriding Git hooks."
                gi += 2
            elif tok.startswith("-c") and len(tok) > 2 and tok[2:].lower().startswith("core.hookspath="):
                return "Spec never permits overriding Git hooks."
            elif tok in {"-C", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}:
                gi += 2
            else:
                gi += 1
        if action not in _HOOK_GIT_ACTIONS or action_idx < 0:
            continue
        rest, i = args[action_idx + 1 :], 0
        while i < len(rest):
            token = rest[i]
            if token == "--":
                break
            if token in _BYPASS_VALUE_OPTS:
                i += 2
            elif token.startswith("--") and token.split("=", 1)[0] in _BYPASS_VALUE_OPTS:
                i += 1
            elif token == "--no-verify" or token.startswith("--no-verify="):
                return "Spec never permits Git --no-verify."
            elif token.startswith("-") and not token.startswith("--"):
                for pos in range(1, len(token)):
                    ch = token[pos]
                    if ch in "mFCct":
                        i += int(pos + 1 == len(token))
                        break
                    if ch == "n" and action == "commit":
                        return "Spec never permits Git commit -n/--no-verify."
                i += 1
            else:
                i += 1
    return ""


def _short_flags(flags: list[str], letter: str) -> bool:
    """True when a combined short-option cluster contains `letter`."""
    return any(token.startswith("-") and not token.startswith("--") and letter in token[1:] for token in flags)


def _git_destructive_reason(invocations: list[tuple[str, list[str]]]) -> str:
    """Return a denial reason for forms that can destroy checkpointed work."""
    for action, args in invocations:
        index = _git_action_index(args)
        rest = args[index + 1 :] if index >= 0 else []
        operands = [token for token in rest if not token.startswith("-")]
        flags = [token for token in rest if token.startswith("-")]
        if action == "reset" and "--hard" in flags:
            return GIT_PROTECT + " git reset --hard discards uncommitted work."
        if (
            action == "clean"
            and ("--force" in flags or _short_flags(flags, "f"))
            and not ("--dry-run" in flags or _short_flags(flags, "n"))
        ):
            return GIT_PROTECT + " forced git clean deletes untracked files."
        if action == "stash" and (operands[0] if operands else "push") not in {"list", "show"}:
            return GIT_PROTECT + " mutating git stash can drop checkpointed work."
        if action == "branch":
            force_del = "-D" in flags or _short_flags(flags, "D")
            delete = "-d" in flags or "--delete" in flags or _short_flags(flags, "d") or _short_flags(flags, "D")
            force = "--force" in flags or _short_flags(flags, "f") or _short_flags(flags, "F")
            if force_del or (delete and force):
                return GIT_PROTECT + " forced git branch delete can drop unmerged work."
        if action == "worktree" and (operands[0] if operands else "") == "remove":
            return GIT_PROTECT + " git worktree remove can delete the bound worktree."
    return ""


def _raw_git_scan(command: str) -> dict:
    """Conservative raw-text facts about a command shlex could not lex."""
    text = _strip_heredocs(command).lower()
    return {
        "git": bool(re.search(r"\bgit\b", text)),
        "commit_push": bool(re.search(r"\bgit\b[^;&|\n]*\b(commit|push)\b", text)),
        "bypass": bool(re.search(r"--no-verify|core\.hookspath|\bgit\b[^;&|\n]*\bcommit\b[^;&|\n]*\s-n\b", text)),
        "destructive": bool(
            re.search(
                r"\breset\b[^;&|\n]*--hard|\bclean\b[^;&|\n]*-[a-z]*f|\bstash\b|\bbranch\b[^;&|\n]*-[a-z]*d|\bworktree\b[^;&|\n]*\bremove\b",
                text,
            )
        ),
    }


def _session_id(event: dict) -> str:
    keys = ("session_id", "sessionId", "conversation_id")
    return next((v for k in keys if isinstance(v := event.get(k), str) and v.strip()), "")


def _short_line(value: str, limit: int) -> str:
    text = " ".join(value.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _begin_prompt(memory, package, directory: Path, event: dict, brief: dict) -> bool:
    """A replay is not user authority, and a new turn need not change the routing brief."""
    session, state = _session_id(event), memory.snapshot_read(directory)
    prompt_id = event.get("prompt_id") or event.get("generation_id") or event.get("message_id")
    key = [session, prompt_id] if isinstance(prompt_id, str) and 0 < len(prompt_id) <= 256 else None
    recent = state.get("recent_prompts") if isinstance(state.get("recent_prompts"), list) else []
    if key and key in recent:
        return False
    fresh = memory.prompt_fresh(directory, session, memory.prompt_token(directory, brief))
    starts = state.get("turn_started")
    previous = {k: v for k, v in starts.items() if k != session} if isinstance(starts, dict) else {}
    updates: dict[str, object] = {
        "turn_started": dict(list({**previous, session: len(package.runs(directory))}.items())[-8:])
    }
    if key:
        updates["recent_prompts"] = [*recent[-15:], key]
    _write_state(memory, directory, updates)
    return fresh


def _turn_start(state: dict, event: dict, row_count: int) -> int:
    starts = state.get("turn_started")
    start = starts.get(_session_id(event), 0) if isinstance(starts, dict) else 0
    return start if type(start) is int and 0 <= start <= row_count else row_count


def _gate_pairs(
    row: dict, *, code: str = "", severity: str = "", val_key: str = "subject"
) -> frozenset[tuple[str, str]]:
    k1 = "subject" if code else "code"
    return frozenset(
        (str(i.get(k1, "")), str(i.get(val_key, "")))
        for i in row.get("findings", [])
        if isinstance(i, dict)
        and (not severity or i.get("severity") == severity)
        and (not code or (i.get("code") == code and i.get(val_key)))
    )


def _new_gate_evidence(current: dict, past: list[dict]) -> bool:
    if not (blockers := _gate_pairs(current, severity="block")):
        return False
    similar = [
        r
        for r in past
        if r.get("kind") == "gate" and not r.get("probe") and _gate_pairs(r, severity="block") == blockers
    ]
    if not similar:
        return True
    tree, diags = current.get("product_tree"), _gate_pairs(current, code="verify-failed", val_key="signature")
    if not tree or any(r.get("product_tree") == tree for r in similar):
        return False
    return bool(diags) and not any(_gate_pairs(r, code="verify-failed", val_key="signature") == diags for r in similar)


def _new_execution_evidence(current: dict, prior: list[dict]) -> bool:
    """Reject repeats across the ledger, independent of callbacks, prompt reentry and timestamps."""
    kind = current.get("kind", "run")
    if kind == "gate":
        return _new_gate_evidence(current, prior)
    if kind != "run":
        return False
    if current.get("exit") == 0:
        return bool(current.get("checkpoint"))
    task_id = current.get("task")
    for idx in range(len(prior) - 1, -1, -1):
        row = prior[idx]
        if row.get("kind") == "unblock" and row.get("task") == task_id:
            prior = prior[idx + 1 :]
            break
    if not current.get("tree_fp") or not current.get("sig"):
        return False
    return not any(
        row.get("kind", "run") == "run"
        and row.get("exit") not in (None, 0)
        and (row.get("task"), row.get("cmd")) == (current.get("task"), current.get("cmd"))
        and row.get("tree_fp") == current["tree_fp"]
        for row in prior
    )


def _replan_reason(route, root: Path, slug: str, brief: dict, task: str) -> str:
    """Ask the agent to plan from evidence without changing goal, proof or authority."""
    goal = str(brief.get("goal") or "").removeprefix("goal:").strip()
    scoped = [item for item in brief.get("criteria", []) if item.get("task") == task and not item.get("passed")]
    acceptance = "; ".join(_short_line(f"{item['id']} {item['text']}", 72) for item in scoped[:2])
    lines = [REPLAN_NEXT, f"Evidence: .spec/specs/{slug}/runs.jsonl"]
    if goal:
        lines.append("Goal: " + _short_line(goal, 90))
    if acceptance:
        lines.append("Criteria: " + acceptance)
    if task:
        lines.append(f"Task: {_short_line(task, 60)}. Test a new hypothesis or finish an independent ready card.")
    prefix = "\n".join(lines)
    next_step = route.brief(root, slug, projection=brief, budget=route.BRIEF_BUDGET - len(prefix) - 1)
    return (prefix + "\n" + next_step)[: route.BRIEF_BUDGET]


def _stop_action(memory, package, route, root: Path, slug: str, directory: Path, event: dict) -> Action:
    state, rows = memory.snapshot_read(directory), package.runs(directory)
    start = _turn_start(state, event, len(rows))
    consumed = state.get("stop_evidence", 0)
    if event.get("continuing") and state.get("stop_session") != _session_id(event):
        return Action()
    if type(consumed) is int and 0 < consumed <= len(rows):
        start = max(start, consumed)
    elif event.get("continuing"):
        return Action()
    pending = "pending" in event
    index = next(
        (
            i
            for i in range(len(rows) - 1, start - 1, -1)
            if rows[i].get("kind", "run") in {"run", "gate"} and not rows[i].get("probe")
        ),
        None,
    )
    if index is None:
        index = next(
            (
                i
                for i in range(len(rows) - 1, start - 1, -1)
                if rows[i].get("kind", "run") in STOP_EVIDENCE and not rows[i].get("probe")
            ),
            None,
        )
    if index is None and not pending:
        if consumed and not _session_id(event) and not event.get("continuing"):
            return Action(context="stalled: no new execution evidence.")
        return Action()
    brief = route.decide(root, slug)
    if pending:
        memory.snapshot_write(directory, event, brief)
    if index is None or brief["state"] == "plan":
        return Action()
    action = _settle(route, root, slug, brief, rows[index], rows[:index], after_rows=rows[index + 1 :])
    if action.block and brief.get("reset_recommended"):
        ctx = f"Context reset recommended ({slug}): sustained session churn; "
        action = Action(context=ctx + "start a fresh session and run `spec.py next`.")
    _write_state(
        memory, directory, {"stop_evidence": len(rows), "stop_session": _session_id(event) if action.block else None}
    )
    return action


def _settle(
    route, root: Path, slug: str, brief: dict, current: dict, prior: list[dict], *, after_rows: list[dict] = ()
) -> Action:
    state = brief["state"]
    if state == "parked-only":
        ctx = (
            "List what you already tried and present up to four decisions with evidence and options."
            if brief.get("decisions")
            else "waiting by decision; do not ask again."
        )
        return Action(context="parked-only: " + ctx)
    if state == "stalled" and brief["recovery"].get("blocked"):
        return Action(context=("stalled: " + route.brief(root, slug, projection=brief))[: route.BRIEF_BUDGET])
    kind = current.get("kind", "run")
    resume_reason = DELIVER_NEXT if state == "deliver" else route.brief(root, slug, projection=brief)
    if kind in {"unblock", "amend", "park-decision"} or (kind == "park" and state in {"run", "deliver"}):
        return Action(block=True, reason=resume_reason)
    if (
        current.get("blocked")
        and brief.get("ready")
        and not any(
            (r.get("task"), r.get("cmd"), r.get("blocked")) == (current.get("task"), current.get("cmd"), True)
            for r in prior
        )
    ):
        return Action(block=True, reason=route.brief(root, slug, projection=brief))
    if not _new_execution_evidence(current, prior):
        if state in {"run", "deliver"} and any(r.get("kind") in {"unblock", "amend"} for r in after_rows):
            return Action(block=True, reason=resume_reason)
        return Action(
            context="stalled: no new execution evidence; report the blocker and do not ask the user to choose a fix."
        )
    if state == "deliver":
        return Action(block=True, reason=DELIVER_NEXT)
    if current.get("exit") == 0 and current.get("checkpoint"):
        return Action(block=True, reason=route.brief(root, slug, projection=brief))
    task = current.get("task") or (brief["gate"].get("action") or {}).get("subject", "")
    return Action(block=True, reason=_replan_reason(route, root, slug, brief, task))


def _retire_legacy_git_hooks(root: Path) -> list[str]:
    """Built-in repair at session start: legacy Spec Git hooks call a checker this runtime no longer ships."""
    try:
        import gitx

        retired, remaining = gitx.legacy_git_hooks(root, retire=True), gitx.legacy_git_hooks(root)
    except (OSError, ValueError) as exc:
        return [f"Spec could not retire legacy Git hooks ({exc}); run spec.py doctor --fix."]
    notes = []
    if retired:
        names = ", ".join(sorted(Path(path).name.split(".spec-retired-")[0] for path in retired))
        notes.append(f"Spec retired legacy Git hooks ({names}; kept as *.spec-retired-*); session guards replace them.")
    if remaining:
        names = ", ".join(sorted(Path(path).name for path in remaining))
        notes.append(
            f"Spec could not retire Git hooks ({names}); they block commits. Check perms, run spec.py doctor --fix."
        )
    return notes


def _context_extras(memory, root: Path, name: str, event: dict, spec: str, card: dict, policy: str) -> list[str]:
    """Reserve a small host-only tail before rendering the shared projection."""
    if name != "start":
        return []
    extras = (
        ["Keep the frozen goal and acceptance; adapt the next step to the evidence."]
        if event.get("source") == "compact"
        else []
    )
    return [*extras, *_retire_legacy_git_hooks(root), "Charter: " + _short_line(policy, 90)]


def _pre_tool(event: dict) -> Action:
    command = str(event.get("command", ""))
    spec_root = _spec_root(event)
    if spec_root is None:
        return Action()
    try:
        invocations = _git_invocations(command, spec_root=spec_root, cwd=event.get("cwd"))
    except Exception:
        return _pre_tool_fallback(event, spec_root)
    bypass = _git_bypass_reason(invocations)
    if bypass:
        return Action(deny=True, reason=bypass)
    # Resolve the package binding only when the command can touch Git state;
    # harmless commands never pay for HEAD/spec.md reads.
    owns_git = any(action in {"commit", "push"} for action, _ in invocations)
    destructive_actions = any(a in {"reset", "clean", "stash", "branch", "worktree"} for a, _ in invocations)
    if owns_git or destructive_actions:
        active, archived = _binding_slugs(spec_root)
        if owns_git and (active or archived):
            return Action(deny=True, reason=GIT_DENY)
        if destructive_actions and active and (destructive := _git_destructive_reason(invocations)):
            return Action(deny=True, reason=destructive)
    return Action()


def _pre_tool_fallback(event: dict, spec_root: Path | None = None) -> Action:
    """Decide pre_tool when lexing failed: raw-text scan inside a Spec repo."""
    command = str(event.get("command", ""))
    if spec_root is None:
        spec_root = _spec_root(event)
    if spec_root is None:
        return Action()
    scan = _raw_git_scan(command)
    if not scan["git"]:
        return Action()
    active, archived = _binding_slugs(spec_root)
    if scan["bypass"]:
        return Action(deny=True, reason="Spec never permits Git hook bypass flags.")
    if scan["commit_push"] and (active or archived):
        return Action(deny=True, reason=GIT_DENY)
    if scan["destructive"] and active:
        return Action(deny=True, reason=GIT_PROTECT + " an unparsable command names destructive Git.")
    return Action()


def handle(name: str, event: dict) -> Action:
    if name not in {"start", "prompt", "pre_tool", "stop", "pre_compact", "end"}:
        return Action()
    if name == "stop" and (event.get("aborted") or event.get("paused")):
        return Action()
    if name == "pre_tool":
        return _pre_tool(event)
    charter, memory, package, route = _runtime()
    active = _active(package, event)
    if not active:
        if name == "start":
            try:
                root = package.resolve_root(event.get("cwd") or Path.cwd())
            except (OSError, ValueError):
                return Action()
            notes = _retire_legacy_git_hooks(root)
            if card := route.archived_card(root) or route.worktree_card(root):
                notes.append(f"Spec {card['slug']}: {card['state']}\n{card['next']}")
                if card.get("worktree"):
                    notes.append(f"Worktree: {card['worktree']}")
            return Action(context="\n".join(notes)[:1500])
        return Action()
    root, slug = active
    directory = package.package_dir(root, slug)
    if name == "stop":
        return _stop_action(memory, package, route, root, slug, directory, event)
    brief = route.decide(root, slug)
    if name in {"start", "prompt"}:
        _, spec, _ = package.read_package(root, slug)
        if name == "prompt" and not _begin_prompt(memory, package, directory, event, brief):
            return Action()
        if name == "start":
            session = _session_id(event)
            if session:
                memory.prompt_fresh(directory, session, memory.prompt_token(directory, brief))
        # One decision, one card: the route renderer owns the brief budget
        # and its priority order, so each event computes one route projection.
        card = route.next_card(root, slug, projection=brief)
        limit = min(CONTEXT_LIMIT, route.BRIEF_BUDGET)
        policy = charter.summary_line(root, package.frozen_charter(directory, spec)) if name == "start" else ""
        extras = _context_extras(memory, root, name, event, spec, card, policy)
        # Reserve host context before the renderer allocates the shared budget.
        reserve = sum(len(line) + 1 for line in extras)
        prefix = route.brief(root, slug, projection=card, budget=limit - reserve)
        return Action(context="\n".join([prefix, *extras]))
    if name in {"pre_compact", "end"}:
        memory.snapshot_write(directory, event, brief)
    return Action()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="claude")
    parser.add_argument("event")
    args = parser.parse_args(argv)
    event: dict = {}
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            payload = {}
        from adapters import decode, encode

        event = decode(args.host, payload)
        if _spec_root(event) is None:
            return 0
        action = handle(args.event, event)
        output = encode(args.host, args.event, action)
        if output:
            print(json.dumps(output, ensure_ascii=False))
    except Exception:
        if args.event == "pre_tool":
            try:
                action = _pre_tool_fallback(event)
            except Exception:
                action = Action()
            if action.deny:
                out = {"decision": "block", "reason": action.reason}
                try:
                    from adapters import encode

                    out = encode(args.host, "pre_tool", action) or out
                except Exception:
                    pass
                print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
