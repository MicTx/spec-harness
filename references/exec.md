# Execution

## Quick path

Entry rules plus 1-2 exact files and a real test. Standard for UI, secrets, migrations, config, globs, unrelated edits, missing services or handoff.

1. `spec.py quick GOAL --path FILE [--path FILE2] --verify TEST [--done OUTCOME]`
2. Edit only these files. `spec.py check` tests once; local receipt, unstaged edits, no commit/merge/push. Retry in scope; resume via `next`.

## Standard path

### Delegation

Before dispatch/retry/model change check scope and authority. Resolve aliases. Rate actual models by comparable results and specs (version, quantization, total vs active MoE parameters), not name or task ease.

| Capability | Effort floor | Beyond goal, scope, authority and proof |
|---|---|---|
| Strong | medium | Can design and test |
| Medium | high | Give approach, steps, checkpoints, escalation rules |
| Weak/unknown | highest (at least high) | Deterministic E2E only |

Explicitly set effort supported by host and model. Honor stricter rules (e.g. local models: highest). If identity, mapping or required effort is unclear or unavailable, do not dispatch; report why. No downgrade or substitution.

**E2E for all mechanical work, any model.** Main keeps decisions and high-risk steps. Give one outcome, prerequisites, inputs, cwd, read/write limits, exact reviewed command or steps, timeout, step assertions, expected exit code and evidence path. Writes: isolation, outputs, cleanup. Fill gaps first.

E2E worker: execute once verbatim; stop on mismatch/error. No retries, extras, test edits, commits or delegation. Return PASS/NO_CHANGE/BLOCKED, raw exit code, key output and paths. Missing proof: BLOCKED. Main checks actual model, args and evidence, diagnoses failures; never repeat side effects. Requested effort isn't proof.

### Coordination

After Go follow `spec.py next --json` to delivery. Read full `done_means` and `constraints`. Read-only: `spec.py list`, `spec.py diff`, `status`, `next`. `SPEC_PROJECT_VERIFY_TIMEOUT`: 1800s.

Only main updates state, verifies, commits and delivers. `verify --all` skips checked tasks; stops on failure. Without isolation approval verify unclaimed tasks serially. With approval, for `Parallel:` or workers:

1. Fill `parallel_wave` (main too): `spec.py claim [ID] --worker NAME`. Keep ID/token; refresh on contention.
2. Give each child a separate HEAD worktree and `next --task ID` facts, not tokens/landing commands. Edit in bounds, test, report. Read-only helpers never edit.
3. `spec.py report ID --token T --state STATE` on events; add `--worker THREAD --source ABS_DIR` at launch. `--note` is data. `running/blocked/submitted` reserve work; renew before expiry (1800s per claim/report; `--ttl` 1-86400s). Launch failure: `released`.
4. Serialize `spec.py verify ID --token T` as tasks finish (child source or `--from DIR`). Only checkpoints unlock dependencies. Refill or await events.
5. Resume by `status --json` and thread ID. Stop writers before release/takeover; keep edits. Inspect `source`/`previous_source` before reuse. Reclaim expired tasks with new tokens.

## Delivery Recovery

Follow `runs.jsonl` and `next`. [Retest](plan.md#outcome) contradictions; preserve frozen goal, constraints and acceptance. Task/command changes need authorized `plan-amend`. New goal: pause conflicts; reconcile scope/authority.

`review: required`: fresh independent `spec.py review --context`, then `spec.py review --pass --by NAME SUMMARY` or `--fail`. Changed `product_tree` voids approval.

Check user-visible gaps before review/delivery. Fix in scope; recheck. `check`/`done`: clear blocking `findings`; warnings pass. Check reruns distinct frozen commands on candidate, rejects tree/plan drift and archives standard success per [V4](git.md). Retry authorized handoff via `spec.py push`.

## Failure Ladder

Try a small fix, reproduce repeats, compare last green, adapt. Signatures ignore time/temp paths but distinguish exits and timeout vs 124. Per task since unblock, 4 matching or 8 total failures trigger `[!]`; retry after `spec.py unblock ID --reason 'new evidence'`.

Stop: checkpoint or new failing tree per task/command, no quota. Repeated final blockers also need new diagnostics. No replay, idle, probe, pause, cancel or parked continuation. `reset_recommended`: resume via `next` in a fresh session (`SPEC_RESET_THRESHOLD`: 6; nonpositive disables). Claude-style hosts and Pi can re-enter; others resume manually.

## Decisions

Decide reversible in-scope changes by V1; log reversal. Cite `F<n>` in `by:` for next `D<n>` or `P<n>`.

Question budget: the only user-bound channel is `## Parked`. Exhaust safe options. Every ask that does reach the user carries its ledger (attempts, recommendation, alternatives, consequences); an ask without that record is a violation.

`spec.py decide --resolve P1 --choice resolve --by 'user <ref>' 'decision'` keeps history. `wait` keeps V4 without re-asking. P0 `local-commit`: this package only. Neither waives proof nor authorizes push.

## Learning

`spec.py learn harvest --json`: distill proven project facts and failed assumptions into five sections, no dumps. `spec.py learn apply --from FILE` or offline `apply` tracks `.spec/skills/<name>/SKILL.md`.
