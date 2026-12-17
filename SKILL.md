---
name: spec
description: >-
  Use for explicit Spec requests, Harness updates or work needing durable acceptance,
  checkpoints or delivery. Skip small routine edits, read-only investigation and experiments unless explicitly requested.
---

# Spec

In the target checkout, `spec.py` means `python3 <skill-dir>/scripts/spec.py`. Add `--json` for detail. Interpret slash intents as instructions, never shell commands.

Match goal and branch. Without `.spec/specs/`, start from the goal. Otherwise refresh a missing or stale brief with `spec.py status`. Enter the `elsewhere` worktree. Check drafts before creating one.

`/spec` routes an unbound goal to `plan`, an unfrozen bound package to `update`, a frozen one to `spec.py next`.

- `/spec <goal>` starts or resumes. `/spec plan <goal>` drafts, lints and freezes a [plan](references/plan.md). Before `plan-go` edit only the [package](references/format.md). Continue in the returned checkout.
- `/spec repair <slug>` links a new plan to an archive.
- `/spec run [goal]` follows `next`. Only explicit small reversible fixes on clean branches without drafts or active work qualify for the uncommitted [two-call quick path](references/exec.md#quick-path).
- Standard tasks require verified checkpoint commits. Edit only within the ready task's boundary and audit the diff. For `Parallel:` or existing workers, follow [coordination](references/exec.md#standard-path) before editing. Otherwise run `spec.py verify <id>` after editing.
- For failures, required review or `reset_recommended`, follow [recovery](references/exec.md#delivery-recovery). Preserve acceptance.
- `/spec check` runs `spec.py check`. Report outcome, evidence and finish. `--check-only` diagnoses. `/spec push` retries authorized handoff, or commits and pushes an unpackaged diff in themed batches.
- `/spec status` shows next action and counts. `/spec doctor` diagnoses runtime and hooks. `/spec purge` untracks records, keeps files. `/spec learn [topic]` [distills project knowledge](references/exec.md#learning).

## Autonomy Contract

The user is the last resort, not the first. To climb the ladder, use repository facts, frozen policy, then reversible in-scope decisions. Re-asking what evidence already answers is a violation. [Park](references/exec.md#decisions) missing authority (at most four cards, once per package). Continue independent work. Never delegate repairs to users.

Check authority before commits. Spec owns [Git and delivery](references/git.md). Never bypass hooks or stash, reset or absorb user work. Dependencies and compatibility breaks require charter authority. Irreversible forks require `by: user <reference>`.

[Design](references/philosophy.md) · Stable releases via `spec-harness update` (`--check`, fallback `~/.local/bin/spec-harness`).
