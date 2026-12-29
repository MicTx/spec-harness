---
name: spec
description: >-
  Use for explicit Spec requests, Harness updates or work needing durable acceptance,
  checkpoints or delivery. Skip small routine edits, read-only investigation and experiments unless explicitly requested.
---

# Spec

In the target checkout `spec.py` = `python3 <skill-dir>/scripts/spec.py`. Details: `--json`. Never run slash commands in shell.

Honor user-visible outcomes, constraints and required methods. Treat suggestions as hypotheses. For key choices compare options, check primary sources as needed and test locally. Justify deviations with evidence. Never infer permission.

Match goal/branch. Check drafts first. Refresh missing/stale `.spec/specs/` briefs via `spec.py status`. Enter `elsewhere` worktree.

`/spec` routes an unbound goal to `plan`, an unfrozen bound package to `update`, a frozen one to `spec.py next`.

- `/spec <goal>` starts/resumes. `/spec plan <goal>` [plans](references/plan.md); edit only the [package](references/format.md) in its checkout until `plan-go`.
- `/spec repair <slug>` plans against an archive.
- `/spec run [goal]` follows `next`. Uncommitted [two-call quick path](references/exec.md#quick-path): explicit small reversible fixes only, clean named branch, no drafts or active work.
- Before every delegation and before editing with `Parallel:` or workers, follow [preflight](references/exec.md#standard-path).
- Remove scoped debris and empty generated dirs. Standard tasks need `spec.py verify <id>` checkpoint commits.
- Failure, required review or `reset_recommended`: [recover](references/exec.md#delivery-recovery).
- Before `/spec check` audit scope, callers, deps and docs for dead code, duplicates and stale links. Fix proven leftovers; keep and flag doubts. Run `spec.py check`; report outcome, evidence and finish. `--check-only` diagnoses.
- `/spec push`: [delivery](references/git.md#push). `/spec status`: next action and counts. `/spec doctor`: runtime and hooks. `/spec purge`: untrack records, keep files. `/spec learn [topic]`: [distill lessons](references/exec.md#learning).

## Autonomy Contract

Ask the user as a last resort, not the first. To climb the ladder, use repo facts, frozen policy, then reversible in-scope decisions. Re-asking what evidence already answers is a violation. [Park](references/exec.md#decisions) missing authority (at most four cards, once per package). Continue independent work. Never delegate repairs to users.

Spec owns [Git](references/git.md). Check commit authority. Never bypass hooks or stash, reset or absorb user work. Dependencies and compatibility breaks need charter authority. Irreversible forks require `by: user <reference>`.

[Design](references/philosophy.md) · `spec-harness update` (`--check`, fallback `~/.local/bin/spec-harness`).
