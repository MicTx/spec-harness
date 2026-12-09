"""CLI wiring, lazy-import, and product-path boundary tests for `spec.py learn`."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tests.v3_support import SCRIPTS, cli, git, make_package, repo


def _run_spec(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "spec.py"), "--root", str(root), *args],
        cwd=root,
        capture_output=True,
        text=True,
    )


def test_learn_help_and_lazy_import(tmp_path):
    top = _run_spec(tmp_path, "learn", "--help")
    assert top.returncode == 0, top.stderr
    for sub in ("harvest", "apply", "status", "validate"):
        assert sub in top.stdout
        sub_help = _run_spec(tmp_path, "learn", sub, "--help")
        assert sub_help.returncode == 0, sub_help.stderr

    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; sys.path.insert(0, %r); import spec; spec.parser(); "
                "assert 'learn' not in sys.modules and 'learn_sources' not in sys.modules"
            )
            % str(SCRIPTS),
        ],
        capture_output=True,
        text=True,
    )
    assert probe.returncode == 0, probe.stderr


def test_learn_harvest_apply_status_validate_end_to_end(tmp_path):
    # Works in a non-Git directory without an active .spec/specs tree.
    non_git = tmp_path / "plain"
    non_git.mkdir()
    out_file = tmp_path / "dossier.json"
    res = cli(
        non_git,
        "learn",
        "harvest",
        "--topic",
        "release",
        "--home",
        str(tmp_path / "empty-home"),
        "--no-host-sessions",
        "--max-commits",
        "10",
        "--max-sessions",
        "5",
        "--out",
        str(out_file),
    )
    assert res.returncode == 0, res.stderr
    dossier = json.loads(res.stdout)
    assert dossier["schema_version"] == 1
    assert out_file.is_file()

    # Works in a Git repo for harvest, apply --dry-run, apply, status, validate.
    work = tmp_path / "repo"
    work.mkdir()
    repo(work)
    dry = cli(work, "learn", "apply", "--skill", "demo-skill", "--no-host-sessions", "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert not (work / ".spec" / "skills" / "demo-skill").exists()

    applied = cli(
        work,
        "learn",
        "apply",
        "--skill",
        "demo-skill",
        "--home",
        str(tmp_path / "empty-home"),
        "--no-host-sessions",
    )
    assert applied.returncode == 0, applied.stderr
    skill_md = work / ".spec" / "skills" / "demo-skill" / "SKILL.md"
    assert skill_md.is_file()

    status = cli(work, "learn", "status")
    assert status.returncode == 0, status.stderr
    status_data = json.loads(status.stdout)
    assert any(item["name"] == "demo-skill" for item in status_data["skills"])

    validated = cli(work, "learn", "validate", "--skill", "demo-skill")
    assert validated.returncode == 0, validated.stderr
    val_data = json.loads(validated.stdout)
    assert val_data.get("passed", val_data.get("valid")) is True

    # Apply from explicit markdown payload with --replace-description.
    draft = tmp_path / "draft.md"
    draft.write_text(
        """---
name: demo-skill
description: >-
  Updated operational summary for demo skill.
---

# Demo Skill

## Chain of Thought (Causal Reasoning)

- **Causal**: Input change -> gate check -> clean archive.

## Business Workflow

1. **Step** — Precondition: clean tree. Action: run check. Verify: `true`.

## Rules & Invariants

- **Always verify**: Keep boundaries clean.

## Problem-Solving Playbook

- **Signature**: `dirty` | **Root Cause**: outside edit | **Probe**: `git status` | **Fix**: isolate file

## Viable Paths & Tradeoffs

- **Commit vs Merge**: Use commit for review; reversal: rebase.
""",
        encoding="utf-8",
    )
    replaced = cli(work, "learn", "apply", "--skill", "demo-skill", "--from", str(draft), "--replace-description")
    assert replaced.returncode == 0, replaced.stderr
    assert "Updated operational summary for demo skill." in skill_md.read_text(encoding="utf-8")


def test_skills_directory_is_product_path_across_gate_plan_and_evidence(tmp_path):
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    import gate
    import package

    assert package.product_path(b".spec/skills/foo/SKILL.md") is True
    assert package.product_path(b".spec/architecture/contracts.json") is True
    assert package.product_path(b".spec/specs/a/spec.md") is False
    assert gate._outside([".spec/skills/foo/SKILL.md", ".spec/specs/a/spec.md"], ("app.py",)) == [
        ".spec/skills/foo/SKILL.md"
    ]

    repo(tmp_path)
    pkg = make_package(tmp_path)
    skill = tmp_path / ".spec" / "skills" / "shared" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("preexisting\n", encoding="utf-8")

    # plan-go records pre-existing .spec/skills/ dirt in baseline["dirty"].
    assert cli(tmp_path, "plan-go").returncode == 0
    baseline = package.package_baseline(pkg)
    assert ".spec/skills/shared/SKILL.md" in baseline["dirty"]

    # Adding another untracked .spec/skills/ file outside task boundary triggers boundary-residual warning.
    extra = tmp_path / ".spec" / "skills" / "other" / "SKILL.md"
    extra.parent.mkdir(parents=True)
    extra.write_text("extra\n", encoding="utf-8")
    check = json.loads(cli(tmp_path, "check", "--check-only").stdout)
    assert any(
        f["code"] == "boundary-residual" and f["subject"] == ".spec/skills/other/SKILL.md" for f in check["findings"]
    )

    # verify --from detects uncommitted changes in .spec/skills/ when inside task boundary.
    r2 = tmp_path / "r2"
    r2.mkdir()
    repo(r2)
    s2 = r2 / ".spec" / "skills" / "demo" / "SKILL.md"
    s2.parent.mkdir(parents=True)
    s2.write_text("v0\n", encoding="utf-8")
    git(r2, "add", ".spec/skills/demo/SKILL.md")
    git(r2, "commit", "-qm", "track skill")
    p2 = make_package(r2)
    (p2 / "spec.md").write_text(
        (p2 / "spec.md").read_text(encoding="utf-8").replace("in: app.py", "in: .spec/skills/demo/SKILL.md"),
        encoding="utf-8",
    )
    (p2 / "tasks.md").write_text(
        "- [ ] Update skill\n"
        "  - id: task-value\n"
        "  - boundary: .spec/skills/demo/SKILL.md\n"
        "  - verify: `test -f app.py`\n",
        encoding="utf-8",
    )
    assert cli(r2, "plan-go").returncode == 0
    s2.write_text("dirty\n", encoding="utf-8")
    res = cli(r2, "verify", "task-value", "--from", "HEAD")
    assert res.returncode == 1
    assert ".spec/skills/demo/SKILL.md" in res.stderr
