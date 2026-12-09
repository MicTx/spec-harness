"""Tests for deterministic multi-source harvester (`scripts/learn_sources.py`)."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from unittest import mock

import learn_sources
import pytest


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return res.stdout.strip()


def _init_git_repo(path: Path, *, remote: str = "") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "tester@example.com")
    if remote:
        _git(path, "remote", "add", "origin", remote)
    (path / "README.md").write_text("init\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "chore: initial")
    return path


def _claude_slug(p: Path) -> str:
    import re

    return re.sub(r"[^A-Za-z0-9]", "-", p.as_posix().rstrip("/") or "/")


def _pi_slug(p: Path) -> str:
    return f"--{p.as_posix().strip('/').replace('/', '-')}--"


def test_redact_text_and_find_secret_leaks(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = home / "work" / "proj"
    repo.mkdir(parents=True)
    api_k = "sk-" + "proj-" + "AbCdEf1234567890XyZ12345"
    gh_k = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1L2"
    aws_k = "AKIA" + "IOSFODNN7EXAMPLE"
    slk_k = "xoxb-" + "1234567890-1234567890-abcdef"
    pk_hdr = "-----BEGIN " + "RSA PRIVATE KEY-----"
    bearer = "Bearer " + "tok1234567890"
    assign = "api_key=" + "'superSecretValue99'"
    internal = "https://vault" + ".internal/v1/secret"
    other_home = "/" + "Users" + "/alice/secret/file.py"
    priv_var = "/" + "private" + "/var/folders/xx/tmp.txt"
    priv_host = "git." + "corp" + ".local"

    blob = "\n".join(
        [
            f"repo file {repo}/scripts/a.py and root {repo}",
            f"home file {home}/notes.md",
            f"remote {priv_host}/org/repo and github.com/ok/repo",
            api_k,
            gh_k,
            aws_k,
            slk_k,
            pk_hdr,
            bearer,
            assign,
            internal,
            other_home,
            priv_var,
        ]
    )
    assert len(learn_sources.find_secret_leaks(blob)) >= 8
    red = learn_sources.redact_text(blob, root=repo, home=home, extra_hosts=(priv_host, "github.com"))
    assert "scripts/a.py" in red
    assert "<repo>" in red
    assert "~/notes.md" in red
    assert "<private-remote>/org/repo" in red
    assert "github.com/ok/repo" in red
    assert "<user-home>/" in red
    assert "<private-url>/" in red
    assert "[REDACTED]" in red
    assert "alice" not in red
    assert learn_sources.find_secret_leaks(red) == []
    assert learn_sources.redact_text("") == ""
    assert learn_sources.find_secret_leaks("") == []


def test_discover_worktrees_and_spec_group_a(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    wt = tmp_path / "wt-feat"
    _git(repo, "worktree", "add", "-b", "feat/wt", str(wt), "HEAD")

    roots = learn_sources.discover_repo_roots(wt)
    assert repo.resolve() in roots and wt.resolve() in roots

    spec_dir = repo / ".spec"
    pkg = spec_dir / "specs" / "auth-flow"
    arch = spec_dir / "specs" / "archive" / "old-pkg"
    (pkg).mkdir(parents=True)
    (arch).mkdir(parents=True)
    (spec_dir / "docs").mkdir()
    (spec_dir / "plans").mkdir()

    (spec_dir / "charter.md").write_text("- Never store raw tokens in logs\n", encoding="utf-8")
    (spec_dir / "lessons.md").write_text("- Always validate redirect URIs before dispatch\n", encoding="utf-8")
    (spec_dir / "docs" / "arch.md").write_text("# Architecture\n- Shared queue invariant\n", encoding="utf-8")
    (spec_dir / "plans" / "p1.md").write_text("# Plan\n- Migrate parser first\n", encoding="utf-8")

    (pkg / "spec.md").write_text(
        "\n".join(
            [
                "# auth-flow",
                "## Goal",
                "- goal: Harden OAuth callback handling",
                "- done: Callback verifies nonce",
                "## Scope",
                "in: scripts/auth.py",
                "## Assumptions",
                "- A1 | State tokens expire quickly (needs verification)",
                "## Decisions",
                "- D1 | Reject empty state (reason: prevent CSRF)",
                "## Parked",
                "- P1 | Defer multi-tenant issuer",
                "## Forks",
                "- F1 | Legacy fallback | pick: reject | by: user | reversal: keep",
                "## Criteria",
                "- C1 | Invalid state returns 400 | task: t1",
            ]
        ),
        encoding="utf-8",
    )
    (pkg / "tasks.md").write_text(
        "- [ ] Validate nonce\n  - id: t1\n  - boundary: scripts/auth.py\n"
        "  - verify: `pytest -q tests/test_auth.py`\n  - origin: user\n",
        encoding="utf-8",
    )
    (pkg / "runs.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {"kind": "run", "task": "T1", "cmd": "pytest", "exit": 1, "sig": "sig1", "directive": "fix"}
                ),
                json.dumps({"kind": "unblock", "task": "T1", "reason": "seeded fixture"}),
                json.dumps({"kind": "gate", "findings": [{"code": "CRIT", "action": "block", "detail": "C1 open"}]}),
                json.dumps({"kind": "park-decision", "id": "P1", "choice": "defer", "reason": "out of scope"}),
                json.dumps({"kind": "review", "verdict": "warn", "summary": "missing edge case"}),
            ]
        ),
        encoding="utf-8",
    )
    (pkg / "completion-summary.md").write_text("- Verified callback state check\n", encoding="utf-8")
    (arch / "spec.md").write_text("## Goal\n- goal: Old archived migration\n", encoding="utf-8")
    (arch / "tasks.md").write_text("- [x] T9: Legacy checkbox item\n", encoding="utf-8")
    (spec_dir / "specs" / "bad-link").symlink_to(tmp_path / "nowhere")

    res = learn_sources.harvest_sources(wt, include_host_sessions=False)
    sp = res["sources"]["spec_packages"]
    assert sp["active"] == 1 and sp["archived"] == 1 and sp["docs"] == 2 and sp["lessons"] == 1
    kinds = {s["kind"] for s in res["signals"]}
    assert {
        "charter",
        "lesson",
        "doc",
        "goal",
        "assumption",
        "decision",
        "parked",
        "fork",
        "criterion",
        "task",
        "failure",
        "unblock",
        "gate",
        "review",
        "summary",
    }.issubset(kinds)
    assert any("skipped symlink bad-link" in w for w in res["warnings"])


def test_git_group_b_and_non_git_resilience(tmp_path: Path) -> None:
    non_git = tmp_path / "plain"
    non_git.mkdir()
    plain_res = learn_sources.harvest_sources(non_git, include_host_sessions=False)
    assert plain_res["sources"]["git"] == {"commits": 0, "fix_commits": 0, "spec_commits": 0}
    assert plain_res["co_changed_clusters"] == []

    priv_host = "git." + "internal" + ".example"
    repo = _init_git_repo(tmp_path / "gitrepo", remote=f"https://{priv_host}/team/spec.git")
    for idx in range(2):
        (repo / "a.py").write_text(f"a={idx}\n", encoding="utf-8")
        (repo / "b.py").write_text(f"b={idx}\n", encoding="utf-8")
        _git(repo, "add", "a.py", "b.py")
        _git(
            repo,
            "commit",
            "-m",
            f"fix: guard retry loop #{idx}",
            "-m",
            "Prevent infinite loop on timeout\n\nSpec: retry-fix\nSpec-Proof: tests/test_retry.py",
        )
    res = learn_sources.harvest_sources(repo, include_host_sessions=False)
    assert res["sources"]["git"]["commits"] == 3
    assert res["sources"]["git"]["fix_commits"] == 2
    assert res["sources"]["git"]["spec_commits"] == 2
    assert res["co_changed_clusters"] and res["co_changed_clusters"][0]["paths"] == ["a.py", "b.py"]
    assert all("tester@example.com" not in s["text"] for s in res["signals"])


def test_host_sessions_non_collision_and_deleted_worktrees(tmp_path: Path) -> None:
    home = tmp_path / "home"
    spec_repo = _init_git_repo(tmp_path / "spec")
    other_repo = _init_git_repo(tmp_path / "spec-other")
    del_wt = spec_repo / ".spec" / "worktrees" / "deleted-wt"
    claude_wt = spec_repo / ".claude" / "worktrees" / "old-claude-wt"

    # Claude projects + deleted worktree + lossy slug cwd mismatch + history.jsonl
    cproj = home / ".claude" / "projects"
    (cproj / _claude_slug(spec_repo)).mkdir(parents=True)
    (cproj / _claude_slug(other_repo)).mkdir(parents=True)
    (cproj / _claude_slug(del_wt)).mkdir(parents=True)

    (cproj / _claude_slug(spec_repo) / "ok.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"type": "snapshot", "summary": "ignored snapshot entry"}),
                json.dumps(
                    {
                        "type": "user",
                        "cwd": str(spec_repo),
                        "message": {"content": "Must always verify spec package checksum"},
                    }
                ),
                json.dumps({"type": "attachment", "cwd": str(spec_repo), "summary": "Attachment invariant note"}),
            ]
        ),
        encoding="utf-8",
    )
    # Lossy slug under spec_repo dir whose inner cwd points to spec-other -> must be REJECTED
    (cproj / _claude_slug(spec_repo) / "collision.jsonl").write_text(
        json.dumps({"type": "user", "cwd": str(other_repo), "message": {"content": "COLLISION_SHOULD_NOT_APPEAR"}}),
        encoding="utf-8",
    )
    (cproj / _claude_slug(other_repo) / "other.jsonl").write_text(
        json.dumps({"type": "user", "cwd": str(other_repo), "message": {"content": "OTHER_CLAUDE_NO"}}),
        encoding="utf-8",
    )
    (cproj / _claude_slug(del_wt) / "wt.jsonl").write_text(
        json.dumps({"type": "assistant", "cwd": str(del_wt), "message": {"content": "Recovered deleted worktree fix"}}),
        encoding="utf-8",
    )
    (home / ".claude" / "history.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"project": str(spec_repo), "display": "History fix for spec repo", "sessionId": "h1"}),
                json.dumps({"project": str(other_repo), "display": "OTHER_HISTORY_NO", "sessionId": "h2"}),
            ]
        ),
        encoding="utf-8",
    )

    # Codex sessions + archived + versioned state_*.sqlite
    csess = home / ".codex" / "sessions" / "2026"
    carch = home / ".codex" / "archived_sessions"
    csess.mkdir(parents=True)
    carch.mkdir(parents=True)
    rollout_file = csess / "rollout-1.jsonl"
    rollout_file.write_text(
        "\n".join(
            [
                json.dumps({"type": "session_meta", "payload": {"cwd": str(spec_repo)}}),
                json.dumps({"type": "token_count", "payload": {"tokens": 999}}),
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"type": "reasoning", "content": "Codex guard against stale cache"},
                    }
                ),
            ]
        ),
        encoding="utf-8",
    )
    (carch / "arch.jsonl").write_text(
        json.dumps({"type": "session_meta", "payload": {"cwd": str(other_repo)}})
        + "\n"
        + json.dumps({"type": "response_item", "payload": {"type": "message", "content": "OTHER_CODEX_NO"}}),
        encoding="utf-8",
    )
    db5 = home / ".codex" / "state_5.sqlite"
    with sqlite3.connect(db5) as conn:
        conn.execute(
            "CREATE TABLE threads (id TEXT, cwd TEXT, title TEXT, "
            "first_user_message TEXT, rollout_path TEXT, updated_at INT)"
        )
        conn.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?)",
            ("t1", str(spec_repo), "Codex thread title fix", "First prompt invariant", str(rollout_file), 100),
        )
        conn.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?)",
            ("t2", str(other_repo), "OTHER_THREAD_NO", "OTHER_FIRST_NO", "", 90),
        )

    # Pi sessions skipping injected sections
    pi_dir = home / ".pi" / "agent" / "sessions" / _pi_slug(claude_wt)
    pi_dir.mkdir(parents=True)
    (pi_dir / "s1.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"type": "session", "cwd": str(claude_wt)}),
                json.dumps(
                    {
                        "type": "message",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {"section": "preamble", "type": "text", "text": "INJECTED_PREAMBLE_NO"},
                                {"section": "skills", "type": "text", "text": "INJECTED_SKILLS_NO"},
                                {"type": "text", "text": "Pi assistant regression decision"},
                            ],
                        },
                    }
                ),
            ]
        ),
        encoding="utf-8",
    )

    # Gemini CLI tmp chats + Antigravity DB + brain
    g_ok = home / ".gemini" / "tmp" / "hash1"
    g_no = home / ".gemini" / "tmp" / "hash2"
    (g_ok / "chats").mkdir(parents=True)
    (g_no / "chats").mkdir(parents=True)
    (g_ok / ".project_root").write_text(str(spec_repo), encoding="utf-8")
    (g_ok / "chats" / "c1.json").write_text(
        json.dumps({"messages": [{"type": "user", "content": "Gemini user root cause query"}]}), encoding="utf-8"
    )
    # Missing .project_root and missing cwd inside JSON -> must NOT match blindly
    (g_no / "chats" / "c2.json").write_text(
        json.dumps({"messages": [{"type": "user", "content": "UNVERIFIED_GEMINI_NO"}]}), encoding="utf-8"
    )

    ag = home / ".gemini" / "antigravity"
    (ag / "brain" / "cid-1").mkdir(parents=True)
    (ag / "brain" / "cid-other").mkdir(parents=True)
    (ag / "conversations").mkdir(parents=True)
    (ag / "conversations" / "locked.db").write_bytes(b"not-sqlite")
    (ag / "brain" / "cid-1" / "notes.md").write_text("- Antigravity brain invariant note\n", encoding="utf-8")
    (ag / "brain" / "cid-other" / "notes.md").write_text("- OTHER_BRAIN_NO\n", encoding="utf-8")
    uri_encoded = spec_repo.as_uri()
    with sqlite3.connect(ag / "conversation_summaries.db") as conn:
        conn.execute(
            "CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT, "
            "preview TEXT, raw_summary TEXT, workspace_uris TEXT, last_modified_time INT)"
        )
        conn.execute("CREATE TABLE conversations_fts (conversation_id TEXT, user_body TEXT, agent_body TEXT)")
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?)",
            ("cid-1", "AG title fix", "AG preview", "AG raw summary", json.dumps([uri_encoded]), 200),
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?)",
            ("cid-other", "OTHER_AG_NO", "OTHER_AG_NO", "OTHER_AG_NO", json.dumps([other_repo.as_uri()]), 100),
        )
        conn.execute("INSERT INTO conversations_fts VALUES (?, ?, ?)", ("cid-1", "AG FTS user", "AG FTS agent"))

    # Zcode sqlite + workspace json/md (boundary check: spec vs spec-other)
    zb = home / ".zcode"
    (zb / "v2").mkdir(parents=True)
    (zb / "workspace" / "w1").mkdir(parents=True)
    with sqlite3.connect(zb / "v2" / "tasks-index.sqlite") as conn:
        conn.execute("CREATE TABLE project_roots (root_path TEXT)")
        conn.execute(
            "CREATE TABLE tasks (task_id TEXT, title TEXT, task_status TEXT, "
            "workspace_path TEXT, root_path TEXT, worktree_root TEXT, searchable_text TEXT)"
        )
        conn.execute("INSERT INTO project_roots VALUES (?)", (str(spec_repo),))
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("zt1", "Zcode task fix", "done", str(spec_repo), "", "", "prevent crash"),
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("zt2", "OTHER_ZCODE_NO", "done", str(other_repo), "", "", "OTHER_ZCODE_NO"),
        )
    (zb / "workspace" / "w1" / "ctx.md").write_text(f"Workspace path {spec_repo}/src\n", encoding="utf-8")
    (zb / "workspace" / "w1" / "other.md").write_text(f"OTHER_ZCODE_MD {other_repo}/src\n", encoding="utf-8")

    # DSH plain + zstd
    dsh_u = home / ".dsh" / "sessions" / _pi_slug(spec_repo) / "uuid-1"
    dsh_u.mkdir(parents=True)
    (dsh_u / "session.v4.jsonl").write_text(
        json.dumps({"cwd": str(spec_repo), "role": "user", "content": "DSH plain session fix"}), encoding="utf-8"
    )
    if shutil.which("zstd"):
        dsh_z = home / ".dsh" / "sessions" / _pi_slug(spec_repo) / "uuid-2"
        dsh_z.mkdir(parents=True)
        z_in = json.dumps({"cwd": str(spec_repo), "role": "assistant", "content": "DSH zstd workaround"})
        subprocess.run(
            ["zstd", "-q", "-o", str(dsh_z / "session.v4.jsonl.zstd")],
            input=z_in.encode("utf-8"),
            check=True,
        )

    res = learn_sources.harvest_sources(spec_repo, home=home, topic="checksum")
    joined = "\n".join(s["text"] for s in res["signals"])
    for forbidden in (
        "COLLISION_SHOULD_NOT_APPEAR",
        "OTHER_CLAUDE_NO",
        "OTHER_HISTORY_NO",
        "OTHER_CODEX_NO",
        "OTHER_THREAD_NO",
        "INJECTED_PREAMBLE_NO",
        "INJECTED_SKILLS_NO",
        "UNVERIFIED_GEMINI_NO",
        "OTHER_BRAIN_NO",
        "OTHER_AG_NO",
        "OTHER_ZCODE_NO",
        "OTHER_ZCODE_MD",
    ):
        assert forbidden not in joined

    for expected in (
        "Must always verify spec package checksum",
        "Recovered deleted worktree fix",
        "History fix for spec repo",
        "Codex thread title fix",
        "Codex guard against stale cache",
        "Pi assistant regression decision",
        "Gemini user root cause query",
        "AG FTS user",
        "Antigravity brain invariant note",
        "Zcode task fix",
        "DSH plain session fix",
    ):
        assert expected in joined

    if shutil.which("zstd"):
        assert "DSH zstd workaround" in joined
    assert "checksum" in res["signals"][0]["text"].lower()
    assert res["sources"]["sessions"]["codex"] == 1  # deduplicated between sessions/ and rollout_path


def test_repo_local_session_dirs_and_include_host_false(tmp_path: Path) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "app"
    (repo / ".spec" / "skills").mkdir(parents=True)
    (repo / ".spec" / "cache").mkdir(parents=True)
    (repo / ".agents").mkdir(parents=True)
    (repo / ".spec" / "notes.md").write_text("- Local spec root decision\n", encoding="utf-8")
    (repo / ".spec" / "skills" / "skip.md").write_text("- SKILL_SKIP_NO\n", encoding="utf-8")
    (repo / ".spec" / "cache" / "skip.json").write_text(json.dumps({"k": "CACHE_SKIP_NO"}), encoding="utf-8")
    (repo / ".agents" / "log.jsonl").write_text(json.dumps({"content": "Agents local warning"}), encoding="utf-8")

    (home / ".claude" / "projects" / _claude_slug(repo)).mkdir(parents=True)
    (home / ".claude" / "projects" / _claude_slug(repo) / "h.jsonl").write_text(
        json.dumps({"type": "user", "cwd": str(repo), "message": {"content": "HOST_SESSION_SKIP"}}),
        encoding="utf-8",
    )
    extra = tmp_path / "extra_sess"
    extra.mkdir()
    (extra / "custom.md").write_text("- Explicit session_dirs item\n", encoding="utf-8")

    res = learn_sources.harvest_sources(repo, home=home, session_dirs=[extra], include_host_sessions=False)
    joined = "\n".join(s["text"] for s in res["signals"])
    assert "Local spec root decision" in joined
    assert "Agents local warning" in joined
    assert "Explicit session_dirs item" in joined
    assert "SKILL_SKIP_NO" not in joined
    assert "CACHE_SKIP_NO" not in joined
    assert "HOST_SESSION_SKIP" not in joined


def test_resilience_bounds_symlinks_noise_and_volatile_dedup(tmp_path: Path) -> None:
    # Symlinked ancestor root/home must still work (only child entries are refused)
    real_base = tmp_path / "real"
    real_repo = real_base / "repo"
    real_home = real_base / "home"
    real_repo.mkdir(parents=True)
    real_home.mkdir(parents=True)
    link_repo = tmp_path / "link_repo"
    link_home = tmp_path / "link_home"
    link_repo.symlink_to(real_repo)
    link_home.symlink_to(real_home)

    # mtime ordering before max_sessions slice + >256KB line + >2MB head/tail + corrupt json/sqlite
    extra = tmp_path / "sess"
    extra.mkdir()
    files = []
    for idx in range(4):
        fp = extra / f"s{idx}.md"
        fp.write_text(f"- Session item number {idx} unique\n", encoding="utf-8")
        os.utime(fp, (1000 + idx * 100, 1000 + idx * 100))
        files.append(fp)

    # >2MB file with head & tail markers and huge >256KB middle line
    big = extra / "big.md"
    huge_line = "- " + ("X" * (300 * 1024)) + "\n"
    pad = "- filler line for padding\n" * 60000
    big.write_text("- Head invariant survived\n" + huge_line + pad + "\n- Tail invariant survived\n", encoding="utf-8")
    now = time.time() + 500
    os.utime(big, (now, now))
    os.utime(files[3], (now - 10, now - 10))

    # Corrupt JSONL, corrupt SQLite, symlinked DB in host home
    cdir = real_home / ".claude" / "projects" / _claude_slug(real_repo.resolve())
    cdir.mkdir(parents=True)
    (cdir / "bad.jsonl").write_text("{broken json\n", encoding="utf-8")
    (cdir / "sym.jsonl").symlink_to(files[0])

    # DSH zstd warning when zstd missing + immutable sqlite fallback
    dsh_u = real_home / ".dsh" / "sessions" / _pi_slug(real_repo.resolve()) / "u1"
    dsh_u.mkdir(parents=True)
    (dsh_u / "session.v4.jsonl.zstd").write_bytes(b"fake")
    (real_home / ".codex").mkdir(parents=True)
    (real_home / ".codex" / "state_1.sqlite").write_bytes(b"corrupt-sqlite")

    # Noise stripping & volatile token dedup
    (real_repo / ".spec").mkdir()
    b64 = "A" * 20 + "b" * 24 + "=="
    (real_repo / ".spec" / "noise.md").write_text(
        "\n".join(
            [
                "- <SYSTEM_MESSAGE>hidden prompt block</SYSTEM_MESSAGE> Real signal kept",
                "- Next: noisy preamble dropped",
                f"- Blob {b64} stripped cleanly",
                "- -rw-r--r-- 1 user staff 120 file.txt",
                "- Retry failed at 2026-12-09T10:11:12Z commit deadbeef1234 "
                "id 12345678-1234-1234-1234-1234567890ab #42",
                "- Retry failed at 2026-12-10T22:33:44Z commit cafebabe5678 "
                "id 87654321-4321-4321-4321-ba0987654321 #99",
            ]
        ),
        encoding="utf-8",
    )

    with mock.patch.object(learn_sources.shutil, "which", return_value=None):
        res = learn_sources.harvest_sources(link_repo, home=link_home, session_dirs=[extra], max_sessions=2)

    texts = "\n".join(s["text"] for s in res["signals"])
    assert "Head invariant survived" in texts
    assert "Tail invariant survived" in texts
    assert "Session item number 3 unique" in texts
    assert "Session item number 0 unique" not in texts  # older mtime sliced out
    assert "X" * 100 not in texts  # >256KB line skipped
    assert "hidden prompt block" not in texts
    assert "Real signal kept" in texts
    assert "noisy preamble dropped" not in texts
    assert b64 not in texts
    assert "-rw-r--r--" not in texts
    retry_sigs = [s for s in res["signals"] if "Retry failed at" in s["text"]]
    assert len(retry_sigs) == 1 and retry_sigs[0]["occurrences"] == 2
    assert any("zstd decoder unavailable" in w for w in res["warnings"])
    assert any("sqlite" in w for w in res["warnings"])
    assert any("corrupt jsonl" in w for w in res["warnings"])


def test_sqlite_immutable_fallback(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    repo.mkdir()
    (home / ".codex").mkdir(parents=True)
    db = home / ".codex" / "state_2.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE threads (id TEXT, cwd TEXT, title TEXT, "
            "first_user_message TEXT, rollout_path TEXT, updated_at INT)"
        )
        conn.execute("INSERT INTO threads VALUES ('1', ?, 'Immutable DB fallback', NULL, '', 1)", (str(repo),))

    real_connect = sqlite3.connect
    calls = []

    def flaky_connect(db_uri: str, *args, **kwargs):
        calls.append(db_uri)
        if "immutable=1" not in db_uri:
            raise sqlite3.OperationalError("database is locked")
        return real_connect(db_uri, *args, **kwargs)

    with mock.patch.object(learn_sources.sqlite3, "connect", side_effect=flaky_connect):
        res = learn_sources.harvest_sources(repo, home=home)

    assert len(calls) == 2 and "immutable=1" in calls[1]
    assert any("Immutable DB fallback" in s["text"] for s in res["signals"])


def test_sqlite_locked_execute_uses_immutable_fallback(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    repo.mkdir()
    (home / ".zcode" / "v2").mkdir(parents=True)
    db = home / ".zcode" / "v2" / "tasks-index.sqlite"
    locker = sqlite3.connect(db)
    try:
        locker.execute("CREATE TABLE project_roots (root_path TEXT)")
        locker.execute(
            "CREATE TABLE tasks (task_id TEXT, title TEXT, task_status TEXT, "
            "workspace_path TEXT, root_path TEXT, worktree_root TEXT, searchable_text TEXT)"
        )
        locker.execute("INSERT INTO project_roots VALUES (?)", (str(repo.resolve()),))
        locker.execute(
            "INSERT INTO tasks VALUES ('z1', 'Locked Zcode immutable fallback', 'done', ?, '', '', 'locked body')",
            (str(repo.resolve()),),
        )
        locker.commit()
        locker.execute("BEGIN EXCLUSIVE")
        locker.execute(
            "INSERT INTO tasks VALUES ('z2', 'Uncommitted row', 'done', ?, '', '', 'pending')",
            (str(repo.resolve()),),
        )
        res = learn_sources.harvest_sources(repo, home=home)
    finally:
        locker.close()

    assert any("Locked Zcode immutable fallback" in s["text"] for s in res["signals"])


def test_codex_state_db_schema_drift_falls_back_to_older_version(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    repo.mkdir()
    (home / ".codex").mkdir(parents=True)
    with sqlite3.connect(home / ".codex" / "state_6.sqlite") as conn:
        conn.execute("CREATE TABLE threads (wrong_col TEXT)")
    with sqlite3.connect(home / ".codex" / "state_5.sqlite") as conn:
        conn.execute(
            "CREATE TABLE threads (id TEXT, cwd TEXT, title TEXT, "
            "first_user_message TEXT, rollout_path TEXT, updated_at INT)"
        )
        conn.execute(
            "INSERT INTO threads VALUES ('t5', ?, 'Codex state_5 fallback title', 'first', '', 10)",
            (str(repo.resolve()),),
        )

    res = learn_sources.harvest_sources(repo, home=home)
    assert any("Codex state_5 fallback title" in s["text"] for s in res["signals"])
    assert any("state_6.sqlite" in w for w in res["warnings"])


def test_public_secret_scan_clean_on_owned_files() -> None:
    # Sanity check against repo's public export rules if present (skip silently in exported tree)
    scanner = Path(__file__).resolve().parents[1] / ".maintainer" / "tools" / "release" / "public_secret_scan.py"
    if not scanner.exists():
        pytest.skip("maintainer scanner absent in exported tree")
    for rel in ("scripts/learn_sources.py", "tests/test_learn_sources.py"):
        text = (Path(__file__).resolve().parents[1] / rel).read_text(encoding="utf-8")
        assert learn_sources.find_secret_leaks(text) == []
