"""Run disposable test refs against the authorized Gitea repository.

Usage: python3 tests/run_spec_push_remote_acceptance.py REMOTE ABSOLUTE_EVIDENCE
Keep the reported target until both Spec verify and check pass. Review the
evidence, then use the printed lease-qualified teardown command.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from verify_spec_push_remote_evidence import ROOT, git_refs, remote_url, require, runtime_digest, verify

GIT = shutil.which("git")
ENTRY = ROOT / "scripts" / "spec.py"
# This adapter changes only the answer to the sandbox clone's HEAD discovery.
# Source/target writes and all exact-ref queries use the real Git transport.
ADAPTER = """
import json
import os
import subprocess
import sys

real, target, source, trace = (os.environ[k] for k in (
    "SPEC_ACCEPT_GIT", "SPEC_ACCEPT_TARGET", "SPEC_ACCEPT_SOURCE", "SPEC_ACCEPT_TRACE",
))
args = sys.argv[1:]
prefix, command = args[:2], args[2:] if args[:1] == ["-C"] else args
if args[:1] != ["-C"]:
    prefix = []
if command == ["ls-remote", "--symref", "origin", "HEAD"]:
    out = subprocess.check_output([real, *prefix, "ls-remote", "--refs", "origin", target], text=True)
    oid, _, ref = out.strip().partition("\\t")
    if ref != target or not oid:
        sys.exit("sandbox target is missing")
    print(f"ref: {target}\\tHEAD\\n{oid}\\tHEAD")
elif command[:1] == ["push"]:
    options = [arg for arg in command[1:] if arg.startswith("--")]
    positional = [arg for arg in command[1:] if not arg.startswith("--")]
    if (
        len(positional) != 2 or positional[0] != "origin"
        or positional[1].partition(":")[2] not in (target, source)
        or any(arg != "--no-follow-tags" and not arg.startswith("--force-with-lease=") for arg in options)
    ):
        sys.exit("refusing a push outside the acceptance sandbox")
    sys.exit(subprocess.call([real, *args]))
elif command == ["ls-remote", "--refs", "origin", source]:
    out = subprocess.check_output([real, *args], text=True)
    if out:
        with open(trace, "a", encoding="utf-8") as log:
            log.write(json.dumps({"source": out.partition("\\t")[0]}) + "\\n")
    print(out, end="")
else:
    os.execv(real, [real, *args])
"""


def run(*args: str, cwd: Path, env: dict | None = None) -> str:
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise ValueError(f"{args[1:]!r} exited {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout.strip()


def git(root: Path, *args: str) -> str:
    return run(GIT, *args, cwd=root)


def spec(root: Path, *args: str, env: dict | None = None) -> dict:
    return json.loads(run(sys.executable, str(ENTRY), "--json", *args, cwd=root, env=env))


def seed(root: Path, target: str) -> tuple[str, str]:
    git(root, "config", "user.name", "Spec acceptance")
    git(root, "config", "user.email", "spec-acceptance@example.invalid")
    git(root, "switch", "--orphan", target)
    (root / ".gitignore").write_text(".env\n")
    (root / "fixture.txt").write_text("initial\n")
    git(root, "add", ".gitignore", "fixture.txt")
    git(root, "commit", "-qm", "Seed isolated acceptance refs")
    initial = git(root, "rev-parse", "HEAD")
    slug = "2026-12-24_acceptance-history"
    historical = f"spec/{slug}"
    git(root, "switch", "-c", historical)
    package = root / ".spec" / "specs" / slug
    package.mkdir(parents=True)
    (package / "spec.md").write_text(
        "<!-- spec-format: 3 -->\n## Goal\n- goal: Update fixture\n- done means: fixture is historical\n"
        "## Scope\n- in: fixture.txt\n## Criteria\n- C1 | Fixture matches | task-fixture\n"
    )
    (package / "tasks.md").write_text(
        "- [ ] Update fixture\n  - id: task-fixture\n  - boundary: fixture.txt\n"
        "  - verify: `grep -qx historical fixture.txt`\n  - expect: red\n"
    )
    spec(root, "plan-go")
    (root / "fixture.txt").write_text("historical\n")
    spec(root, "verify", "task-fixture")
    spec(root, "check")
    git(root, "switch", target)
    git(root, "merge", "--no-ff", "-m", "Integrate historical acceptance work", historical)
    return initial, historical


def main(remote: str, evidence_file: Path) -> None:
    remote = remote_url(remote)
    require(evidence_file.is_absolute() and not evidence_file.exists(), "supply a new absolute evidence path")
    digest = runtime_digest(ROOT)
    with tempfile.TemporaryDirectory(prefix="spec-push-gitea-") as tmp:
        sandbox = Path(tmp)
        faults = sandbox / "faults.jsonl"
        fault_output = run(
            sys.executable,
            "-m",
            "pytest",
            "-v",
            "tests/test_spec_push_remote_evidence.py",
            "-k",
            "fault_",
            cwd=ROOT,
            env=dict(os.environ, SPEC_PUSH_FAULT_TRACE=str(faults)),
        )
        root = sandbox / "fixture"
        prefix = f"refs/heads/spec-push-acceptance/{secrets.token_hex(8)}"
        target_ref, source_ref = prefix + "/target", prefix + "/source"
        target, source = (ref.removeprefix("refs/heads/") for ref in (target_ref, source_ref))
        default, before = git_refs(remote, target_ref, source_ref)
        require(default and target_ref not in before and source_ref not in before, "test refs already exist")
        git(sandbox, "clone", "--depth", "1", "--single-branch", "--no-checkout", remote, str(root))
        initial, historical = seed(root, target)
        historical_before = git(root, "rev-parse", historical)
        protected = sandbox / "protected"
        git(root, "worktree", "add", "-b", "spec/2026-12-24_acceptance-protected", str(protected))
        ignored = protected / ".env"
        ignored.write_text("fixture-only\n")

        def worktree_state():
            return dict(
                branch=git(protected, "branch", "--show-current"),
                head=git(protected, "rev-parse", "HEAD"),
                file_sha256=hashlib.sha256(ignored.read_bytes()).hexdigest(),
            )

        protected_before = worktree_state()
        unmerged = "spec/2026-12-24_acceptance-unmerged"
        git(root, "switch", "-c", unmerged, initial)
        (root / "unmerged.txt").write_text("keep\n")
        git(root, "add", "unmerged.txt")
        git(root, "commit", "-qm", "Keep an unmerged fixture")
        unmerged_before = git(root, "rev-parse", "HEAD")
        git(root, "switch", target)
        seeded = git(root, "rev-parse", "HEAD")
        print(f"Sandbox target {target_ref} is seeded at {seeded}", flush=True)
        git(root, "push", "--no-follow-tags", f"--force-with-lease={target_ref}:", "origin", f"{seeded}:{target_ref}")
        trace = sandbox / "trace.jsonl"
        adapter = sandbox / "git"
        adapter.write_text(f"#!{sys.executable}\n" + ADAPTER)
        adapter.chmod(0o700)
        env = dict(
            os.environ,
            PATH=str(sandbox) + os.pathsep + os.environ["PATH"],
            SPEC_ACCEPT_GIT=GIT,
            SPEC_ACCEPT_TARGET=target_ref,
            SPEC_ACCEPT_SOURCE=source_ref,
            SPEC_ACCEPT_TRACE=str(trace),
        )

        git(root, "switch", "-c", source)
        (root / "fixture.txt").write_text("delivery\n")
        git(root, "commit", "-qam", "Acceptance delivery fixture")
        source_before = git(root, "rev-parse", "HEAD")
        result = spec(root, "push", "--prepared", env=env)
        _, current = git_refs(remote, target_ref, source_ref)
        delivery = dict(
            before=seeded,
            after=current[target_ref],
            exit=0,
            output=result,
            entrypoint=str(ENTRY),
            candidate=digest,
            command=["push", "--prepared"],
            source_before=None,
            source_published=json.loads(trace.read_text().splitlines()[0])["source"],
            source_after=current.get(source_ref),
            local_source_before=source_before,
            local_source_after=git(root, "branch", "--list", source) or None,
        )
        local_proof = dict(
            historical_before=historical_before,
            historical_after=git(root, "branch", "--list", historical) or None,
            unmerged_before=unmerged_before,
            unmerged_after=git(root, "rev-parse", unmerged),
            worktree_before=protected_before,
            worktree_after=worktree_state(),
        )
        (root / "fixture.txt").write_text("direct\n")
        git(root, "commit", "-qam", "Acceptance direct fixture")
        result = spec(root, "push", "--prepared", env=env)
        _, final = git_refs(remote, target_ref, source_ref)
        direct = dict(
            before=current[target_ref],
            after=final[target_ref],
            exit=0,
            output=result,
            entrypoint=str(ENTRY),
            candidate=digest,
            command=["push", "--prepared"],
        )
        record = dict(
            remote=remote,
            authorization="User authorized using the project repository for testing",
            prefix=prefix,
            project_default=dict(ref=default, before=before["HEAD"], after=final["HEAD"]),
            delivery=delivery,
            direct=direct,
            local_proof=local_proof,
            faults=dict(
                cases=[json.loads(line) for line in faults.read_text().splitlines()], exit=0, output=fault_output
            ),
            retention="retain-test-target-through-final-check",
        )
        evidence_file.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    verify(evidence_file)
    lease = f"--force-with-lease={target_ref}:{direct['after']}"
    teardown = ["git", "push", "--no-follow-tags", lease, remote, f":{target_ref}"]
    print(f"After Spec check: {shlex.join(teardown)}")


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
