# Git ownership

Standard Go binds the current non-protected branch. From protected branches it creates `spec/<slug>` in `.spec/worktrees/<slug>` and moves only the package. Resume there even after lint failure. Keep the frozen binding. Separate concurrent packages by worktree. Go reads the primary charter without writing it.

Foreign staged paths block checkpoints. Outside commits block delivery. Leave unrelated unstaged changes alone. They normally warn and trigger private candidate verification. Final checks use a private Git index including architecture contracts and excluding Spec records. `Spec-Proof` binds archive and product tree. Receipts detect inconsistencies but cannot authenticate a hostile Git/runtime owner.

Standard verification commits `wip(<slug>): <task>`. After archive and delivery commit:

- V4 `commit` stops locally.
- `merge` merges into the remote default branch and cleans local delivery branch/worktree. Preserve dirty or locked worktrees with warnings.
- `push` also pushes and deletes the remote delivery branch.

Before archiving for merge/push, require unique bindings, valid remote, clean target and no residual dirt. Checkout precedes merge. Merge failure aborts. Push failure retains the merge for retry.

Session hooks guard active packages and pending handoffs until completion. Pre-tool guards ignore heredoc bodies, outside targets (`cd`, `-C`, `--git-dir`) and reads like `git grep --no-verify`. They provide no OS isolation. Start, committing commands and `doctor --fix` rename marked legacy Git hooks through 2.2.0 to `<hook>.spec-retired-<UTC>`. Preserve unmarked hooks.

Shared `info/exclude` covers `.spec/worktrees/`, `.spec/cache/` and `.spec/specs/*/state.json` without tracked ignore edits. Closure removes advisory state, standard `.git/spec-freezes/<slug>` sentinels and obsolete quick exclusions, retaining quick receipts. Merge/push also prune worktrees. Use `spec.py doctor` to audit merged worktrees, prunable metadata, orphan freezes and missing excludes. Add `--fix` for safe cleanup.

## Unpackaged handoff

When no deliverable archive binds the branch (none at all, or only quick archives), `/spec push` does not fail: it returns `state: unpackaged` and the `--json` card lists the dirty `files`. Group them by topic, commit each batch with a conventional message, and push it, checking the remote head. Commits and pushes need the user's explicit authorization. An active package bound to the branch, or a local archive that exists only in the primary worktree, still errors; an explicit `--slug <quick>` push still errors: a quick package has no commit to deliver.

