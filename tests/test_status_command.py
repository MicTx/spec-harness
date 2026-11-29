"""The read-only status entry answers on every branch, including an unbound one.

`next` keeps its strict binding contract; `status` composes the same card
sources plus the package inventory and never needs an active package.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from tests.v3_support import SCRIPTS, SLUG, cli, git, make_package, repo, started_package


def _status(root: Path) -> dict:
    result = cli(root, "status")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _packages(card: dict) -> list[tuple[str, bool]]:
    return [(entry["slug"], entry["archived"]) for entry in card["packages"]]


def _spec_fingerprint(root: Path) -> dict[str, str]:
    result = {}
    for path in sorted((root / ".spec").rglob("*")):
        if path.is_file() and ".spec/cache" not in path.as_posix():
            result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _archive_fixture(root: Path, branch: str) -> Path:
    archive = root / ".spec" / "specs" / "archive" / SLUG
    archive.mkdir(parents=True)
    (archive / "spec.md").write_text(
        "# Fixture\n<!-- spec-format: 3 -->\n## Charter\n- V4 finish: commit | charter.md\n"
        f"## Binding\n- branch: `{branch}`\n",
        encoding="utf-8",
    )
    (archive / "tasks.md").write_text("", encoding="utf-8")
    return archive


def test_status_reports_the_bound_package_state(tmp_path):
    repo(tmp_path)
    make_package(tmp_path)

    card = _status(tmp_path)
    following = json.loads(cli(tmp_path, "next").stdout)

    assert (card["state"], card["stage"]) == (following["state"], following["stage"])
    assert card["slug"] == SLUG
    assert _packages(card) == [(SLUG, False)]
    assert "status" in cli(tmp_path, "--help").stdout


def test_status_prints_the_count_line_with_the_latest_archive(tmp_path):
    repo(tmp_path)
    started_package(tmp_path)
    assert cli(tmp_path, "verify", "task-value").returncode == 0
    assert cli(tmp_path, "check").returncode == 0

    printed = subprocess.run(
        [sys.executable, str(SCRIPTS / "spec.py"), "--root", str(tmp_path), "status"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )

    assert printed.returncode == 0, printed.stderr
    assert "Delivery complete" in printed.stdout
    assert f"Packages: 0 active, 1 archived, latest {SLUG}" in printed.stdout


def test_status_moves_with_the_lifecycle(tmp_path):
    repo(tmp_path)
    started_package(tmp_path)

    running = _status(tmp_path)

    assert running["state"] == "run"
    assert running["task"]["id"] == "task-value"


def test_status_reports_a_delivered_package_on_its_own_branch(tmp_path):
    repo(tmp_path)
    started_package(tmp_path)
    assert cli(tmp_path, "verify", "task-value").returncode == 0
    assert cli(tmp_path, "check").returncode == 0

    card = _status(tmp_path)

    assert card["state"] == "delivered"
    assert card["stage"] == "done"
    assert card["archived"] is True
    assert _packages(card) == [(SLUG, True)]


def test_status_answers_where_next_refuses_an_unbound_branch(tmp_path):
    repo(tmp_path)
    git(tmp_path, "checkout", "main")
    _archive_fixture(tmp_path, "spec/somewhere-else")

    assert cli(tmp_path, "next").returncode == 1

    card = _status(tmp_path)

    assert card["state"] == "no-package"
    assert card["slug"] == "main"
    assert _packages(card) == [(SLUG, True)]
    assert "/spec <goal>" in card["next"]


def test_status_answers_in_an_empty_project(tmp_path):
    repo(tmp_path)
    (tmp_path / ".spec" / "specs").mkdir(parents=True)

    card = _status(tmp_path)

    assert card["state"] == "no-package"
    assert card["packages"] == []


def test_status_requires_a_spec_checkout_like_list(tmp_path):
    repo(tmp_path)

    status_result = cli(tmp_path, "status")
    list_result = cli(tmp_path, "list")

    assert status_result.returncode == list_result.returncode == 1
    assert status_result.stderr == list_result.stderr


def test_status_names_the_linked_worktree_holder(tmp_path):
    repo(tmp_path)
    package = make_package(tmp_path)
    spec = package / "spec.md"
    spec.write_text(spec.read_text(encoding="utf-8").split("## Binding")[0].rstrip() + "\n", encoding="utf-8")
    git(tmp_path, "checkout", "main")
    git(tmp_path, "branch", "-D", f"spec/{SLUG}")
    assert cli(tmp_path, "--slug", SLUG, "plan-go").returncode == 0

    card = _status(tmp_path)

    assert card["state"] == "elsewhere"
    assert ".spec/worktrees" in card["worktree"]
    assert "continue there" in card["next"]
    assert card["packages"] == []


def test_status_is_read_only(tmp_path):
    repo(tmp_path)
    started_package(tmp_path)
    before = _spec_fingerprint(tmp_path)

    assert cli(tmp_path, "status").returncode == 0
    assert cli(tmp_path, "status", "--json").returncode == 0

    assert _spec_fingerprint(tmp_path) == before
