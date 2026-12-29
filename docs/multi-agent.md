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

## 3. Continuous dispatch from the main session

Run these commands in the bound checkout. Set A and B to the returned tokens. The host supplies THREAD and ABS_DIR when it launches an isolated child for B. Main implements A concurrently.

```sh
spec.py next --json
spec.py claim task-a --worker main
spec.py claim task-b --worker slot-b
spec.py next --task task-b --json
spec.py report task-b --token "$B" --worker "$THREAD" --source "$ABS_DIR" --state running
spec.py verify task-a --token "$A"
spec.py next --json
spec.py report task-b --token "$B" --state submitted
spec.py verify task-b --token "$B"
spec.py status --json
```

- Omit the task ID to claim the first available task under lock. Refresh on contention. Refill after each checkpoint. If C depends only on A, start C while B is still running.
- Before each dispatch, the main session checks the actual model, its capability and the required reasoning effort against the [delegation rules](../references/exec.md#delegation). Share only the necessary facts from `next --task`, never the claim token or landing command. For mechanical work, main supplies the full steps, boundaries, assertions and stop conditions. The worker executes once, regardless of model strength.
- Give each child a separate worktree or clone at current HEAD. Children only work in scope, test and return results. Main maps host messages to reports with optional `--note`. Release on launch failure. Without authorization or isolation, use serial verification.
- Running, blocked and submitted claims reserve boundaries until released or expired. Each claim or report sets a fresh 1800-second lease by default. Use `--ttl` for 1–86400 seconds and renew early. Only verified checkpoints unlock dependencies. On failure, main checks raw evidence and the latest `next --task` directive before deciding whether to dispatch again. Mechanical workers never retry on their own.
- On restart reconcile `workers` from `status --json` with host IDs. Stop old writers before release or takeover. Expired tokens are invalid. Preserve worktrees, inspect `source` or `previous_source` and explicitly select any reused path. Wait for host events when all slots are busy.
- Local leases live in the common Git directory at `spec-locks/<slug>.json` until standard closure. Tokens fence stale work and are readable by local repository processes. Separate clones report through main. Main alone runs final `spec.py check`.
