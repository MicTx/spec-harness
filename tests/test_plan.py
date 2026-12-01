import json
import subprocess

from tests.v3_support import SLUG, cli, make_package, repo


def test_static_lint_accepts_a_complete_v3_plan(tmp_path):
    repo(tmp_path)
    make_package(tmp_path)
    result = cli(tmp_path, "plan-lint", "--static")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["ready"] is True


def test_lint_rejects_a_verify_that_does_not_discriminate(tmp_path):
    repo(tmp_path)
    package = make_package(tmp_path, verify="false", expect="red")
    tasks = package / "tasks.md"
    tasks.write_text(tasks.read_text().replace("`false`", "`test -f app.py`"))
    result = cli(tmp_path, "plan-lint")
    assert result.returncode == 1
    assert any(gap["rule"] == "PLAN-001" for gap in json.loads(result.stdout)["gaps"])


def test_go_records_baseline_without_writing_a_repository_charter(tmp_path):
    repo(tmp_path)
    make_package(tmp_path)
    result = cli(tmp_path, "plan-go")
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / ".spec/charter.md").exists()
    assert '"kind": "baseline"' in (tmp_path / ".spec/specs" / SLUG / "runs.jsonl").read_text()


def test_plan_go_freezes_once_and_requires_the_bound_branch(tmp_path):
    repo(tmp_path)
    make_package(tmp_path)
    before = cli(tmp_path, "next")
    assert before.returncode == 0
    assert '"state": "plan"' in before.stdout
    assert cli(tmp_path, "plan-go").returncode == 0
    assert "- frozen:" in (tmp_path / ".spec/specs" / SLUG / "spec.md").read_text()
    assert cli(tmp_path, "plan-go").returncode == 1

    subprocess.run(["git", "checkout", "main"], cwd=tmp_path, check=True, capture_output=True)
    result = cli(tmp_path, "--slug", SLUG, "verify", "task-value")
    assert result.returncode == 1
    assert "package is bound to" in result.stderr


def test_plan_go_rejects_a_protected_branch_binding(tmp_path):
    repo(tmp_path)
    package = make_package(tmp_path)
    spec = package / "spec.md"
    spec.write_text(spec.read_text(encoding="utf-8").replace(f"spec/{SLUG}", "main"), encoding="utf-8")
    subprocess.run(["git", "checkout", "main"], cwd=tmp_path, check=True, capture_output=True)

    result = cli(tmp_path, "--slug", SLUG, "plan-go")

    assert result.returncode == 1
    assert "protected branch" in result.stderr


def test_lint_does_not_accept_only_nested_files_for_a_single_star_boundary(tmp_path):
    repo(tmp_path)
    (tmp_path / "src" / "deep").mkdir(parents=True)
    (tmp_path / "src" / "deep" / "nested.py").write_text("NESTED = True\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/deep/nested.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "nested source"], cwd=tmp_path, check=True)
    package = make_package(tmp_path)
    spec = package / "spec.md"
    spec.write_text(
        spec.read_text(encoding="utf-8").replace("- in: tests/**", "- in: tests/**\n- in: src/**"),
        encoding="utf-8",
    )
    (package / "tasks.md").write_text(
        "- [ ] Narrow\n  - id: task-value\n  - boundary: src/*.py\n  - verify: `test -f app.py`\n  - expect: green\n",
        encoding="utf-8",
    )

    result = cli(tmp_path, "plan-lint", "--static")

    assert result.returncode == 1
    assert any(gap["rule"] == "PLAN-002" for gap in json.loads(result.stdout)["gaps"])


def test_lint_rejects_a_boundary_wider_than_an_exact_scope(tmp_path):
    repo(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("A = True\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("B = True\n", encoding="utf-8")
    subprocess.run(["git", "add", "src"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "source"], cwd=tmp_path, check=True)
    package = make_package(tmp_path)
    spec = package / "spec.md"
    spec.write_text(
        spec.read_text(encoding="utf-8").replace("- in: tests/**", "- in: tests/**\n- in: src/a.py"),
        encoding="utf-8",
    )
    (package / "tasks.md").write_text(
        "- [ ] Too wide\n  - id: task-value\n  - boundary: src/**\n  - verify: `test -f app.py`\n  - expect: green\n",
        encoding="utf-8",
    )

    result = cli(tmp_path, "plan-lint", "--static")

    assert result.returncode == 1
    assert any(gap["rule"] == "PLAN-002" for gap in json.loads(result.stdout)["gaps"])


def test_amend_supports_emergent_support_and_revise_preserves_depends(tmp_path):
    from tests.v3_support import started_package

    repo(tmp_path)
    package = started_package(tmp_path)
    amend_file = tmp_path / ".spec" / "emergent.md"
    amend_file.write_text(
        "- [ ] Add support check\n  - id: task-em\n  - boundary: app.py\n"
        "  - verify: `true`\n  - depends-on: task-value\n  - origin: support\n",
        encoding="utf-8",
    )
    res = cli(tmp_path, "plan-amend", "--file", str(amend_file))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "origin: support" in (package / "tasks.md").read_text(encoding="utf-8")

    revise_file = tmp_path / ".spec" / "revise.md"
    revise_file.write_text(
        "- [ ] Add support check v2\n  - id: task-em\n  - boundary: app.py\n  - verify: `test -f app.py`\n",
        encoding="utf-8",
    )
    rev = cli(tmp_path, "plan-amend", "--revise", "--by", "V1", "--file", str(revise_file))
    assert rev.returncode == 0, rev.stdout + rev.stderr
    assert cli(tmp_path, "verify", "task-value").returncode == 0
    assert cli(tmp_path, "verify", "task-em").returncode == 0


def test_plan_go_rejects_foreign_prestaged_dirt_and_keeps_worktree_probe_failures_visible(tmp_path):
    repo(tmp_path)
    (tmp_path / "other.txt").write_text("staged\n", encoding="utf-8")
    subprocess.run(["git", "add", "other.txt"], cwd=tmp_path, check=True)
    make_package(tmp_path)
    res = cli(tmp_path, "plan-go")
    assert res.returncode == 1 and "other.txt" in res.stderr

    subprocess.run(["git", "restore", "--staged", "other.txt"], cwd=tmp_path, check=True)
    (tmp_path / "other.txt").unlink()
    subprocess.run(["git", "checkout", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "branch", "-D", f"spec/{SLUG}"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / ".spec" / "specs" / SLUG).mkdir(parents=True, exist_ok=True)
    # Write unbound draft with failing expect: green probe on main.
    spec = tmp_path / ".spec" / "specs" / SLUG / "spec.md"
    spec.write_text(spec.read_text(encoding="utf-8").split("## Binding")[0], encoding="utf-8")
    tasks = tmp_path / ".spec" / "specs" / SLUG / "tasks.md"
    tasks.write_text(tasks.read_text(encoding="utf-8").replace("`test -f app.py`", "`false`"), encoding="utf-8")
    failed_go = cli(tmp_path, "--slug", SLUG, "plan-go")
    assert failed_go.returncode == 1
    wt = tmp_path / ".spec" / "worktrees" / SLUG
    assert wt.is_dir()
    assert json.loads(cli(wt, "next").stdout)["state"] == "plan"


def test_lint_rejects_trivial_verify_commands_except_support(tmp_path):
    repo(tmp_path)
    package = make_package(tmp_path)
    tasks = package / "tasks.md"
    for cmd in ("true", ":", "exit 0", "echo ok", "printf 'ok'"):
        tasks.write_text(
            f"- [ ] Task\n  - id: task-value\n  - boundary: app.py\n  - verify: `{cmd}`\n  - expect: green\n",
            encoding="utf-8",
        )
        res = cli(tmp_path, "plan-lint", "--static")
        assert res.returncode == 1, cmd
        assert any(g["rule"] == "PLAN-001" for g in json.loads(res.stdout)["gaps"]), cmd

    tasks.write_text(
        "- [ ] Chained\n  - id: task-value\n  - boundary: app.py\n"
        "  - verify: `echo ok && test -f app.py`\n  - expect: green\n"
        "- [ ] Support\n  - id: task-sup\n  - boundary: app.py\n"
        "  - verify: `true`\n  - origin: support\n",
        encoding="utf-8",
    )
    assert cli(tmp_path, "plan-lint", "--static").returncode == 0
