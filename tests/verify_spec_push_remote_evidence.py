"""Check one candidate's Gitea push evidence without changing refs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
ENV = "SPEC_PUSH_REMOTE_EVIDENCE"
SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
FAULTS = {
    "target-push",
    "target-verification",
    "remote-delete",
    "remote-source-advance",
    "local-ref-advance",
    "worktree-binding",
    "worktree-data",
    "worktree-remove",
    "local-ref-delete",
}


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def runtime_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for script in sorted((root / "scripts").glob("*.py")):
        digest.update(script.name.encode("utf-8") + b"\0" + hashlib.sha256(script.read_bytes()).digest())
    return digest.hexdigest()


def remote_url(value: str) -> str:
    remote = urlsplit(value)
    require(
        remote.scheme in {"ssh", "https"}
        and remote.hostname
        and remote.path.startswith("/")
        and remote.path.endswith(".git")
        and not remote.query
        and not remote.fragment
        and not remote.password
        and (remote.scheme != "https" or not remote.username)
        and not any(character.isspace() for character in value),
        "evidence needs a network Git URL without credentials",
    )
    return value


def oid(value: str) -> str:
    require(isinstance(value, str) and SHA.fullmatch(value), "invalid Git object ID")
    return value


def git_refs(remote: str, *refs: str) -> tuple[str, dict[str, str]]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_CONFIG_")
        and key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"}
    }
    result = subprocess.run(
        ["git", "ls-remote", "--symref", remote_url(remote), "HEAD", *refs],
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
        check=True,
    )
    seen = {}
    default_ref = ""
    for line in result.stdout.splitlines():
        value, _, ref = line.partition("\t")
        if ref == "HEAD" and value.startswith("ref: "):
            default_ref = value.removeprefix("ref: ")
        elif ref:
            seen[ref] = oid(value)
    return default_ref, seen


def verify(path: Path, root: Path = ROOT) -> None:
    require(path.is_absolute(), f"{ENV} must be an absolute path")
    evidence = json.loads(path.read_text(encoding="utf-8"))
    remote = remote_url(evidence["remote"])
    require(evidence["authorization"].strip(), "missing sandbox authorization")
    prefix = evidence["prefix"]
    require(re.fullmatch(r"refs/heads/spec-push-acceptance/[a-z0-9-]+", prefix), "invalid sandbox prefix")
    target, source = prefix + "/target", prefix + "/source"
    default = evidence["project_default"]
    require(
        default["ref"].startswith("refs/heads/") and not default["ref"].startswith(prefix + "/"),
        "invalid project default",
    )
    require(oid(default["before"]) == oid(default["after"]), "project default changed during the test")
    digest = runtime_digest(root)
    delivery, direct = (evidence[name] for name in ("delivery", "direct"))
    for phase in (delivery, direct):
        before, after = oid(phase["before"]), oid(phase["after"])
        require(before != after and phase["exit"] == 0, "a phase did not publish a new target tip")
        require(
            phase["candidate"] == digest
            and Path(phase["entrypoint"]).is_absolute()
            and Path(phase["entrypoint"]).parts[-2:] == ("scripts", "spec.py")
            and phase["command"] == ["push", "--prepared"],
            "phase did not run the current candidate entry point",
        )
        require(phase["output"]["pushed"] is True and phase["output"]["head"] == after, "inconsistent push output")
    require(
        delivery["after"] == direct["before"]
        and delivery["output"]["branch"] == source.removeprefix("refs/heads/")
        and all(phase["output"]["target"] == target.removeprefix("refs/heads/") for phase in (delivery, direct))
        and delivery["output"]["merged"] is True
        and direct["output"]["merged"] is False
        and delivery["source_before"] is None
        and delivery["source_after"] is None
        and oid(delivery["source_published"]) == oid(delivery["local_source_before"])
        and delivery["local_source_after"] is None,
        "inconsistent delivery and direct evidence",
    )
    proof = evidence["local_proof"]
    require(
        oid(proof["historical_before"])
        and proof["historical_after"] is None
        and oid(proof["unmerged_before"]) == oid(proof["unmerged_after"])
        and proof["worktree_before"] == proof["worktree_after"]
        and proof["worktree_after"]["file_sha256"],
        "missing historical cleanup or local preservation proof",
    )
    faults = evidence["faults"]["cases"]
    require(
        {row["case"] for row in faults} >= FAULTS
        and all(
            row["expected"] == row["observed"]
            and row["diagnostic"]
            and row["retry"]
            and isinstance(row["worktree"], bool)
            for row in faults
        )
        and evidence["faults"]["exit"] == 0
        and evidence["faults"]["output"].strip()
        and evidence["retention"] == "retain-test-target-through-final-check",
        "missing documented fault coverage or resource retention",
    )
    live_default, live = git_refs(remote, default["ref"], target, source)
    require(
        live_default == default["ref"]
        and live.get("HEAD") == live.get(default["ref"]) == default["after"]
        and live.get(target) == direct["after"]
        and source not in live,
        "online Gitea refs do not match the acceptance evidence",
    )


def main() -> int:
    try:
        value = os.environ.get(ENV)
        require(value, f"{ENV} is required")
        verify(Path(value))
    except (KeyError, OSError, TypeError, ValueError, AttributeError, subprocess.SubprocessError) as exc:
        print(f"Spec push remote evidence: {exc}", file=sys.stderr)
        return 1
    print("Spec push remote evidence verified against live Git references.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
