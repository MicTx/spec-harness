# Multi-Agent Parallel Execution (`parallel_wave` + `verify --from`)

[中文](multi-agent.zh.md)

Spec Harness stays host-agnostic and works identically on single-agent and multi-agent runtimes: **Spec owns the deterministic wave schedule, cold-start task briefs, boundary audit, and atomic slice landing; the host runtime owns spawning subagents, worktrees, or clones.** When the host does not support parallel subagents, execution falls back seamlessly to sequential `spec.py verify <id>`.

---

## 1. Execution Model

1. **Planning stays non-blocking (`PLAN-002`)**: During `plan-lint`, if two independent tasks (neither is a dependency ancestor of the other) declare overlapping file boundaries, Spec emits a `PLAN-002` `severity: "warning"`. It never blocks `plan-go` and never skips `expect: red` probes; splitting boundaries or adding `depends-on` lets Spec schedule those tasks in parallel.
2. **Deterministic wave scheduling (`next`)**: `spec.py next --json` returns:
   - `parallel_wave`: the current wave of ready tasks with mutually disjoint boundaries (greedy partition of `ready`).
   - `ready_tasks`: per-task objects (`id`, `title`, `boundary`, `verify`, `expect`, `criteria`, `directive`, `conflicts_with`).
   When `len(parallel_wave) >= 2`, the concise `next` brief appends one `Parallel:` line (`Parallel: task-a, task-b (next --task <id>; verify <id> --from <dir|rev>)`). Single-task or serial waves emit zero extra bytes.
3. **Cold-start worker briefs (`next --task <id>`)**: Before spawning a worker, run:
   ```sh
   python3 <skill-dir>/scripts/spec.py next --task <task-id>
   ```
   (or add `--json`). It emits a self-contained worker card containing `goal`, `charter`, strict `boundary` paths, `criteria`, `verify`, latest failure `directive`, and the landing command (`spec.py verify <id> --from <worker-dir-or-rev>`).
4. **Isolated verification and atomic landing (`verify <id> --from <dir|rev>`)**: As each worker finishes, the coordinator lands slices sequentially with:
   ```sh
   python3 <skill-dir>/scripts/spec.py verify <task-id> --from <worker-dir-or-rev>
   ```
   `<worker-dir-or-rev>` can be a sibling Git worktree directory, a separate Git clone directory, or a Git revision (commit/branch/tag) in the repository.

---

## 2. Safety & Failure Semantics

- **Cross-worktree package lock**: `spec.py verify` holds an advisory Git lock (`spec-locks/<slug>.lock` under Git common dir) so concurrent `verify` calls serialize cleanly around checkpoints and `runs.jsonl`.
- **Fail-closed boundary audit**: `verify --from` computes changes against the common ancestor with package `HEAD`. Any modified, added, or deleted path outside the task's frozen `boundary` aborts immediately before touching the package checkout or recording a checkpoint. Symlinks escaping the repository root and gitlink changes are rejected.
- **Private candidate verification (clean root on failure)**: Spec extracts the worker slice (3-way merging against `HEAD` if another sibling landed first) into a temporary Git index and private candidate checkout (`materialize_tree`) and runs the frozen `verify` command *there*. If `verify` fails, **the package checkout remains completely clean**, `runs.jsonl` records the failed attempt (`sig`, `directive`, `source`), and other parallel workers can still land without conflict.
- **Atomic slice apply & rollback**: Only on `verify` exit `0` does Spec write the verified files to the package checkout and create the `wip(<slug>): ...` `Spec-Verify` checkpoint commit. If the commit itself fails, Spec restores prior working-tree files and index state and records `checkpoint_error`.

---

## 3. Host Recipes

### Antigravity (`/swarm`, `/teamwork` / `run_workflow`)

- **With `/swarm`**: Inspect `spec.py next --json`. When `len(parallel_wave) >= 2`, treat Spec as the coordinator's task DAG:
  - Fetch each worker brief via `spec.py next --task <id>`.
  - Spawn one swarm worker per `id` with `workspace: "share"` (Git worktree) or `workspace: "branch"` (isolated clone), instructing the worker **never** to run `spec.py verify`, `git commit`, or `git push`, and **only** to edit files inside its `boundary` and run its own local sanity check before reporting done.
  - When a worker finishes, run `spec.py verify <id> --from <worker-workspace>` in the package checkout; if a `Merge conflict` or failure occurs, send the `directive` back to that worker or resolve cleanly.
- **With `run_workflow` (`/teamwork`)**: Fan out `parallel_wave` with `parallel([lambda tid=t: agent(prompt=task_brief(tid)) ...])` and iterate landing each returned workspace/branch via `spec.py verify <tid> --from <dir|rev>`.

### Claude Code / Subagent Worktrees

- For each task in `parallel_wave` (`len >= 2`), launch an isolated worktree subagent (`isolation: "worktree"`) seeded with `python3 <skill-dir>/scripts/spec.py next --task <id>`.
- Tell each subagent which `boundary` files it owns and instruct it to commit or leave its changes in its worktree without touching `.spec/`.
- Land completed worktrees sequentially from the main package checkout with `spec.py verify <id> --from <worktree-path>` (or `<worker-branch>`), then inspect updated `spec.py next` for the next wave or `/spec check`.
