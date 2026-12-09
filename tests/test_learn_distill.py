"""Tests for first-principles distillation and incremental `.spec/skills` engine (`scripts/learn.py`)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import learn  # noqa: E402


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def _init_repo(root: Path) -> None:
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Tester")
    (root / "app.py").write_text("print('ok')\n", encoding="utf-8")
    _git(root, "add", "app.py")
    _git(root, "commit", "-qm", "init app")


def _seed_spec_and_sessions(root: Path, home: Path) -> tuple[str, str]:
    fake_tok = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    fake_user_path = "/" + "Users" + "/" + "alice" + "/work/secret.txt"
    pkg = root / ".spec" / "specs" / "gate-hardening"
    pkg.mkdir(parents=True)
    (pkg / "spec.md").write_text(
        "# Gate Hardening\n\n"
        "## Goal\n- goal: Harden gate verification\n- done means: clean archive\n\n"
        "## Scope\n- in: app.py\n\n"
        "## Assumptions\n- A1: Gate checks fail closed because unverified edits break invariants -> preserve tree\n\n"
        "## Forks\n- F1: Use strict commit vs fast merge; pick: commit; reversal: rebase\n\n"
        "## Criteria\n- C1: Always validate boundaries before done (task=T1)\n",
        encoding="utf-8",
    )
    (pkg / "tasks.md").write_text(
        "- [ ] Run verification suite\n"
        "  - id: T1\n"
        "  - boundary: app.py\n"
        "  - depends-on: T0\n"
        "  - verify: `python3 -m pytest -q`\n",
        encoding="utf-8",
    )
    (pkg / "runs.jsonl").write_text(
        json.dumps({"kind": "run", "task": "T1", "exit": 1, "cmd": "pytest -q", "sig": "dirty-tree"}) + "\n",
        encoding="utf-8",
    )
    (root / ".spec" / "lessons.md").write_text(
        "- L1 | when: dirty boundary | do: isolate unrelated edits before verify\n", encoding="utf-8"
    )
    sdir = home / "custom-sessions"
    sdir.mkdir(parents=True)
    tok_kv = "tok" + "en=" + fake_tok
    lines = [
        f"Always isolate boundary edits; {tok_kv} path={fake_user_path} because leaks break release" for _ in range(30)
    ]
    (sdir / "notes.md").write_text("\n".join(f"- {ln}" for ln in lines) + "\n", encoding="utf-8")
    return fake_tok, fake_user_path


def test_build_dossier_and_synthesize_all_five_dimensions_with_redaction(tmp_path):
    work, home = tmp_path / "repo", tmp_path / "home"
    work.mkdir()
    _init_repo(work)
    fake_tok, fake_user_path = _seed_spec_and_sessions(work, home)

    dossier = learn.build_dossier(
        work,
        topic="gate",
        home=home,
        session_dirs=[home / "custom-sessions"],
        include_host_sessions=False,
    )
    assert dossier["schema_version"] == 1
    assert dossier["clusters"]
    assert dossier["agent_brief"]

    dumped = json.dumps(dossier)
    assert fake_tok not in dumped
    assert fake_user_path not in dumped

    distilled = learn.synthesize_skill(dossier, skill_name="gate-workflow")
    for dim in ("cot_chains", "workflows", "rules", "troubleshooting", "tradeoffs"):
        items = distilled[dim]
        assert isinstance(items, list) and len(items) >= 1
        assert len(items) <= learn.MAX_ITEMS_PER_SECTION
        for row in items:
            for val in row.values():
                if isinstance(val, str):
                    assert len(val) <= 280

    # Minimal grounded synthesis still populates all 5 dimensions when sources are absent.
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    empty_dossier = learn.build_dossier(empty_dir, home=home, include_host_sessions=False)
    fallback = learn.synthesize_skill(empty_dossier)
    for dim in ("cot_chains", "workflows", "rules", "troubleshooting", "tradeoffs"):
        assert len(fallback[dim]) == 1


def test_anti_bloat_dedup_and_section_cap(tmp_path):
    work = tmp_path / "repo"
    work.mkdir()
    _init_repo(work)
    sdir = tmp_path / "sessions"
    sdir.mkdir()
    # 40 repetitive lines differing only in timestamps, SHAs, and numbers must collapse.
    rep = [
        f"- 2026-12-09T01:02:{i:02d}Z commit a1b2c3d{i:x} failure #{i} because stale cache breaks invariant"
        for i in range(40)
    ]
    (sdir / "log.md").write_text("\n".join(rep) + "\n", encoding="utf-8")

    dossier = learn.build_dossier(work, home=tmp_path / "h", session_dirs=[sdir], include_host_sessions=False)
    for c in dossier["clusters"]:
        assert len(c["cot_chains"]) <= 12
        assert len(c["troubleshooting"]) <= 12

    # Cap at MAX_ITEMS_PER_SECTION = 25 during merge.
    many_rules = [{"directive": f"Rule {i}", "rationale": f"Enforce distinct invariant alpha-{i}"} for i in range(35)]
    dist = {
        "description": "Capped skill.",
        "cot_chains": [{"cause": "A", "mechanism": "B", "invariant": "C"}],
        "workflows": [{"step": "Run check", "precondition": "clean", "verification": "pytest"}],
        "rules": many_rules,
        "troubleshooting": [{"signature": "err", "root_cause": "cause", "probe": "ls", "fix": "fix"}],
        "tradeoffs": [{"option": "X vs Y", "when": "now", "pros_cons": "safe", "reversal": "revert"}],
    }
    md = learn.merge_skill_markdown(None, "cap-skill", dist)
    rule_lines = [ln for ln in md.splitlines() if ln.startswith("- **Rule ")]
    assert len(rule_lines) == learn.MAX_ITEMS_PER_SECTION


def test_incremental_merge_preserves_blocks_custom_sections_numbering_and_idempotency():
    initial_dist = {
        "description": "Initial summary.",
        "cot_chains": [{"cause": "Input edit", "mechanism": "Triggers gate", "invariant": "Clean tree"}],
        "workflows": [
            {"step": "Plan work", "precondition": "clean", "verification": "spec plan-lint"},
            {"step": "Verify work", "precondition": "frozen", "verification": "spec verify"},
        ],
        "rules": [{"directive": "Always verify", "rationale": "Run tests before done", "evidence": ["spec:a"]}],
        "troubleshooting": [{"signature": "dirty", "root_cause": "leak", "probe": "git status", "fix": "clean"}],
        "tradeoffs": [{"option": "Commit vs Merge", "when": "review", "pros_cons": "safe", "reversal": "rebase"}],
    }
    created = learn.merge_skill_markdown(None, "demo-skill", initial_dist)
    assert created.startswith("---\nname: demo-skill\n")
    assert learn.PRESERVE_START in created and learn.PRESERVE_END in created

    # Inject custom frontmatter, top-level preserve, inline preserve inside Rules, and custom ## section.
    custom = created.replace(
        "---\n\n#",
        "owner: core-team\n---\n\n#",
        1,
    ).replace(
        "## Rules & Invariants\n\n- **Always verify**: Run tests before done *(evidence: spec:a)*\n",
        "## Rules & Invariants\n\n"
        "- **Always verify**: Run tests before done *(evidence: spec:a)*\n\n"
        "<!-- spec-learn:preserve:start -->\nInline user rule note!\n<!-- spec-learn:preserve:end -->\n\n"
        "## Custom Team Notes\n\nDo not reorder or mutate this section.\n",
        1,
    )

    update_dist = {
        "description": "Replacement description that should be ignored by default.",
        "cot_chains": [{"cause": "Input edit", "mechanism": "Triggers gate", "invariant": "Clean tree"}],
        "workflows": [
            {"step": "Plan work", "precondition": "clean", "verification": "spec plan-lint"},
            {"step": "Deliver change", "precondition": "green gate", "verification": "spec done"},
        ],
        "rules": [
            # Volatile-identical stem (different bold prefix + evidence tag) must NOT duplicate.
            {"directive": "Rule duplicate", "rationale": "Run tests before done", "evidence": ["git:deadbeef"]},
            {"directive": "Never push secrets", "rationale": "Scan public exports before push"},
        ],
        "troubleshooting": [{"signature": "dirty", "root_cause": "leak", "probe": "git status", "fix": "clean"}],
        "tradeoffs": [{"option": "Commit vs Merge", "when": "review", "pros_cons": "safe", "reversal": "rebase"}],
    }

    merged = learn.merge_skill_markdown(custom, "demo-skill", update_dist)
    assert "owner: core-team" in merged
    assert "Initial summary." in merged
    assert "Replacement description" not in merged
    assert "<!-- spec-learn:preserve:start -->\nInline user rule note!\n<!-- spec-learn:preserve:end -->" in merged
    assert "## Custom Team Notes\n\nDo not reorder or mutate this section." in merged
    # Relative ordering preserved: Rules -> inline preserve -> Custom Team Notes -> Problem-Solving Playbook.
    assert (
        merged.index("## Rules & Invariants")
        < merged.index("Inline user rule note!")
        < merged.index("## Custom Team Notes")
        < merged.index("## Problem-Solving Playbook")
    )
    # Workflow numbering continues from N + 1 (3.) and duplicate rules were skipped.
    assert "3. **Deliver change**" in merged
    assert merged.count("Run tests before done") == 1
    assert "Never push secrets" in merged

    # Idempotency invariant: second run produces zero byte diff.
    second = learn.merge_skill_markdown(merged, "demo-skill", update_dist)
    assert second == merged

    # replace_description=True updates description while preserving custom keys.
    replaced = learn.merge_skill_markdown(merged, "demo-skill", update_dist, replace_description=True)
    assert "Replacement description that should be ignored by default." in replaced
    assert "owner: core-team" in replaced


def test_parse_from_payload_fail_closed_and_symlink_guards(tmp_path, monkeypatch):
    work = tmp_path / "repo"
    work.mkdir()
    _init_repo(work)

    bad_json = json.dumps({"name": "demo", "cot_chains": ["x"]})  # missing 4 dimensions
    with pytest.raises(ValueError, match="missing non-empty"):
        learn.parse_skill_payload(bad_json, is_json=True)

    bad_md = "---\nname: Invalid_Name\ndescription: ok\n---\n## Chain of Thought\n- a\n"
    with pytest.raises(ValueError, match="name|section|frontmatter"):
        learn.parse_skill_payload(bad_md)

    # Synthetic secret in --from is redacted; unresolved leak fails closed.
    synth_key = "sk-" + "proj-" + "x" * 24
    good_json = json.dumps(
        {
            "name": "safe-skill",
            "description": "Valid skill.",
            "cot_chains": [f"Avoid leaking {synth_key} -> redact"],
            "workflows": ["Run check"],
            "rules": ["Never commit keys"],
            "troubleshooting": ["Signature: leak | Root Cause: key | Probe: scan | Fix: rotate"],
            "tradeoffs": ["Redact vs Fail: fail closed"],
        }
    )
    parsed = learn.parse_skill_payload(good_json, is_json=True)
    assert synth_key not in json.dumps(parsed)

    with monkeypatch.context() as mp:
        mp.setattr(learn.learn_sources, "redact_text", lambda s, **_: s)
        with pytest.raises(ValueError, match="unresolved secret/PII"):
            learn.parse_skill_payload(good_json, is_json=True)

    # Symlink rejection for --from and target .spec, .spec/skills, <name>, and SKILL.md paths.
    real_from = tmp_path / "real.json"
    real_from.write_text(good_json, encoding="utf-8")
    link_from = tmp_path / "link.json"
    link_from.symlink_to(real_from)
    with pytest.raises(ValueError, match="symlink"):
        learn.apply_skill(work, skill_name="safe-skill", from_path=link_from)

    outside = tmp_path / "outside"
    outside.mkdir()
    (work / ".spec").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        learn.apply_skill(work, skill_name="safe-skill", from_path=real_from)
    (work / ".spec").unlink()
    (work / ".spec").mkdir()
    (work / ".spec" / "skills").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        learn.apply_skill(work, skill_name="safe-skill", from_path=real_from)
    (work / ".spec" / "skills").unlink()
    (work / ".spec" / "skills").mkdir()
    (work / ".spec" / "skills" / "safe-skill").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        learn.apply_skill(work, skill_name="safe-skill", from_path=real_from)
    (work / ".spec" / "skills" / "safe-skill").unlink()
    (work / ".spec" / "skills" / "safe-skill").mkdir()
    (work / ".spec" / "skills" / "safe-skill" / "SKILL.md").symlink_to(real_from)
    with pytest.raises(ValueError, match="symlink"):
        learn.apply_skill(work, skill_name="safe-skill", from_path=real_from)


def test_validate_non_git_and_git_ignore_and_cli_namespace(tmp_path):
    # Non-Git directory: validate skips git check-ignore cleanly with warning.
    plain = tmp_path / "plain"
    plain.mkdir()
    res = learn.apply_skill(plain, skill_name="local-skill", include_host_sessions=False)
    assert res["status"] == "created"
    val_plain = learn.validate_skills(plain, skill_name="local-skill")
    assert val_plain["passed"] is True
    assert any("skipped git check-ignore" in w for w in val_plain["warnings"])

    # Git checkout: gitignore rejection + clean pass + status + run_cli.
    git_dir = tmp_path / "gitrepo"
    git_dir.mkdir()
    _init_repo(git_dir)
    out_dossier = tmp_path / "dossier.json"
    cli_harvest = learn.run_cli(
        argparse.Namespace(
            learn_action="harvest",
            root=str(git_dir),
            topic="",
            skill="git-skill",
            home=str(tmp_path / "empty-home"),
            session_dir=[],
            no_host_sessions=True,
            max_commits=20,
            max_sessions=5,
            out=str(out_dossier),
        )
    )
    assert cli_harvest["schema_version"] == 1
    assert out_dossier.is_file()

    applied = learn.run_cli(
        argparse.Namespace(
            learn_action="apply",
            root=str(git_dir),
            topic="",
            skill="git-skill",
            home=str(tmp_path / "empty-home"),
            session_dir=[],
            no_host_sessions=True,
            max_commits=20,
            max_sessions=5,
            from_source=None,
            dry_run=False,
            replace_description=False,
        )
    )
    assert applied["status"] == "created"
    assert learn.list_skills(git_dir)["count"] == 1
    assert learn.validate_skills(git_dir, skill_name="git-skill")["passed"] is True

    # Ignoring .spec/skills in .gitignore fails validation.
    (git_dir / ".gitignore").write_text(".spec/skills/\n", encoding="utf-8")
    bad_val = learn.validate_skills(git_dir, skill_name="git-skill")
    assert bad_val["passed"] is False
    assert any("ignored by git" in e for e in bad_val["errors"])


def test_nested_preserve_blocks_keep_inner_headings_and_bullets_untouched() -> None:
    outer_top = (
        "<!-- spec-learn:preserve:start -->\n"
        "Outer top note\n"
        "<!-- spec-learn:preserve:start -->\n"
        "Inner top note\n"
        "<!-- spec-learn:preserve:end -->\n"
        "## Rules & Invariants\n"
        "- **Frozen**: Do not mutate inside outer preserve\n"
        "<!-- spec-learn:preserve:end -->"
    )
    inline_nested = (
        "<!-- spec-learn:preserve:start -->\n"
        "Inline outer\n"
        "<!-- spec-learn:preserve:start -->\n"
        "Inline inner\n"
        "<!-- spec-learn:preserve:end -->\n"
        "- Still inside outer inline preserve!\n"
        "<!-- spec-learn:preserve:end -->"
    )
    existing = (
        "---\n"
        "name: nested-skill\n"
        "description: >-\n"
        "  Nested preserve test.\n"
        "---\n\n"
        "# Nested Skill\n\n"
        f"{outer_top}\n\n"
        "## Chain of Thought (Causal Reasoning)\n\n"
        "- **Seed**: A -> B -> C\n\n"
        f"{inline_nested}\n\n"
        "## Business Workflow\n\n"
        "1. **Step 1** — Precondition: clean. Action: check. Verify: `true`.\n\n"
        "## Rules & Invariants\n\n"
        "- **R1**: Keep clean\n\n"
        "## Problem-Solving Playbook\n\n"
        "- **Signature**: `s` | **Root Cause**: c | **Probe**: `p` | **Fix**: f\n\n"
        "## Viable Paths & Tradeoffs\n\n"
        "- **O1**: When w; trade-off: tc; reversal: r.\n"
    )
    update_dist = {
        "description": "Ignored.",
        "cot_chains": [{"cause": "NewCause", "mechanism": "NewMech", "invariant": "NewInv"}],
        "workflows": [{"step": "Step 2", "precondition": "clean", "verification": "true"}],
        "rules": [{"directive": "R2", "rationale": "New rule outside preserve"}],
        "troubleshooting": [{"signature": "s", "root_cause": "c", "probe": "p", "fix": "f"}],
        "tradeoffs": [{"option": "O1", "when": "w", "pros_cons": "tc", "reversal": "r"}],
    }

    merged = learn.merge_skill_markdown(existing, "nested-skill", update_dist)
    assert outer_top in merged
    assert inline_nested in merged
    assert merged.index("NewCause") < merged.index("Inline outer")
    assert merged.index("New rule outside preserve") > merged.index(outer_top)
