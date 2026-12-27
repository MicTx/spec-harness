---
name: spec
description: >-
  Use for explicit Spec requests, Harness updates or work needing durable acceptance,
  checkpoints or delivery. Skip small routine edits, read-only investigation and experiments unless explicitly requested.
---

# Spec

In the target checkout, `spec.py` means `python3 <skill-dir>/scripts/spec.py`. `--json` adds detail. Never run slash intents in a shell.

Start from the user-visible outcome. Honor explicit constraints and required methods. Treat suggestions as hypotheses. For material choices, compare alternatives, check current primary sources as needed and test locally. Explain departures with evidence. Never infer permission.

Match goal and branch. With `.spec/specs/`, refresh stale or absent briefs via `spec.py status`. Enter the `elsewhere` worktree. Check drafts first.

`/spec` routes an unbound goal to `plan`, an unfrozen bound package to `update`, a frozen one to `spec.py next`.

- `/spec <goal>` starts or resumes. `/spec plan <goal>` drafts, lints and freezes a [plan](references/plan.md). Until `plan-go` edit only the [package](references/format.md). Use its checkout.
- `/spec repair <slug>` links a new plan to an archive.
- `/spec run [goal]` follows `next`. Only explicit small reversible fixes with a clean branch and no drafts or active work use the uncommitted [two-call quick path](references/exec.md#quick-path).
- Standard tasks require verified checkpoint commits. For `Parallel:` or workers, read [coordination](references/exec.md#standard-path) before editing. Clean within task scope. Run `spec.py verify <id>`.
- On failure, required review or `reset_recommended`, follow [recovery](references/exec.md#delivery-recovery).
- `/spec check` runs `spec.py check`. Report outcome, evidence and finish. `--check-only` diagnoses. `/spec push` follows [delivery](references/git.md#push).
- `/spec status` shows next action and counts. `/spec doctor` diagnoses runtime and hooks. `/spec purge` untracks records, keeps files. `/spec learn [topic]` [distills project lessons](references/exec.md#learning).

## Autonomy Contract

The user is the last resort, not the first. To climb the ladder, use repository facts, frozen policy, then reversible in-scope decisions. Re-asking what evidence already answers is a violation. [Park](references/exec.md#decisions) missing authority (at most four cards, once per package). Continue independent work. Never delegate repairs to users.

Check authority before commits. Spec owns [Git](references/git.md). Never bypass hooks or stash, reset or absorb user work. Dependencies and compatibility breaks require charter authority. Irreversible forks require `by: user <reference>`.

[Design](references/philosophy.md) · `spec-harness update` (`--check`, fallback `~/.local/bin/spec-harness`).
