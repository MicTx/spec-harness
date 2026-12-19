# Git ownership

Audit the diff and remove proven debris. Follow [cleanup and verification](exec.md) before delivery.

Standard Go binds the current non-protected branch. From protected branches it creates `spec/<slug>` in `.spec/worktrees/<slug>` and moves only the package. Resume there even after lint failure. Keep the frozen binding. Separate concurrent packages by worktree. Go reads the primary charter without writing it.

Foreign staged paths block checkpoints. Outside commits block delivery. Leave unrelated unstaged changes alone. They normally warn and trigger private candidate verification. Final checks use a private Git index including architecture contracts and excluding Spec records. `Spec-Proof` binds archive and product tree. Receipts detect inconsistencies but cannot authenticate a hostile Git/runtime owner.

Standard verification commits `wip(<slug>): <task>`. After archive and delivery commit:

- V4 `commit` stops locally.
- `merge` merges into the remote default branch and cleans local delivery branch/worktree. Host-created worktrees need matching archive binding and tip proof. Keep busy, dirty, locked or unsaved worktrees and report warnings.
- `push` also pushes and deletes the remote delivery branch.

Before archiving for merge/push, require unique bindings, valid remote, clean target and no residual dirt. Checkout precedes merge. Merge failure aborts. Push failure retains the merge for retry.

Session hooks guard active packages and pending handoffs until completion. Pre-tool guards ignore heredoc bodies, outside targets (`cd`, `-C`, `--git-dir`) and reads like `git grep --no-verify`. They provide no OS isolation. Start, committing commands and `doctor --fix` rename marked legacy Git hooks through 2.2.0 to `<hook>.spec-retired-<UTC>`. Preserve unmarked hooks.

Shared `info/exclude` covers `.spec/worktrees/`, `.spec/cache/` and `.spec/specs/*/state.json` without tracked ignore edits. Closure removes advisory state, standard `.git/spec-freezes/<slug>` sentinels and obsolete quick exclusions, retaining quick receipts. Merge/push also prune worktrees. Use `spec.py doctor` to audit merged worktrees, prunable metadata, orphan freezes and missing excludes. Add `--fix` for safe cleanup.

## Unpackaged handoff

With no bound standard archive, `/spec push` returns `state: unpackaged` and dirty `files` in `--json`. Audit by topic before authorized commits and push. Verify remote HEAD. Active bindings, primary-only local archives and explicit quick slugs still fail.
