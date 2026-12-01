import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "hooks"
sys.path.insert(0, str(HOOKS))

import install_hooks  # noqa: E402
from adapters import (  # noqa: E402
    HOSTS,
    capabilities,
    format_hook_command,
    hook_command,
    render_config,
    stable_launcher_path,
)
from install_hooks import install_session_hooks, uninstall_session_hooks  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
from doctor import main as doctor_main  # noqa: E402


def _command(host, home, event):
    return format_hook_command(host, event, stable_launcher_path(home))


def test_every_installer_host_is_in_adapter_matrix():
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    expected = (
        "claude claude-desktop agents codex devin cursor gemini".split()
        + "grok opencode openclaw hermes pi zcode dsh".split()
    )
    hosts = {host for host in expected if re.search(rf"\b{re.escape(host)}\b", text)}
    assert hosts == set(expected)
    assert hosts == set(HOSTS)


def test_twelve_hosts_have_hooks_and_desktop_does_not():
    enabled = [host for host in HOSTS if capabilities(host)]
    assert len(enabled) == 12
    assert capabilities("claude-desktop") == ()


def test_doctor_defaults_exclude_desktop_without_hook_support(tmp_path, capsys):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", str(tmp_path))
        assert doctor_main(["--root", str(tmp_path), "--host", "claude-desktop"]) == 1
        assert json.loads(capsys.readouterr().out)["hosts"][0]["host"] == "claude-desktop"
        assert doctor_main(["--root", str(tmp_path)]) == 1
        assert all(item["host"] != "claude-desktop" for item in json.loads(capsys.readouterr().out)["hosts"])


def test_claude_config_uses_protocol_shape_and_bash_matcher(tmp_path):
    rendered = render_config("claude", tmp_path / "spec_hook.py")
    pre = rendered["hooks"]["PreToolUse"][0]
    assert pre["matcher"] == "Bash"
    assert pre["hooks"][0]["type"] == "command"
    assert "--host claude pre_tool" in pre["hooks"][0]["command"]


def test_config_install_is_idempotent_and_preserves_custom_hooks(tmp_path):
    target = tmp_path / ".claude" / "settings.json"
    target.parent.mkdir()
    target.write_text(
        json.dumps({"hooks": {"Stop": [{"matcher": "*", "hooks": [{"type": "command", "command": "custom"}]}]}}),
        encoding="utf-8",
    )
    first = install_session_hooks("claude", home=tmp_path)
    before = target.read_text(encoding="utf-8")
    second = install_session_hooks("claude", home=tmp_path)
    assert first == second
    assert "custom" in before
    assert before == target.read_text(encoding="utf-8")


def test_upgrade_removes_only_owned_retired_events(tmp_path):
    target = tmp_path / ".claude" / "settings.json"
    target.parent.mkdir()
    legacy = "python3 /old/spec/hooks/spec_hook.py --host claude post_edit"
    foreign = "echo project-hook"
    hooks = {"PostToolUse": [{"hooks": [{"command": legacy}, {"command": foreign}]}]}
    target.write_text(json.dumps({"hooks": hooks, "x-spec-owned": {"commands": [legacy]}}), encoding="utf-8")
    install_session_hooks("claude", home=tmp_path)
    data = json.loads(target.read_text())
    assert data["hooks"]["PostToolUse"] == [{"hooks": [{"command": foreign}]}]
    assert legacy not in target.read_text()
    assert set(data["hooks"]) == {"PostToolUse", "SessionStart", "UserPromptSubmit", "PreToolUse", "Stop"}


def test_fresh_config_install_records_ownership_and_stays_idempotent(tmp_path):
    target = install_session_hooks("claude", home=tmp_path)
    first = target.read_text(encoding="utf-8")
    first_settings = json.loads(first)
    assert first_settings["x-spec-owned"]["commands"] == [
        _command("claude", tmp_path, event) for event in capabilities("claude")
    ]
    assert all(len(entries) == 1 for entries in first_settings["hooks"].values())

    install_session_hooks("claude", home=tmp_path)
    second_settings = json.loads(target.read_text(encoding="utf-8"))
    assert second_settings == first_settings
    assert target.read_text(encoding="utf-8") == first


def test_codex_fresh_install_keeps_schema_clean_and_uses_sidecar(tmp_path):
    """Codex rejects unknown top-level keys in hooks.json, so a fresh install
    must keep the config free of the ownership key and record it in a sidecar,
    while staying idempotent."""
    target = install_session_hooks("codex", home=tmp_path)
    config = json.loads(target.read_text(encoding="utf-8"))
    assert list(config) == ["hooks"]
    sidecar = target.with_name("hooks.json.spec-owned.json")
    record = json.loads(sidecar.read_text(encoding="utf-8"))
    assert record["x-spec-owned"]["commands"] == [_command("codex", tmp_path, event) for event in capabilities("codex")]

    install_session_hooks("codex", home=tmp_path)
    assert json.loads(target.read_text(encoding="utf-8")) == config
    assert json.loads(sidecar.read_text(encoding="utf-8")) == record


def test_codex_upgrade_migrates_inline_ownership_to_sidecar(tmp_path):
    """An existing install whose ownership was recorded inline (the pre-fix
    layout that Codex rejects) migrates to the sidecar on upgrade without
    duplicating hook entries and without leaving the inline key behind."""
    target = tmp_path / ".codex" / "hooks.json"
    target.parent.mkdir()
    legacy_command = "python3 /old/spec/hooks/spec_hook.py --host codex stop"
    target.write_text(
        json.dumps(
            {
                "hooks": {"Stop": [{"matcher": "*", "hooks": [{"type": "command", "command": legacy_command}]}]},
                "x-spec-owned": {"commands": [legacy_command]},
            }
        ),
        encoding="utf-8",
    )
    install_session_hooks("codex", home=tmp_path)
    config = json.loads(target.read_text(encoding="utf-8"))
    assert "x-spec-owned" not in config
    assert legacy_command not in target.read_text(encoding="utf-8")
    stop_commands = [entry["command"] for group in config["hooks"]["Stop"] for entry in group["hooks"]]
    assert stop_commands == [_command("codex", tmp_path, "stop")]
    sidecar = json.loads(target.with_name("hooks.json.spec-owned.json").read_text(encoding="utf-8"))
    assert legacy_command not in sidecar["x-spec-owned"]["commands"]


def test_config_install_migrates_legacy_ownership_without_external_hook_event_keys(tmp_path, monkeypatch):
    target = tmp_path / ".claude" / "settings.json"
    target.parent.mkdir()
    legacy = "python3 /tmp/spec_hook.py --host claude stop"
    target.write_text(
        json.dumps(
            {
                "hooks": {"Stop": [{"matcher": "*", "hooks": [{"type": "command", "command": legacy}]}]},
                "x-spec-owned": {"PreToolUse": "old", "Stop": legacy},
            }
        ),
        encoding="utf-8",
    )
    installed_root = tmp_path / "installed" / "spec"
    monkeypatch.setattr(install_hooks, "HOOKS", installed_root / "hooks")

    install_session_hooks("claude", home=tmp_path, installed_root=installed_root)
    settings = json.loads(target.read_text(encoding="utf-8"))
    assert legacy not in target.read_text(encoding="utf-8")
    assert "PreToolUse" not in settings["x-spec-owned"]
    assert all("PreToolUse" not in key for key in settings if key != "hooks")
    assert settings["x-spec-owned"] == {
        "commands": [_command("claude", tmp_path, event) for event in capabilities("claude")]
    }
    runtime_env = (tmp_path / ".local" / "share" / "spec-harness" / "hook-runtime.env").read_text(encoding="utf-8")
    assert f"SPEC_RUNTIME_ROOT={installed_root.resolve()}" in runtime_env


def test_same_second_installs_preserve_distinct_backups(tmp_path, monkeypatch):
    target = tmp_path / ".claude" / "settings.json"
    target.parent.mkdir()
    first_content = json.dumps({"hooks": {"Stop": [{"matcher": "*", "hooks": [{"command": "first"}]}]}})
    second_content = json.dumps({"hooks": {"Stop": [{"matcher": "*", "hooks": [{"command": "second"}]}]}})
    target.write_text(first_content, encoding="utf-8")
    fixed_now = datetime.now(timezone.utc).replace(microsecond=0)

    class FixedDatetime:
        @staticmethod
        def now(_timezone):
            return fixed_now

    monkeypatch.setattr(install_hooks, "datetime", FixedDatetime)
    install_session_hooks("claude", home=tmp_path)
    target.write_text(second_content, encoding="utf-8")
    install_session_hooks("claude", home=tmp_path)

    backups = sorted(target.parent.glob(target.name + ".spec-backup-*"))
    assert len(backups) == 2
    assert {backup.read_text(encoding="utf-8") for backup in backups} == {first_content, second_content}


def test_shim_install_copies_dispatcher_and_rejects_foreign_file(tmp_path):
    install_session_hooks("opencode", home=tmp_path)
    target = tmp_path / ".config" / "opencode" / "plugins" / "spec.ts"
    assert "spec-harness" in target.read_text(encoding="utf-8")
    assert str(hook_command(stable_launcher_path(tmp_path))[1]) in target.read_text()
    target.write_text("// custom\n", encoding="utf-8")
    with pytest.raises(ValueError, match="non-Spec shim"):
        install_session_hooks("opencode", home=tmp_path)


def test_reinstall_cleans_orphaned_spec_hooks_without_ownership_and_keeps_foreign(tmp_path):
    target = tmp_path / ".codex" / "hooks.json"
    target.parent.mkdir()
    orphan = "sh /dead/path/spec/hooks/spec-hook.sh --host codex start"
    foreign = "echo keep-me"
    target.write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {"matcher": "*", "hooks": [{"type": "command", "command": orphan}]},
                        {"matcher": "*", "hooks": [{"type": "command", "command": foreign}]},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    install_session_hooks("codex", home=tmp_path)
    data = json.loads(target.read_text(encoding="utf-8"))
    start_cmds = [item["command"] for group in data["hooks"]["SessionStart"] for item in group["hooks"]]
    assert orphan not in start_cmds
    assert foreign in start_cmds
    assert _command("codex", tmp_path, "start") in start_cmds


def test_uninstall_removes_spec_hooks_sidecar_and_shims_while_preserving_foreign(tmp_path):
    codex_cfg = tmp_path / ".codex" / "hooks.json"
    codex_cfg.parent.mkdir()
    codex_cfg.write_text(
        json.dumps({"hooks": {"Stop": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo keep"}]}]}}),
        encoding="utf-8",
    )
    install_session_hooks("codex", home=tmp_path)
    sidecar = codex_cfg.with_name("hooks.json.spec-owned.json")
    assert sidecar.is_file()

    assert uninstall_session_hooks("codex", home=tmp_path) == codex_cfg
    assert not sidecar.exists()
    remaining = json.loads(codex_cfg.read_text(encoding="utf-8"))
    assert remaining == {"hooks": {"Stop": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo keep"}]}]}}

    shim = install_session_hooks("hermes", home=tmp_path)
    assert shim and shim.is_file()
    assert uninstall_session_hooks("hermes", home=tmp_path) == shim
    assert not shim.exists()

    shim.write_text("# user plugin\n", encoding="utf-8")
    with pytest.raises(ValueError, match="non-Spec shim"):
        uninstall_session_hooks("hermes", home=tmp_path)


def test_guarded_hook_command_exits_zero_even_if_stable_launcher_deleted(tmp_path):
    import subprocess

    target = install_session_hooks("codex", home=tmp_path)
    data = json.loads(target.read_text(encoding="utf-8"))
    cmd = data["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    stable_launcher_path(tmp_path).unlink()
    proc = subprocess.run(cmd, shell=True, executable="/bin/sh", input='{"cwd":"/"}\n', capture_output=True, text=True)
    assert proc.returncode == 0
    assert proc.stdout == ""
    assert proc.stderr == ""


def test_hermes_shim_returns_empty_dict_when_launcher_missing(tmp_path):
    import importlib.util

    shim = install_session_hooks("hermes", home=tmp_path)
    assert shim is not None
    stable_launcher_path(tmp_path).unlink()
    spec = importlib.util.spec_from_file_location("hermes_shim_test", shim)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.pre_llm_call({"cwd": str(tmp_path)}) == {}
    assert module.pre_tool_call({"cwd": str(tmp_path), "command": "ls"}) == {}


def test_explicit_home_ignores_ambient_xdg_config_home(tmp_path, monkeypatch):
    runner_xdg = tmp_path / "runner-xdg"
    runner_xdg.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(runner_xdg))
    isolated_home = tmp_path / "isolated-home"
    isolated_home.mkdir()
    shim = install_session_hooks("opencode", home=isolated_home)
    assert shim == isolated_home / ".config" / "opencode" / "plugins" / "spec.ts"
    assert shim.is_file()
    assert not (runner_xdg / "opencode").exists()
