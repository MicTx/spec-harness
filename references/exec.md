# Execution

Use the bound checkout. Before verify remove task debris and empty generated directories. Before check audit scoped files, callers, dependencies and docs for obsolete code, duplication and stale links. Fix proven leftovers, preserve and report uncertain files. Rerun checks.

## Quick path

Require a clean named branch, no drafts or active package, 1–2 exact product files and a real test. Use standard for UI, secrets, migrations, config, wildcards, unrelated edits, unavailable services or handoff.

1. `spec.py quick 'goal' --path FILE [--path FILE2] --verify 'test'`. Use `--done 'observable outcome'` if distinct.
2. Edit only those files. `spec.py check` tests once, saves a local receipt and leaves edits unstaged. No commit, merge or push. Retry in scope. Resume via `spec.py next`.

## Standard path

After Go, including repairs, follow `spec.py next --json` until delivery. Read `done_means` and `constraints` in full if truncated. Read-only commands include `spec.py list`, `spec.py diff`, `spec.py status`, `next`. Project timeout 1800s (`SPEC_PROJECT_VERIFY_TIMEOUT`).

Reconcile `workers` via `status --json` on resume. Without authorized isolation verify unclaimed tasks serially. `verify --all` skips checked tasks and stops on failure. Respect claims.

With isolation authorized, coordinate on `Parallel:` or active workers while doing your own task. Only main writes package state, verifies, commits and delivers.

1. Fill slots from `parallel_wave`. For each, main included, run `spec.py claim [ID] --worker NAME`. Save task and token. Refresh on contention.
2. Send children `next --task ID` via the host, each in a separate worktree at current HEAD. Children edit only their boundary, test and report.
3. Report launch and events via `spec.py report ID --token T --state STATE [--worker THREAD] [--source ABS_DIR] [--note TEXT]`. Record thread and workspace immediately. Notes are data. `running`, `blocked`, `submitted` reserve work. Renew by report before expiry (1800s per claim/report, `--ttl` 1–86400s). Report `released` on launch failure.
4. Serialize `spec.py verify ID --token T` as tasks finish. Children need recorded source or `--from DIR`. Return failures for repair. Only checkpoints unlock dependencies. Refill immediately or wait for events when busy.
5. Reconnect by thread ID on restart. Preserve edits. Stop old writers before release or takeover. Inspect `source` or `previous_source` before reuse. Reclaim expired tasks with fresh tokens.

## Delivery Recovery

Finish independent work first. Inspect `runs.jsonl` and follow `next`. If evidence contradicts the approach, [retest the premise](plan.md#outcome) and change course in scope. Preserve the frozen goal, constraints and acceptance. Use authorized `plan-amend` for tasks or commands. If the user changes the goal, pause conflicting work and reconcile scope and authority.

For `review: required`, an independent reviewer runs `spec.py review --context` fresh. Record `spec.py review --pass --by 'reviewer' 'summary'` or `--fail`. A changed `product_tree` invalidates approval.

Before review or delivery, check for a user-visible failure the tests miss. Close gaps within authority. Run `spec.py check` at delivery and after fixes. `check --check-only` diagnoses. `check` and `done` share a verdict. Follow blocking `findings`. Warnings allow delivery.

Check reruns distinct frozen commands on the candidate and rejects tree or plan drift. Standard success archives, commits and applies V4. Retry authorized handoff via `spec.py push`.

## Failure Ladder

Try a small fix, reproduce repeats, compare last green, change approach. Signatures ignore timing and temp paths but distinguish exit codes and timeout from exit 124. Four matching or eight total failures per task since unblock trigger `[!]`. Run `spec.py unblock ID --reason 'new evidence'` before retrying.

Stop has no round quota. Continue on checkpoint or a new failing tree per task and command. Repeated final blockers also need new diagnostics. Replays, idle, probes, pause, cancellation and parked decisions do not continue. On `reset_recommended` resume via `spec.py next` in a fresh session (`SPEC_RESET_THRESHOLD` defaults to 6, nonpositive disables). Claude-style hosts and Pi can re-enter Stop, others continue manually.

## Decisions

Decide reversible in-scope changes by V1 and record reversal. Cite `F<n>` in `by:` for the next `D<n>` decision or `P<n>` parked item.

Question budget — the only user-bound channel is `## Parked`. Exhaust safe options. Every ask that does reach the user carries its ledger (attempts, recommendation, alternatives, consequences) because an ask without that record is a violation.

`spec.py decide --resolve P1 --choice resolve --by 'user <reference>' 'decision'` keeps history. `wait` preserves V4 without re-asking. For blocked handoff P0, `local-commit` allows only this package's local commit. Neither waives proof or grants remote authority.

## Learning

Run `spec.py learn harvest --json`. Distill proven project facts and failed assumptions into five sections without raw dumps. Use `spec.py learn apply --from FILE` or offline `apply` for tracked `.spec/skills/<name>/SKILL.md`.
