---
name: spec
description: >-
  Spec Harness makes substantial work recoverable and verifiable. Use for explicit Spec requests,
  Spec Harness updates, or work that needs durable acceptance criteria, checkpoints or delivery.
  Skip routine small edits, read-only investigation and experiments unless explicitly requested.
---

# Spec Workflow

Start with the outcome. What could still be wrong if every planned command passed? Close that gap before freezing the plan.

Run `python3 <skill-dir>/scripts/spec.py` from the target checkout (below, `spec.py`; add `--json` for detail). Slash intents are agent instructions, not CLI subcommands.

## Find the next action

Use the session brief. If it is missing or stale, run `spec.py status` when `.spec/specs/` exists. Match the goal and branch before resuming. For `elsewhere`, enter the reported worktree. Check the inventory for existing drafts before creating another package. If the tree is absent, start from the goal.

`/spec` routes an unbound goal to `plan`, an unfrozen bound package to `update`, and a frozen one to `spec.py next`. For an explicit small reversible fix on a clean checkout with no active package or draft, see the [two-call quick path](references/exec.md#quick-path). Quick leaves verified edits unstaged and never commits.

## Plan and execute

1. [Plan](references/plan.md) backward from observable failure. Map each criterion to a task and a command that would catch it. Before `plan-go`, edit only the [v3 package](references/format.md) under `.spec/specs/YYYY-MM-DD_slug/`. Continue in the checkout returned by Go. Keep foreign staged paths out. Leave unrelated unstaged edits untouched.
2. Follow `next`. Edit within the ready task's boundary, audit the diff, then run `spec.py verify <id>`. Standard verification commits checkpoints. A raw test pass or checked box cannot advance the graph. For optional `Parallel:` work see [execution](references/exec.md#standard-path).
3. On failure inspect `runs.jsonl`, change the hypothesis or continue independent work. Preserve frozen acceptance. Use `plan-amend` for authorized revisions. Follow [recovery](references/exec.md#delivery-recovery) for blocks, review or `reset_recommended`.
4. If review is required, obtain an independent pass for the exact candidate tree. At delivery run `spec.py check`. It rechecks distinct frozen commands on the candidate tree, archives and applies V4 for standard packages. `--check-only` only diagnoses. Report the outcome, evidence and actual finish. An archived package with a pending handoff still needs authorized `spec.py push`.

## Autonomy Contract

The user is the last resort, not the first. Use evidence to climb the ladder from repository evidence to frozen policy to reversible in-scope decisions. Re-asking what evidence already answers is a violation. Park unauthorized choices (at most four cards, once per package). Continue independent work. Never assign repairs to the user.

Check authority before committing steps. Spec owns [commit, archive, merge and push](references/git.md). Never bypass hooks, stash or absorb user work. Require charter authority for dependencies and compatibility breaks, and `by: user <reference>` for irreversible forks.

## Entry & Sub-Intents

| Invocation | Intent |
| --- | --- |
| `/spec <goal>` | Start or resume |
| `/spec plan <goal>` | Draft or refine, lint, freeze |
| `/spec run [goal]` | Resume or quick fix |
| `/spec repair <slug>` | Plan a linked repair |
| `/spec check` | Verify and deliver |
| `/spec push` | Retry authorized merge or push |
| `/spec doctor` | Diagnose runtime, hooks and hygiene |
| `/spec status` | Read state, next action and counts |
| `/spec purge` | Remove Spec records from Git tracking, keep files |
| `/spec learn [topic]` | Distill project knowledge into `.spec/skills` |

[Design principles](references/philosophy.md). Stable releases: `spec-harness update` (`--check`, fallback `~/.local/bin/spec-harness`).
