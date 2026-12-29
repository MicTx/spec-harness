import re
from pathlib import Path

from tests.v3_support import SLUG, cli, repo

ROOT = Path(__file__).resolve().parent.parent
KB = 1024


def test_model_entry_and_references_fit_budget():
    skill = ROOT / "SKILL.md"
    references = list((ROOT / "references").glob("*.md"))
    assert skill.stat().st_size <= 2800
    assert sum(path.stat().st_size for path in references) <= 12 * KB
    assert {path.name for path in references} == {"plan.md", "exec.md", "format.md", "philosophy.md", "git.md"}


def test_runtime_scripts_fit_budget():
    from payload_contract import SCRIPT_BLACKLIST

    paths = [path for path in (ROOT / "scripts").glob("*.py") if path.name not in SCRIPT_BLACKLIST]
    paths.extend((ROOT / "hooks").glob("*.py"))
    lines = sum(len(path.read_text(encoding="utf-8").splitlines()) for path in paths)
    assert lines <= 7800


def test_agent_instruction_links_and_execution_paths():
    skill = ROOT / "SKILL.md"
    for source in [skill, *(ROOT / "references").glob("*.md")]:
        for link in re.findall(r"\]\(([^)]+)\)", source.read_text()):
            path, _, anchor = link.partition("#")
            target = source.parent / path if path else source
            assert target.is_file(), link
            if anchor:
                headings = re.findall(r"^#+ (.+)$", target.read_text(), re.M)
                assert anchor in {title.lower().replace(" ", "-") for title in headings}, link

    entry = skill.read_text()
    execution = (ROOT / "references/exec.md").read_text()
    for section in ("quick-path", "standard-path", "delivery-recovery", "decisions", "learning"):
        assert f"references/exec.md#{section}" in entry
    for action in ("claim", "report", "verify"):
        assert f"spec.py {action}" in execution
    for field in ("parallel_wave", "--token", "--source", "previous_source", "product_tree", "reset_recommended"):
        assert field in execution


def _delegation_policy() -> str:
    execution = (ROOT / "references/exec.md").read_text(encoding="utf-8")
    standard = execution.partition("## Standard path\n")[2].partition("\n## ")[0]
    return standard.partition("### Delegation\n")[2].partition("\n### ")[0]


def test_delegation_preflight_is_required_even_without_parallel_work() -> None:
    entry = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    link = "references/exec.md#standard-path"
    bullets = re.split(r"(?m)^- ", entry.lower())
    assert any(link in item and "before every delegation" in " ".join(item.split()) for item in bullets)
    preflight = _delegation_policy().lower()
    for rule in ("resolve aliases", "total vs active moe", "quantization", "explicitly set effort"):
        assert rule in preflight
    for rule in ("identity", "mapping", "local models: highest", "do not dispatch", "no downgrade"):
        assert rule in preflight


def test_delegation_effort_floors_by_model_capability() -> None:
    policy = _delegation_policy()
    rows = re.findall(r"^\| *(Strong|Medium|Weak/unknown) *\| *([^|\n]+?) *\|([^|\n]+)\|", policy, re.M)
    assert sorted((tier, floor) for tier, floor, _ in rows) == [
        ("Medium", "high"),
        ("Strong", "medium"),
        ("Weak/unknown", "highest (at least high)"),
    ]
    guidance = {tier: text.strip() for tier, _, text in rows}
    assert "checkpoints" in guidance["Medium"]
    assert guidance["Weak/unknown"] == "Deterministic E2E only"


def test_delegation_mechanical_handoff_is_one_shot_for_any_model() -> None:
    handoff = _delegation_policy().lower().partition("e2e for all mechanical work")[2]
    for rule in ("main", "inputs", "read/write", "command", "timeout", "assertions", "evidence"):
        assert rule in handoff
    for rule in ("e2e worker", "execute once", "stop on", "no retries", "pass/no_change/blocked", "raw exit code"):
        assert rule in handoff
    assert "missing proof: blocked" in handoff
    assert "main checks actual model" in handoff and "diagnoses failures" in handoff


def test_documented_minimal_package_delivers(tmp_path):
    repo(tmp_path)
    folder = tmp_path / ".spec/specs" / SLUG
    folder.mkdir(parents=True)
    sample = (ROOT / "references/format.md").read_text()
    spec, tasks = re.findall(r"```markdown\n(.*?)```", sample, re.S)
    (folder / "spec.md").write_text(spec)
    (folder / "tasks.md").write_text(tasks)
    frozen = cli(tmp_path, "plan-go")
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    (tmp_path / "app.py").write_text("VALUE = 1\n")
    for args in (("verify", "task-value"), ("check",)):
        result = cli(tmp_path, *args)
        assert result.returncode == 0, result.stdout + result.stderr
