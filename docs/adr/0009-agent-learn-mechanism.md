# ADR 0009: Hybrid First-Principles Agent Learn Mechanism (`/spec learn`)

Date: 2026-12-09
Status: Accepted

## Context

Spec Harness accumulates rich operational knowledge across three disjoint sources inside and around a repository:

1. **Spec packages and local memory** (active and archived `spec.md`, `tasks.md`, `runs.jsonl`, `completion-summary.md`, `lessons.md`, and `.spec/docs/` / `.spec/plans/`).
2. **Git history** (commits carrying `Spec:` / `Spec-Proof:` / `Spec-Verify:` footers, fix/revert/hotfix commits, and co-changed file clusters).
3. **Repository-linked agent sessions** (repo-local `.spec/`, `.agents/`, `.zcode/`, `.claude/`, `.codex/`, `.pi/`, as well as host-local stores for Claude Code, Codex, Pi, Gemini CLI, Antigravity, Zcode, and DeepSeek Harness).

Historically, a naive `learn` command risked either dumping raw logs verbatim (bloating context and leaking secrets/paths) or requiring an external LLM API key (`ANTHROPIC_API_KEY` / `OPENAI_API_KEY`), breaking offline and zero-API-key environments. Furthermore, project-wide operational knowledge belongs in Git-tracked `.spec/skills/<skill-name>/SKILL.md` directories rather than transient `.spec/specs/` evidence or `.git/info/exclude`.

## Survey of Mature Agent Learn Mechanisms

| Mechanism / Project | Reference URL | Core Mechanism | Noise Filtering & Abstraction | Skill Format & Evolution |
| :--- | :--- | :--- | :--- | :--- |
| **Voyager** (Wang et al., 2023) | https://arxiv.org/abs/2305.16291 <br> https://github.com/MineDojo/Voyager | Lifelong procedural Skill Library built from verified execution feedback | Retains only verified procedures; discards failed attempts after iterative repair | Append-and-refine skill library indexed by description |
| **ExpeL** (Zhao et al., 2023) | https://arxiv.org/abs/2308.10144 <br> https://github.com/LeapLabTHU/ExpeL | Non-parametric experiential learning comparing success vs. failure trajectories | Cross-trajectory comparison filters incidental noise into generalizable invariants (`ADD`, `EDIT`, `UPVOTE`, `DOWNVOTE`) | Insight/rule store updated via edit/merge operations rather than append-only logs |
| **Agent Workflow Memory (AWM)** (Wang et al., 2024) | https://arxiv.org/abs/2409.07429 <br> https://github.com/zorazrw/agent-workflow-memory | Online/offline workflow induction abstracting concrete traces into parameterized subroutines | Strips instance-specific literals and collapses repetitive steps into canonical workflows | Modular workflow library injected selectively into context |
| **SkillRL** (2026) | https://arxiv.org/abs/2602.08234 <br> https://github.com/aiming-lab/SkillRL | Experience distillation from noise-heavy trajectories into a hierarchical `SkillBank` | Separates high-signal causal decision chains and failure recoveries from trajectory noise | Recursive co-evolution and pruning of `SkillBank` |
| **EvoSkill / EvoSkill v2** (2026) | https://arxiv.org/abs/2603.02766 <br> https://arxiv.org/abs/2610.25931 <br> https://github.com/sentient-agi/EvoSkill | Failure-driven skill synthesis and stateful evolutionary loop | Proposes targeted diffs to structured skill folders when failure analysis exposes a gap | Structured skill directories with anti-bloat validation and Pareto selection |
| **Claudeception** | https://github.com/blader/Claudeception | Continuous learning for coding agents triggered after non-obvious debugging | Quality gate skips trivial one-offs; requires reproducible root cause and verification | Compiles into Agent Skills `SKILL.md` (`name`, `description`, workflow, pitfalls) |
| **Everything Claude Code (ECC)** | https://github.com/affaan-m/everything-claude-code | `/learn` and instinct extraction from coding sessions and git/task signals | Deduplicates repeated patterns, filters tool noise, promotes high-confidence instincts | Evolves instincts into structured `SKILL.md` bundles |
| **Letta Skill Learning** | https://www.letta.com/blog/skill-learning | Separates episodic recall from procedural skills learned across sessions | Compresses multi-turn troubleshooting into concise procedural playbooks | Persistent directory-based skills loaded on demand |
| **Agent Skills Specification (AAIF)** | https://agentskills.io/ <br> https://agentskills.io/specification | Cross-host open standard (`SKILL.md` + optional `scripts/`, `references/`, `assets/`) | Progressive disclosure (`name` + `description` in frontmatter; body loaded on activation) | Portable Git-tracked `<skill-name>/SKILL.md` directories |

## Design Mapping & Decisions

1. **Hybrid Architecture (API-Key-Free Deterministic Harvester + Host-Session CoT Distillation)**:
   - Inspired by **SkillRL**, **AWM**, and **ECC**, `scripts/learn_sources.py` performs deterministic, stdlib-only multi-source harvesting, exact repository/worktree path matching (preventing prefix collisions like `repo-other` matching `repo`), bounded streaming, noise stripping, volatile-token normalization, hash deduplication, and canonical secret/path redaction (`REDACT_PATTERNS`) with zero external LLM API keys.
   - `scripts/learn.py` produces a bounded **Signal Dossier** (`spec.py learn harvest --json`). In interactive `/spec learn` sessions, the host agent performs first-principles Chain-of-Thought distillation over the dossier and writes via `spec.py learn apply --from <file>`. In headless/CLI-only runs (`spec.py learn apply` without `--from`), `learn.py` runs an offline deterministic first-principles synthesizer.

2. **Five First-Principles Dimensions (No Raw History Dumping)**:
   - Inspired by **ExpeL**, **AWM**, and **SkillRL**, every distilled skill decomposes operational experience into five non-verbatim sections instead of appending raw logs:
     1. `## Chain of Thought (Causal Reasoning)`
     2. `## Business Workflow`
     3. `## Rules & Invariants`
     4. `## Problem-Solving Playbook`
     5. `## Viable Paths & Tradeoffs`

3. **Incremental Append-Only Merge & Human Preservation**:
   - Inspired by **ExpeL** (`ADD`/`EDIT`) and **EvoSkill** (anti-bloat validation), `learn apply` preserves existing items unmodified, preserves `<!-- spec-learn:preserve:start -->...<!-- spec-learn:preserve:end -->` blocks and custom user headings byte-for-byte in their original relative positions, deduplicates by volatile-normalized stem hash, caps section growth (`MAX_ITEMS_PER_SECTION = 25`), and guarantees zero-diff idempotency on unchanged inputs.

4. **Standard `.spec/skills/<skill-name>/SKILL.md` & Git-Tracked Product Boundary**:
   - Following the **Agent Skills Specification**, skills live at `.spec/skills/<skill-name>/SKILL.md` with YAML frontmatter (`name`, `description`).
   - `.spec/skills/` is treated as a tracked product path alongside `.spec/architecture/` across `package.py::product_path`, `gate.py`, `plan.py`, `evidence.py`, `.gitignore`, and `local_evidence.py` (surviving `spec.py purge`), while remaining excluded from public open-source exports alongside `.spec/`.

5. **Single-Entry `/spec` Integration & Runtime Budgets**:
   - Exposed as `/spec learn [topic]` in `SKILL.md` (with `learn` listed in `install.sh` `RETIRED_STAGES` so stale `/spec:learn` files are swept) and `scripts/spec.py learn <harvest|apply|status|validate>` using a lazy `import learn` to preserve CLI startup latency (`python_startup_ms_median <= 150ms`).
   - `scripts/learn_sources.py` and `scripts/learn.py` are registered in `.spec/architecture/contracts.json` under `shared-support`, and the runtime LOC ceiling is updated from `6500` to `7800`.

## Consequences

- Teams gain reusable, Git-tracked business skills synthesized from real Spec runs, Git fixes, and cross-host agent sessions without external API keys or credential leaks.
- Re-running `/spec learn` evolves skills incrementally without clobbering manual edits or bloating context.
- Automated gates, boundary audits, and secret/path validation (`spec.py learn validate`) keep `.spec/skills/` safe to commit in development repositories.
