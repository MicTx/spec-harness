# Post-Closure Hygiene and `.gitignore` Guide

[中文](git-hygiene.md) · [Documentation index](README-en.md) · [Git workflow](git-workflow.en.md) · [Root README](../README-en.md)

This guide answers two operational questions:

1. **Which files under `.spec/` belong in Git, which belong in `.gitignore`, and which does the harness hide automatically?**
2. **What does Spec Harness clean up automatically after a package closes, what does it preserve, and how do you sweep post-PR leftovers?**

## `.spec/` and `.git/` Asset Matrix

| Category | Paths | Policy | Purpose |
| --- | --- | --- | --- |
| **Always tracked (source contracts & shared skills)** | `.spec/architecture/`, `.spec/skills/` | Committed to Git | Architecture contracts and `/spec learn` business skills are shared repository knowledge; `spec.py purge` never untracks them |
| **Always local (runtime ephemera)** | `.spec/worktrees/`, `.spec/cache/`, `.spec/specs/*/state.json`, `.git/spec-freezes/` | **Never committed**; harness writes `.git/info/exclude` automatically | Isolated worktrees, archive branch index cache, hook session snapshots, and freeze sentinels; prevents dirty status and accidental nested gitlink commits |
| **Team policy choice (evidence & local config)** | `.spec/specs/` (including `archive/`), `.spec/charter.md`, `.spec/plans/`, `.spec/docs/`, `.spec/artifacts/` | Choose **Tracked mode** (default) or **Local-only mode** (`spec.py purge` / `.gitignore`) | Controls whether task packages and archives are shared in Git |

## Three-Layer Ignore Model (Why `.gitignore` Is Never Auto-Edited)

Spec Harness **never silently edits your repository's `.gitignore`**. Auto-mutating tracked `.gitignore` forces one developer's tooling choices onto teammates and adds noise to pull requests. Responsibilities stay separated across three layers:

1. **Repo-local runtime layer: `<common-git-dir>/info/exclude` (managed automatically)**
   - `plan-go`, `quick`, `done`, `push`, and `doctor --fix` idempotently write a `# Spec Harness runtime state` block covering the primary checkout and every linked worktree:
     - `/.spec/worktrees/`
     - `/.spec/cache/`
     - `/.spec/specs/*/state.json`
   - Leaves working-tree diffs completely clean without touching tracked files.
2. **Project-shared layer: repository `.gitignore` (explicitly committed by the team)**
   - Copy one of the two templates below if you want fresh clones to inherit the same evidence policy automatically.
3. **Machine-global layer: `~/.config/git/ignore` (`core.excludesfile`)**
   - When using Spec Harness in a foreign or upstream open-source repository where you should not touch `.gitignore`, either add local evidence rules to your global ignore file or run `spec.py purge` (which writes only `.git/info/exclude`).

### Template A: Tracked-Evidence Mode (Default — Share `.spec/specs/`)

Use when your team commits task packages and delivery archives, and only wants runtime ephemera and personal config ignored:

```gitignore
# Spec Harness runtime state (always local)
/.spec/worktrees/
/.spec/cache/
/.spec/specs/*/state.json

# Optional: keep personal charter / lessons local
/.spec/charter.md
/.spec/lessons.md
```

### Template B: Local-Only Evidence Mode (Track Source, `.spec/architecture/`, and `.spec/skills/` Only)

Use when commits should carry only product code, architecture contracts, and shared skills while packages and archives remain machine-local:

```gitignore
# Spec Harness local evidence (architecture contracts & skills stay tracked)
/.spec/specs/
/.spec/docs/
/.spec/plans/
/.spec/archive/
/.spec/autoplan/
/.spec/autorun/
/.spec/artifacts/
/.spec/cache/
/.spec/worktrees/
/.spec/charter.md
/.spec/lessons.md
```

### Pitfall: The Git Tracking Trap

If `.spec/specs/` was already committed earlier, **adding it to `.gitignore` alone does not stop Git from tracking and re-committing changes**. Preview and switch losslessly with `spec.py purge`:

```bash
python3 scripts/spec.py purge --check   # Read-only preview of tracked entries and disk bytes
python3 scripts/spec.py purge           # Safe git rm -r --cached + info/exclude; keeps all local files intact
```

`purge` keeps every file byte on disk and never commits, pushes, or rewrites history.

## Post-Closure Automatic Cleanup Matrix

| Closure Path | `state.json` | `.git/spec-freezes/<slug>` | Quick `info/exclude` | Linked Worktree & `worktree prune` | Local `spec/<slug>` Branch | Remote Branch |
| --- | --- | --- | --- | --- | --- | --- |
| **Quick (`worktree`)** | Deleted before archive | **Preserved** (used by `next`/`status` to verify the quick receipt) | Prunes stale active rule, keeps archive rule (skipped in local mode) | None created | None created | Untouched |
| **Standard `V4=commit`** | Deleted before archive | Deleted after delivery commit | N/A | **Preserved** (branch not merged yet; ready for review/PR) | **Preserved** | Untouched |
| **Standard `V4=merge`** | Deleted before archive | Deleted after delivery commit | N/A | Removes clean unlocked worktree + `git worktree prune` after merge | Safe `git branch -d` | Untouched |
| **Standard `V4=push`** | Deleted before archive | Deleted after delivery commit | N/A | Removes clean unlocked worktree + `git worktree prune` after verifying the remote default branch | Safe `git branch -d` | Pushes the delivery branch first and deletes it after merging and verifying the default branch |

### Task cleanup

Before each checkpoint, remove temporary files, empty generated directories and obsolete code introduced by the task. Review callers, dependencies, docs and examples before delivery. Automated checks cover changed files within scope and flag patch rejects, editor backups and new broken relative Markdown links. Use project tests to assess unused dependencies, duplicate code and outdated instructions. Preserve and report uncertain files.

`/spec push` reviews outgoing commits and working changes, removes confirmed task debris, updates affected docs and examples, and reruns relevant checks. For quick and unpackaged work, `spec.py push --json` returns `unpackaged`. Commit the reviewed changes by topic, then use `spec.py push --prepared` to check the clean tree and complete delivery. Default and protected branches push in place. A failed default-branch push or remote branch deletion keeps the local delivery branch for retry. Remote deletion requires the verified source head.

After verifying publication of the default branch and deleting the remote delivery ref, Spec saves Quick archives and Git receipts in the primary checkout before removing the merged worktree and local branch. A conflicting archive or failed save preserves the source for retry and reports the cause. `push --prepared` can reclaim the host checkout verified by that delivery. Other external checkouts still require a matching archive binding and HEAD `Spec-Proof` for cleanup with `doctor --fix`. Cleanup can discard recognized ignored caches and `.DS_Store`. Active packages, unsaved evidence and unrecognized ignored files prevent removal.

### Safety Invariants

- **Never `--force` a dirty worktree**: any linked worktree with uncommitted or untracked user files is preserved along with its branch and surfaced as a `cleanup` warning.
- **Honors `git worktree lock`**: run `git worktree lock .spec/worktrees/<slug>` to shield a worktree from automatic removal.
- **Safe `git branch -d` only**: never runs `-D` against unmerged commits.

## Post-Hoc Sweeping: `spec.py doctor` and `--fix`

After a `V4=commit` branch is merged externally via a pull request, or after a manual directory deletion or interrupted run, use `doctor` to audit and safely sweep leftovers:

```bash
python3 scripts/spec.py doctor          # Read-only audit (host hooks, legacy Git hooks, repo hygiene)
python3 scripts/spec.py doctor --fix    # Restores runtime excludes, prunes metadata, removes clean unlocked merged worktrees & orphan standard freezes
```

`doctor --fix` never touches dirty worktrees, unmerged branches, locked worktrees, active package freezes, or quick-delivery archive receipts.

### Recommended Global Git Setting

When running frequent short-lived delivery branches and worktrees, prune stale remote-tracking refs automatically on fetch:

```bash
git config --global fetch.prune true
```
