import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INTENTS = ("plan", "run", "repair", "check", "push", "doctor", "learn")


def test_installer_collapses_stage_commands_to_single_spec_entry():
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    user_match = re.search(r"^USER_STAGES=\(([^)]*)\)", text, re.MULTILINE)
    core_match = re.search(r"^CORE_STAGES=\(([^)]*)\)", text, re.MULTILINE)
    retired_match = re.search(r"^RETIRED_STAGES=\(([^)]*)\)", text, re.MULTILINE)
    assert user_match and user_match.group(1).split() == []
    assert core_match and core_match.group(1).split() == []
    assert retired_match and {*INTENTS, "autorun"} <= set(retired_match.group(1).split())

    skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "`/spec <goal>`" in skill
    for intent in INTENTS:
        assert f"`/spec {intent}" in skill
        assert f"/spec:{intent}" not in skill
    for retired in ("/spec:new", "/spec:done", "/spec:goal", "/spec:update", "/spec:organize", "/spec:status"):
        assert retired not in skill
    assert "autorun" not in skill.lower()


def test_check_stage_uses_the_ordinary_delivery_gate():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    readme_en = (ROOT / "README-en.md").read_text(encoding="utf-8")
    assert "真实操作" not in readme
    assert "UI/UX real-operation review" not in readme_en


def test_architecture_index_documents_single_entry_and_intents():
    index_path = ROOT / ".spec" / "architecture" / "module-index.md"
    if not index_path.is_file() and (ROOT / "PUBLIC_MANIFEST.json").is_file():
        pytest.skip("private development architecture index is not part of the public export")
    index = index_path.read_text(encoding="utf-8")
    assert "three-command" not in index
    assert "six-stage host surface" not in index
    assert "single `/spec` entry" in index
    for intent in INTENTS:
        assert f"/spec {intent}" in index
        assert f"/spec:{intent}" not in index


def test_readme_command_tables_match_single_entry_intents():
    for name in ("README.md", "README-en.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "`/spec <" in text, name
        for intent in (*INTENTS, "status", "purge"):
            assert f"`/spec {intent}" in text, (name, intent)
            assert f"/spec:{intent}" not in text, (name, intent)
