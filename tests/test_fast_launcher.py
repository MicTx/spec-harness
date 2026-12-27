"""Prove which payloads start Python, as well as the resulting host decision."""

import json
import os
import shlex
import statistics
import subprocess
import sys
import time
from pathlib import Path

from tests.v3_support import cli, repo, started_package

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks" / "spec_hook.py"
LAUNCHER = ROOT / "hooks" / "spec-hook.sh"


def _invoke(program, cwd, payload, event="pre_tool", env=None):
    return subprocess.run(
        [*program, "--host", "claude", event],
        input=payload,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )


def _watch_python(tmp_path):
    marker = tmp_path / "python-ran"
    python = tmp_path / "python3"
    python.write_text(f'#!/bin/sh\n: > "$SPEC_TEST_MARKER"\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o755)
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"], SPEC_TEST_MARKER=str(marker))
    return marker, env


def test_active_plain_tools_do_not_start_python(tmp_path):
    project = tmp_path / "git-project 中文"
    project.mkdir()
    repo(project)
    started_package(project)
    marker, env = _watch_python(tmp_path)
    for event in (
        {"tool_input": {"command": "ls"}},
        {"toolInput": {"command": "python3 -m pytest -q tests/"}},
        {"command": "rg -n TODO src", "metadata": {"branch": "git-work"}},
        {"command": "/bin/cat README.md"},
        {"tool_name": "Read", "tool_input": {"file_path": "scripts/gitx.py"}},
    ):
        payload = json.dumps({"cwd": str(project), **event}, ensure_ascii=False)
        result = _invoke(["sh", str(LAUNCHER)], tmp_path, payload, env=env)
        assert result.returncode == 0 and not result.stdout and not result.stderr
        assert not marker.exists(), event

    # The same bytes on other events still reach the dispatcher, even with a forged event name.
    payload = json.dumps({"cwd": str(project), "hook_event_name": "PreToolUse", "command": "ls"}, ensure_ascii=False)
    for event in ("start", "prompt", "stop"):
        marker.unlink(missing_ok=True)
        assert _invoke(["sh", str(LAUNCHER)], tmp_path, payload, event=event, env=env).returncode == 0
        assert marker.is_file(), event


def test_ambiguous_commands_still_reach_the_real_guard(tmp_path):
    repo(tmp_path)
    started_package(tmp_path)
    marker, env = _watch_python(tmp_path)
    for body in (
        '{"command":"git push"}',
        '{"command":"git.exe reset --hard"}',
        '{"command":"git -c core.hooksPath=/tmp status"}',
        '{"toolInput":{"command":"env A=1 /usr/bin/git commit -m x"}}',
        '{"command":"","tool_input":{"command":"git stash pop"}}',
        '{"tool_input":{},"toolInput":{"command":"git clean -fd"}}',
        '{"command":"ls","command":"git push"}',
        '{"tool_input":{"command":"ls","command":"git push"}}',
        '{"tool_input":{"command":"ls"},"tool_input":{"command":"git push"}}',
        r'{"tool_input":{"comm\u0061nd":"git push"}}',
        r'{"tool\u005finput":{"command":"git push"}}',
        r'{"command":"g\u0069t push"}',
        r'{"command":"g\"i\"t push"}',
        """{"command":"g'i't push"}""",
        """{"command":"sh -c 'git push'"}""",
        '{"command":"ls && git push"}',
        r'{"command":"ls\ngit commit -m x"}',
        """{"command":"echo don't && git push"}""",
    ):
        marker.unlink(missing_ok=True)
        direct = _invoke([sys.executable, str(HOOK)], tmp_path, body)
        assert json.loads(direct.stdout)["decision"] == "block", body
        filtered = _invoke(["sh", str(LAUNCHER)], tmp_path, body, env=env)
        assert marker.is_file() and filtered.stdout == direct.stdout, body


def test_unproven_payloads_always_fall_back(tmp_path):
    repo(tmp_path)
    started_package(tmp_path)
    marker, env = _watch_python(tmp_path)
    for payload in (
        '{"command":"ls",}',
        '{"command":"ls"} garbage',
        '{"command":null}',
        '{"command":["ls"]}',
        r'{"command":"echo \\x"}',
        '{"command":"echo hello | wc -c"}',
        '{"command":"git status"}',
        '{"command":"ls","toolInput":{"command":"git push"}}',
        '{"command":"ls","extra":' + "[" * 129 + "]" * 129 + "}",
    ):
        marker.unlink(missing_ok=True)
        result = _invoke(["sh", str(LAUNCHER)], tmp_path, payload, env=env)
        assert marker.is_file() and result.returncode == 0, payload
        assert result.stdout == _invoke([sys.executable, str(HOOK)], tmp_path, payload).stdout


def test_host_matrix_keeps_all_hosts_with_four_canonical_events():
    sys.path.insert(0, str(ROOT / "hooks"))
    from adapters import EVENTS, HOSTS, capabilities

    assert EVENTS == ("start", "prompt", "pre_tool", "stop")
    assert len([host for host in HOSTS if capabilities(host)]) == 12
    assert all(set(capabilities(host)) <= set(EVENTS) for host in HOSTS)
    assert set(capabilities("pi")) == set(EVENTS)
    assert set(capabilities("dsh")) == {"pre_tool", "stop"}


def test_old_or_broken_probe_never_suppresses_python(tmp_path):
    repo(tmp_path)
    started_package(tmp_path)
    marker, env = _watch_python(tmp_path)
    awk = tmp_path / "awk"
    for probe in ("echo C", "echo N; exit 1", "exit 127"):
        awk.write_text(f"#!/bin/sh\ncat >/dev/null\n{probe}\n")
        awk.chmod(0o755)
        marker.unlink(missing_ok=True)
        result = _invoke(["sh", str(LAUNCHER)], tmp_path, '{"command":"git push"}', env=env)
        assert marker.is_file() and json.loads(result.stdout)["decision"] == "block"


def test_launcher_never_invokes_python_outside_spec(tmp_path):
    repo(tmp_path)
    fake = tmp_path / "bin"
    fake.mkdir()
    marker = tmp_path / "python-ran"
    python = fake / "python3"
    python.write_text(f"#!/bin/sh\ntouch {marker}\n")
    python.chmod(0o755)
    env = {**os.environ, "PATH": str(fake) + os.pathsep + os.environ["PATH"]}
    payload = json.dumps({"cwd": str(tmp_path), "tool_input": {"command": "echo can't"}})
    before = []
    for _ in range(15):
        started = time.perf_counter()
        result = _invoke(["sh", str(LAUNCHER)], tmp_path, payload, env=env)
        before.append((time.perf_counter() - started) * 1000)
        assert result.returncode == 0 and not result.stdout
    assert not marker.exists()
    assert statistics.median(before) < 50


def test_launcher_uses_payload_cwd_not_process_cwd(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    repo(project)
    started_package(project)
    payload = json.dumps({"cwd": str(project), "tool_input": {"command": "git commit -m example"}})
    original = _invoke([sys.executable, str(HOOK)], tmp_path, payload)
    filtered = _invoke(["sh", str(LAUNCHER)], tmp_path, payload)
    assert original.returncode == filtered.returncode == 0
    assert json.loads(original.stdout)["decision"] == json.loads(filtered.stdout)["decision"] == "block"


def test_escaped_and_duplicate_cwd_fall_through_without_bypass(tmp_path):
    project = tmp_path / "中文-路径"
    project.mkdir()
    repo(project)
    started_package(project)
    for payload in (
        json.dumps({"cwd": str(project), "command": "git push"}),
        '{"cwd":"/", "cwd":' + json.dumps(str(project)) + ', "command":"git push"}',
        json.dumps({"cwd": None, "workspaceRoot": str(project), "command": "git push"}),
    ):
        direct = _invoke([sys.executable, str(HOOK)], tmp_path, payload)
        launcher = _invoke(["sh", str(LAUNCHER)], tmp_path, payload)
        assert json.loads(direct.stdout)["decision"] == json.loads(launcher.stdout)["decision"] == "block"


def test_escaped_key_and_quoted_directory_cannot_bypass_dispatch(tmp_path):
    project = tmp_path / 'project "quoted"'
    project.mkdir()
    repo(project)
    started_package(project)
    payload = '{"c\\u0077d":' + json.dumps(str(project)) + ',"command":"git push"}'
    direct = _invoke([sys.executable, str(HOOK)], tmp_path, payload)
    launcher = _invoke(["sh", str(LAUNCHER)], tmp_path, payload)
    assert json.loads(direct.stdout)["decision"] == json.loads(launcher.stdout)["decision"] == "block"


def test_launcher_never_trusts_nested_or_invalid_json_cwd(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    repo(project)
    started_package(project)
    cases = (
        json.dumps({"metadata": {"cwd": "/"}, "cwd": str(project), "command": "git push"}),
        '{"cwd":"/", "extra":, "command":"git push"}',
    )
    for payload in cases:
        direct = _invoke([sys.executable, str(HOOK)], project, payload)
        launcher = _invoke(["sh", str(LAUNCHER)], project, payload)
        assert direct.stdout == launcher.stdout


def test_nested_repository_without_spec_is_a_noop(tmp_path):
    repo(tmp_path)
    started_package(tmp_path)
    nested = tmp_path / "nested"
    nested.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=nested, check=True)
    payload = json.dumps({"cwd": str(nested), "command": "git push"})
    result = _invoke(["sh", str(LAUNCHER)], tmp_path, payload)
    assert result.returncode == 0 and not result.stdout


def test_host_event_after_compaction_recovers_from_the_ledger(tmp_path):
    repo(tmp_path)
    started_package(tmp_path)
    assert cli(tmp_path, "verify", "task-value").returncode == 0
    payload = json.dumps({"cwd": str(tmp_path), "source": "compact"})
    result = _invoke(["sh", str(LAUNCHER)], tmp_path, payload, event="start")
    assert "spec.py check" in result.stdout


def test_launcher_relative_invocation_resolves_sibling_runtime(tmp_path):
    repo(tmp_path)
    started_package(tmp_path)
    payload = json.dumps({"cwd": str(tmp_path), "tool_input": {"command": "git commit -m wip"}})
    result = subprocess.run(
        ["/bin/sh", "spec-hook.sh", "--host", "claude", "pre_tool"],
        input=payload,
        cwd=ROOT / "hooks",
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout)["decision"] == "block"


def test_stable_launcher_uses_recorded_python_when_path_lacks_python3(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    repo(project)
    started_package(project)
    home = tmp_path / "home"
    home.mkdir()

    sys.path.insert(0, str(ROOT / "scripts"))
    import install_hooks

    launcher = install_hooks.sync_stable_launcher(ROOT, home=home, python_bin=sys.executable)
    # Minimal PATH with only cat and awk — no python3 or python at all.
    minimal_bin = tmp_path / "minimal-bin"
    minimal_bin.mkdir()
    for tool in ("cat", "awk"):
        for candidate in (f"/usr/bin/{tool}", f"/bin/{tool}"):
            if Path(candidate).exists():
                (minimal_bin / tool).symlink_to(candidate)
                break
    env = {"HOME": str(home), "PATH": str(minimal_bin)}
    payload = json.dumps({"cwd": str(project), "tool_input": {"command": "git commit -m wip"}})
    result = _invoke(["/bin/sh", str(launcher)], tmp_path, payload, env=env)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["decision"] == "block"


def test_stable_launcher_falls_back_to_shared_agents_when_recorded_root_deleted(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    repo(project)
    started_package(project)
    home = tmp_path / "home"
    shared = home / ".agents" / "skills" / "spec"
    shared.parent.mkdir(parents=True)
    shared.symlink_to(ROOT, target_is_directory=True)

    sys.path.insert(0, str(ROOT / "scripts"))
    import install_hooks

    dead_root = tmp_path / "deleted-codex-skill"
    launcher = install_hooks.sync_stable_launcher(dead_root, home=home, python_bin=sys.executable)
    env = {**os.environ, "HOME": str(home)}
    payload = json.dumps({"cwd": str(project), "tool_input": {"command": "git commit -m wip"}})
    result = _invoke(["/bin/sh", str(launcher)], tmp_path, payload, env=env)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["decision"] == "block"


def test_missing_runtime_degrades_with_exit_zero_and_diagnostic_only_inside_spec(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    sys.path.insert(0, str(ROOT / "scripts"))
    import install_hooks

    launcher = install_hooks.sync_stable_launcher(tmp_path / "gone", home=home, python_bin=sys.executable)
    env = {**os.environ, "HOME": str(home)}

    # Outside a Spec repo: silent exit 0.
    plain = tmp_path / "plain"
    plain.mkdir()
    repo(plain)
    out = _invoke(["/bin/sh", str(launcher)], plain, json.dumps({"cwd": str(plain)}), event="start", env=env)
    assert out.returncode == 0 and out.stdout == ""

    # Inside a Spec repo: exit 0 (never 127) + doctor hint on start/pre_tool, silent on stop.
    spec_repo = tmp_path / "spec-repo"
    spec_repo.mkdir()
    repo(spec_repo)
    (spec_repo / ".spec").mkdir()
    start = _invoke(["/bin/sh", str(launcher)], spec_repo, json.dumps({"cwd": str(spec_repo)}), event="start", env=env)
    assert start.returncode == 0
    body = json.loads(start.stdout)
    assert "/spec doctor" in body["hookSpecificOutput"]["additionalContext"]

    pre_tool = _invoke(["/bin/sh", str(launcher)], spec_repo, '{"command":"ls"}', env=env)
    assert "/spec doctor" in json.loads(pre_tool.stdout)["hookSpecificOutput"]["additionalContext"]

    stop = _invoke(["/bin/sh", str(launcher)], spec_repo, json.dumps({"cwd": str(spec_repo)}), event="stop", env=env)
    assert stop.returncode == 0 and stop.stdout == ""


def test_smoke_probe_detects_broken_dispatcher(tmp_path):
    sys.path.insert(0, str(ROOT / "hooks"))
    import hook_health

    broken = tmp_path / "broken_hook.py"
    broken.write_text("def oops(:\n", encoding="utf-8")
    assert hook_health._smoke_json_command(f"{sys.executable} {broken} --host claude start") is False
    ok = tmp_path / "ok_hook.py"
    ok.write_text("import sys; sys.stdin.read()\n", encoding="utf-8")
    assert hook_health._smoke_json_command(f"{sys.executable} {ok} --host claude start") is True
