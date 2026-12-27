import re
from pathlib import Path

import package

ROOT = Path(__file__).resolve().parent.parent


def test_planning_contract_names_plan_and_update_modes():
    skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "user commands" not in skill.lower() or "`/spec`" in skill
    assert "`/spec:new`" not in skill and "`/spec:update`" not in skill
    assert "`/spec` routes an unbound goal to `plan`" in skill
    assert "bound package to `update`" in skill

    plan = (ROOT / "references/plan.md").read_text(encoding="utf-8")
    assert "## Plan vs Update" in plan
    assert "reason backward from failure" in plan
    assert "never reopen planning" in plan
    assert "product files stay untouched" in plan

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    readme_en = (ROOT / "README-en.md").read_text(encoding="utf-8")
    assert "`plan` 规划流" in readme and "`update` 规划流" in readme
    assert "`plan` planning flow" in readme_en and "`update`" in readme_en


def test_skill_distinguishes_proposals_from_requirements_through_recovery():
    entry = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    planning = (ROOT / "references/plan.md").read_text(encoding="utf-8")
    execution = (ROOT / "references/exec.md").read_text(encoding="utf-8")
    assert "suggestions as hypotheses" in entry and "required methods" in entry
    assert "primary sources" in planning and "private data local" in planning
    assert "plan.md#outcome" in execution and "`done_means`" in execution and "`constraints`" in execution


def test_tutorial_separates_the_suggestion_from_the_outcome_and_constraints():
    tutorial = (ROOT / "docs/tutorial.md").read_text(encoding="utf-8")
    example = re.search(r"```markdown\n(## Goal\n.*?)```", tutorial, re.S)
    assert example
    spec = example[1]
    fields = package.goal_fields(spec)
    assert set(fields) == {"goal", "done means", "constraints"} and all(fields.values())
    assert "禁用按钮" in spec and "禁用按钮" not in "".join(fields.values())
    assert "重试" in fields["done means"] and "API" in fields["constraints"]
    assert [row[2] for row in package.criteria(spec)] == ["task-export", "task-export"]
