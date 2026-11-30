"""Pi native command surface (F4) — single `/spec` install contracts.

Pi registers ``<pi-root>/agent/prompts/spec.md`` as native ``/spec`` alongside
the ``spec`` skill copy, while installer-owned retired ``spec:<stage>.md``
templates (and legacy ``spec-autorun`` skill dirs) are swept without touching
user-authored files.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "install.sh"
EXPORTER = ROOT / "scripts" / "export_skill_package.py"

requires_bash = pytest.mark.skipif(
    subprocess.run(["bash", "--version"], capture_output=True).returncode != 0 or not Path("/bin/bash").exists(),
    reason="bash not available",
)


def parse_stage_list(name: str) -> tuple[str, ...]:
    """Read a stage list straight out of install.sh — the single source."""
    text = INSTALLER.read_text(encoding="utf-8")
    match = re.search(rf"{name}=\(([^)]*)\)", text)
    assert match, f"stage list {name} not found in install.sh"
    return tuple(match.group(1).split())


def parse_stage_descriptions() -> dict[str, str]:
    """Parse the stage_description() cases out of install.sh."""
    text = INSTALLER.read_text(encoding="utf-8")
    block = re.search(r"stage_description\(\) \{.*?\n\}", text, re.DOTALL)
    assert block, "stage_description() not found in install.sh"
    cases = re.findall(r"\n    ([a-z]+)\) printf '%s\\n' \"([^\"]+)\"", block.group(0))
    assert cases, "no stage_description cases parsed"
    return dict(cases)


def sandbox_env(home: Path, extra_env: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "BACKUP_ROOT": str(home / ".spec-skill-backups"),
    }
    for var in (
        "INSTALL_HOSTS",
        "INSTALL_PROFILE",
        "SOURCE_DIR",
        "PI_DIR",
        "PI_SKILLS_DIR",
        "PI_PROMPTS_DIR",
        "FORCE",
    ):
        env.pop(var, None)
    if extra_env:
        env.update(extra_env)
    return env


def run_installer(home: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = sandbox_env(home, {"INSTALL_HOSTS": "pi"})
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(INSTALLER)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )


def prompts_dir(home: Path) -> Path:
    return home / ".pi" / "agent" / "prompts"


def template_names(home: Path) -> list[str]:
    directory = prompts_dir(home)
    return sorted(path.name for path in directory.glob("*.md")) if directory.is_dir() else []


def template_manifest(home: Path) -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(prompts_dir(home).glob("*.md"))}


@requires_bash
@pytest.mark.parametrize("profile", ["full", "core"])
def test_profiles_write_only_base_spec_template(tmp_path, profile):
    home = tmp_path / "home"
    home.mkdir()
    result = run_installer(home, {"INSTALL_PROFILE": profile})
    assert result.returncode == 0, result.stderr

    assert parse_stage_list("USER_STAGES") == ()
    assert parse_stage_list("CORE_STAGES") == ()
    assert template_names(home) == ["spec.md"]
    assert (home / ".pi" / "agent" / "skills" / "spec" / "SKILL.md").is_file()


@requires_bash
def test_base_template_carries_marker_and_thin_forwarder_shape(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert run_installer(home, {"INSTALL_PROFILE": "full"}).returncode == 0

    marker = prompts_dir(home) / "spec.md.spec-skill-install"
    assert marker.is_file()
    marker_text = marker.read_text(encoding="utf-8")
    assert "installed_by=spec/install.sh" in marker_text
    assert "stage=base" in marker_text

    text = (prompts_dir(home) / "spec.md").read_text(encoding="utf-8")
    expected = parse_stage_descriptions()["base"]
    assert f'description: "{expected}"' in text
    assert 'argument-hint: "' in text
    assert "$@" in text
    assert "Use the installed skill `spec`" in text
    assert "references/exec.md" in text
    assert "- [" not in text
    assert "\n1. " not in text


@requires_bash
def test_reinstall_is_zero_net_change(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert run_installer(home, {"INSTALL_PROFILE": "full"}).returncode == 0
    before = template_manifest(home)

    result = run_installer(home, {"INSTALL_PROFILE": "full"})
    assert result.returncode == 0, result.stderr
    assert template_manifest(home) == before


@requires_bash
def test_retired_template_sweep_spares_user_owned_templates(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert run_installer(home, {"INSTALL_PROFILE": "full"}).returncode == 0

    # A user-authored retired-stage template (no marker) must survive.
    user_file = prompts_dir(home) / "spec:organize.md"
    user_file.write_text('---\ndescription: "mine"\n---\nmy own command\n', encoding="utf-8")
    for stage in ("status", "plan", "autorun"):
        retired = prompts_dir(home) / f"spec:{stage}.md"
        retired.write_text('---\ndescription: "retired"\n---\nold\n', encoding="utf-8")
        (retired.parent / f"spec:{stage}.md.spec-skill-install").write_text(
            "installed_by=spec/install.sh\n", encoding="utf-8"
        )

    result = run_installer(home, {"INSTALL_PROFILE": "core"})
    assert result.returncode == 0, result.stderr

    for stage in ("status", "plan", "autorun"):
        assert not (prompts_dir(home) / f"spec:{stage}.md").exists(), stage
    assert template_names(home) == ["spec.md", "spec:organize.md"]
    assert user_file.read_text(encoding="utf-8").startswith('---\ndescription: "mine"')


@requires_bash
def test_user_owned_template_refuses_without_force(tmp_path):
    home = tmp_path / "home"
    (prompts_dir(home)).mkdir(parents=True)
    victim = prompts_dir(home) / "spec.md"
    victim.write_text('---\ndescription: "user command"\n---\nkeep me\n', encoding="utf-8")

    result = run_installer(home, {"INSTALL_PROFILE": "core"})
    assert result.returncode != 0
    assert "refusing to replace user-owned target" in (result.stdout + result.stderr)
    assert victim.read_text(encoding="utf-8").startswith('---\ndescription: "user command"')
    assert not (home / ".pi" / "agent" / "skills" / "spec").exists()


@requires_bash
def test_pi_dir_relocates_skills_and_prompts(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    alt = home / "alt-pi"
    result = run_installer(home, {"INSTALL_PROFILE": "core", "PI_DIR": str(alt), "FORCE": "1"})
    assert result.returncode == 0, result.stderr
    assert sorted(path.name for path in (alt / "agent" / "prompts").glob("*.md")) == ["spec.md"]
    assert (alt / "agent" / "skills" / "spec" / "SKILL.md").is_file()
    assert not (home / ".pi").exists()


@requires_bash
def test_no_fake_alias_skills_in_pi_skills_dir(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert run_installer(home, {"INSTALL_PROFILE": "full"}).returncode == 0

    skills = home / ".pi" / "agent" / "skills"
    entries = sorted(path.name for path in skills.iterdir())
    assert entries == ["spec"], entries


@requires_bash
def test_pi_consumes_the_installed_stop_protocol(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is needed to exercise the Pi adapter without a model")
    home = tmp_path / "home with spaces"
    home.mkdir()
    installation = run_installer(home)
    assert installation.returncode == 0, installation.stdout + installation.stderr
    extension = home / ".pi/agent/extensions/spec.ts"
    dispatcher = home / ".local/share/spec-harness/spec-hook.sh"
    script = """
const extension = (await import(process.argv[1])).default;
const handlers = new Map();
let armed = true, calls = 0;
await extension({
  on(name, callback) { handlers.set(name, callback); },
  exec(exe, args) {
    if (exe !== '/bin/sh' || args[0] !== process.argv[2]) throw Error('not the installed dispatcher');
    if (args[3] === 'stop') calls++;
    return { stdout: JSON.stringify(armed ? { decision: 'block', reason: 'run spec.py check' } : {}) };
  },
});
const ctx = { cwd: '/fixture', sessionManager: { getSessionId: () => 'fixture' } };
const settle = handlers.get('agent_before_settle');
if (typeof settle !== 'function') throw Error('Pi has no native continuation handler');
const event = { entries: [], continue: false, outcome: 'completed', context: { canContinue: true } };
const next = await settle(event, ctx);
if (calls !== 1 || !next?.continue || next.entries[0].content !== 'run spec.py check') throw Error('not resumed');
if (await settle({...event, outcome: 'aborted'}, ctx)) throw Error('resumed a cancelled run');
armed = false;
if ((await settle(event, ctx))?.continue) throw Error('resumed a terminal run');
"""
    result = subprocess.run(
        [node, "--input-type=module", "-e", script, extension.as_uri(), str(dispatcher.resolve())],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@requires_bash
def test_export_tree_stays_free_of_pi_templates(tmp_path):
    output = tmp_path / "export"
    result = subprocess.run(
        [sys.executable, str(EXPORTER), "--output", str(output), "--force"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    leaked = [str(path) for path in output.rglob("*") if "spec:" in path.name or "prompts" in path.parts]
    assert leaked == []
