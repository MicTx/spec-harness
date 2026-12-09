# Agent Skill Learning (`/spec learn`)

[中文](learn.zh.md) · [Documentation index](README-en.md) · [Hygiene & `.gitignore`](git-hygiene.en.md) · [Root README](../README-en.md)

`/spec learn [topic]` harvests operational signals from Spec packages, Git history, and repository-linked agent sessions, then distills them from first principles into Git-tracked business skills under `.spec/skills/<skill-name>/SKILL.md`.

Design background and literature mapping live in [ADR 0009](adr/0009-agent-learn-mechanism.md).

## Why Hybrid First-Principles Learning

Raw transcripts, commit logs, and run ledgers are noisy, repetitive, and often contain absolute paths or credentials. Spec Harness separates collection from synthesis so **no external LLM API key is ever required**:

1. **Deterministic harvesting (`learn harvest`)**: stdlib-only Python gathers, deduplicates, noise-filters, and redacts multi-source signals into a bounded **Signal Dossier** (`--json` + `agent_brief`).
2. **First-principles distillation (`learn apply`)**: either the active host agent session reasons over the dossier (`--from <file>`) or the built-in offline synthesizer extracts five structured dimensions without dumping raw logs.

## Input Sources

All three source families work offline and tolerate missing, empty, unreadable, or locked files:

- **Spec packages & local knowledge**: active `.spec/specs/<slug>/`, archived `.spec/specs/archive/<slug>/`, `lessons.md`, `charter.md`, `.spec/docs/`, and `.spec/plans/`.
- **Git history**: bounded commit log (`--max-commits`), `Spec:` / `Spec-Proof:` / `Spec-Verify:` footers, fix/revert/workaround commits, and co-changed file clusters.
- **Repo-local & host-local agent sessions**: matched strictly by normalized repository path and `git worktree list` paths (including historical `.spec/worktrees/` and `.claude/worktrees/` prefixes) across repo-local directories (`.spec/`, `.agents/`, `.zcode/`, `.claude/`, `.codex/`, `.pi/`) and host stores (`~/.claude`, `~/.codex`, `~/.pi`, `~/.gemini` including Antigravity `conversation_summaries.db` + matched `brain/` notes, `~/.zcode`, and `~/.dsh`).

Every extracted string is filtered for prompt/hook boilerplate, normalized across volatile tokens (timestamps, UUIDs, SHAs, retry counts) before deduplication, and redacted against canonical secret and local-path rules.

## Standard `.spec/skills/<skill-name>/SKILL.md` Format

Each generated skill follows the Agent Skills `SKILL.md` layout:

- YAML frontmatter with `name` (`^[a-z0-9][a-z0-9-]{0,63}$`) and concise operational `description`.
- Five required first-principles sections:
  1. `## Chain of Thought (Causal Reasoning)` — cause -> mechanism -> invariant
  2. `## Business Workflow` — precondition -> action -> verification steps
  3. `## Rules & Invariants` — `Always` / `Never` constraints and boundary conditions
  4. `## Problem-Solving Playbook` — signature -> root cause -> diagnostic probe -> verified fix
  5. `## Viable Paths & Tradeoffs` — option selection, tradeoffs, and reversal paths
- Preserved human block: `<!-- spec-learn:preserve:start -->...<!-- spec-learn:preserve:end -->` plus any custom user-authored headings.

## CLI Workflow

```bash
# 1. Harvest a bounded, redacted Signal Dossier (interactive / host-session mode)
python3 scripts/spec.py learn harvest --topic release --json

# 2. Apply distilled JSON or Markdown produced by the host agent session
python3 scripts/spec.py learn apply --skill release-workflow --from /tmp/distilled.md --json

# Or run offline end-to-end synthesis directly without --from:
python3 scripts/spec.py learn apply --topic release --json

# 3. Inspect or validate skills in .spec/skills/
python3 scripts/spec.py learn status --json
python3 scripts/spec.py learn validate --json
```

Useful flags: `--skill <name>`, `--topic <keyword>`, `--home <dir>`, `--session-dir <dir>` (repeatable), `--no-host-sessions`, `--max-commits N`, `--max-sessions N`, `--out <file>`, `--dry-run`, `--replace-description`.

## Incremental Evolution & Git Tracking

- **Idempotent append-only merging**: re-running `learn apply` keeps existing items unmodified, preserves `<!-- spec-learn:preserve:start -->...<!-- spec-learn:preserve:end -->` blocks and custom sections byte-for-byte in position, continues numbered workflow steps cleanly, deduplicates by normalized stem, and produces zero diff when inputs are unchanged.
- **Git-tracked product knowledge**: `.spec/skills/` is **not** ignored by `.gitignore` and **never** untracked by `spec.py purge` (matching `.spec/architecture/`). `plan-go`, `verify --from`, and `gate` treat `.spec/skills/` as a normal product path subject to task boundaries.
