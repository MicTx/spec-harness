# Git Ownership

Standard packages bind a non-protected branch in `Binding`; Go creates `spec/<slug>` only from a protected branch. Execution never switches away from its frozen binding.

On a protected branch standard Go creates `.spec/worktrees/<slug>`, moves the package, and freezes a clean baseline there; it never copies pre-existing uncommitted changes. Concurrent packages use separate worktrees. If lint fails after the move, resume Go in that worktree. The charter resolves at the primary checkout; Go never writes it.

Quick fixes instead stay on the original branch and checkout; they leave verified product changes unstaged, without a commit. Standard verifies create `wip(<slug>): <task>` commits; delivery archives and commits. V4 `commit` stops locally, `merge` merges to the remote default branch and cleans the local delivery branch/worktree, and `push` also pushes and deletes the remote delivery branch. Dirty or locked linked worktrees are always preserved with a warning.

Runtime ephemera (`/.spec/worktrees/`, `/.spec/cache/`, `/.spec/specs/*/state.json`) are excluded automatically in `<common-git-dir>/info/exclude` without modifying tracked `.gitignore`. On package closure, `done` drops advisory `state.json`, clears standard `.git/spec-freezes/<slug>` sentinels (preserving quick receipts), and prunes obsolete quick active exclude rules; `merge`/`push` also run `git worktree prune`. Use `spec.py doctor` / `doctor --fix` to audit and safely sweep post-PR merged worktrees, prunable metadata, orphan standard freezes, and missing runtime excludes.

For V4 `merge`/`push`, `done` preflights unique worktree bindings, the target checkout, remote, and residual dirt before archiving; ambiguity fails without destroying user changes.

Handoff runs checkout → merge → optional push. A failed merge aborts; a failed push leaves the completed merge for retry.

Final verifies target a Git product tree from a private index. Architecture contracts are source; Spec records are not. The delivery commit's `Spec-Proof` binds the archive to this tree at the Git boundary. Receipts detect inconsistent evidence; they are not signatures against someone who controls Git and the runtime.

Never bypass hooks, overwrite, reset or stash user changes to satisfy a gate. Session hooks guard Git actions while a package is active (or while an archived `V4 merge`/`push` handoff is still pending) and release completed `V4 commit` archives and quick fixes for normal Git use. Pre-tool parsing ignores heredoc bodies, targets outside the bound repo (`cd`/`-C`/`--git-dir`), and read-only commands (`git grep --no-verify`). This is host policy, not an OS sandbox. Checkpoints never consume unrelated staged entries; cumulative outside commits block, and merge/push requires a clean target. `P0` permits a local commit only. Git hooks installed by 2.2.0 and earlier are retired automatically (renamed `<hook>.spec-retired-<UTC>`) at session start, before committing lifecycle commands and by `doctor --fix`; hooks without the Spec marker are never touched.
