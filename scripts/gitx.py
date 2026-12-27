"""Small Git interface shared by the task-package commands."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

GIT_CONTEXT = frozenset(
    "GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_PREFIX GIT_INDEX_FILE GIT_ALTERNATE_OBJECT_DIRECTORIES".split()
)
GIT_ENV_PREFIXES = ("GIT_CONFIG_", "GIT_OBJECT_DIRECTORY")
GIT_TRANSPORT = frozenset({"GIT_SSH_COMMAND", "GIT_SSH", "SSH_ASKPASS", "GIT_ASKPASS", "GIT_SSH_VARIANT"})
LEGACY_GIT_HOOK_MARKER = b"SPEC_CHECK_ALL_SCRIPT"
_HOOK_VIEW: ContextVar[dict] = ContextVar("hook_git_view", default={})
CANDIDATE_TOOLCHAIN_DIRS = (
    "node_modules .next .nuxt .venv venv .tox .pytest_cache .mypy_cache .ruff_cache vendor Pods target build dist"
).split()


def clean_env(*, index_file: Path | None = None, remote: bool = False) -> dict[str, str]:
    """Strip repo-context and GIT_CONFIG_* overrides; keep transport vars only for remote calls."""
    strip = GIT_CONTEXT if remote else GIT_CONTEXT | GIT_TRANSPORT
    env = {k: v for k, v in os.environ.items() if k not in strip and not k.startswith(GIT_ENV_PREFIXES)}
    return {**env, "GIT_OPTIONAL_LOCKS": "0", **({"GIT_INDEX_FILE": str(index_file)} if index_file else {})}


def git(root: Path, *args: str, check: bool = True, remote: bool = False, **options) -> subprocess.CompletedProcess:
    text, env = options.pop("text", True), options.pop("env", clean_env(remote=remote))
    cmd = ["git", "-C", str(root), *args]
    return subprocess.run(cmd, capture_output=True, text=text, check=check, env=env, **options)


@contextmanager
def hook_snapshot(root: Path):
    """Batch one event's read-only metadata. Detached or incomplete results use the usual queries."""
    paths = ("--git-common-dir", "--git-path", "spec-freezes", "--git-path", "hooks")
    rows = stdout(root, "rev-parse", *paths, "HEAD", "--symbolic-full-name", "HEAD", check=False).splitlines()
    view = {}
    if len(rows) == 5 and rows[4].startswith("refs/heads/") and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", rows[3]):
        rows[4] = rows[4].removeprefix("refs/heads/")
        view = dict(zip(("common", "freezes", "hooks", "head", "branch"), rows))
    token = _HOOK_VIEW.set({root: view})
    try:
        yield
    finally:
        _HOOK_VIEW.reset(token)


def hook_value(root: Path, key: str) -> str:
    return _HOOK_VIEW.get().get(root, {}).get(key, "")


def legacy_git_hooks(root: Path, *, retire: bool = False) -> list[str]:
    """Retire (rename) pre-v3 Spec Git hooks marked with LEGACY_GIT_HOOK_MARKER."""
    hooks = hook_value(root, "hooks") or stdout(root, "rev-parse", "--git-path", "hooks", check=False)
    found, stamp = [], time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + f".{time.time_ns() % 10**9:09d}Z"
    for path in [root / hooks / n for n in ("pre-commit", "pre-push")] if hooks else []:
        backup = path.with_name(f"{path.name}.spec-retired-{stamp}")
        try:
            if path.is_file() and LEGACY_GIT_HOOK_MARKER in path.read_bytes() and not (retire and backup.exists()):
                found.append(path.rename(backup) if retire else path)
        except OSError as exc:
            if isinstance(exc, PermissionError) and not retire and os.access(path, os.X_OK) and not path.is_dir():
                found.append(path)
    return [str(p) for p in found]


def stdout(root: Path, *args: str, check: bool = True) -> str:
    res = git(root, *args, check=check)
    return res.stdout.strip() if res.returncode == 0 else ""


@contextmanager
def temporary_index(root: Path, *, index_file: Path | None = None, revision: str | None = None):
    """Copy the index stat cache; never publish snapshot objects to the repository."""
    objects = (root / stdout(root, "rev-parse", "--git-path", "objects")).resolve()
    with tempfile.TemporaryDirectory(prefix="spec-tree-") as folder:
        index, private = Path(folder) / "index", Path(folder) / "objects"
        private.mkdir()
        env = clean_env(index_file=index)
        env["GIT_OBJECT_DIRECTORY"] = str(private)
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = json.dumps(str(objects), ensure_ascii=False)
        src = root / (index_file or stdout(root, "rev-parse", "--git-path", "index"))
        if revision is None and src.exists():
            shutil.copy2(src, index)
        else:
            git(root, "-c", "core.splitIndex=false", "read-tree", "--empty" if revision is None else revision, env=env)
        yield env


def append_exclude_lines(path: Path, existing: str, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = "\n" if existing and not existing.endswith("\n") else ""
    path.write_text(existing + prefix + "\n".join(lines) + "\n", encoding="utf-8")


def _safe_candidate_link(src: Path, dst: Path, text: str, *, toolchain: bool) -> tuple[Path, Path, str] | None:
    rel = Path(text)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or rel.as_posix() == "." or rel.parts[0] == ".git":
        return None
    src_entry = src / rel
    if not src_entry.exists():
        return None
    resolved = src_entry.resolve()
    if not toolchain and (not resolved.is_relative_to(src) or resolved == src):
        return None
    dst_entry = dst / rel
    if dst_entry.exists() or dst_entry.is_symlink():
        return None
    cur = dst
    for part in rel.parts[:-1]:
        cur = cur / part
        if (cur.is_symlink() or cur.exists()) and (not cur.is_dir() or not cur.resolve().is_relative_to(dst)):
            return None
    return dst_entry, resolved, f"/{rel.as_posix()}"


def _link_candidate_toolchains(src: Path, dst: Path) -> None:
    """Symlink gitignored toolchain dirs and validated SPEC_CANDIDATE_LINKS into the candidate checkout."""
    src, dst = src.resolve(), dst.resolve()
    excludes: list[str] = []
    links = {}
    for name in CANDIDATE_TOOLCHAIN_DIRS:
        if (src / name).is_dir() and not git(src, "check-ignore", "-q", "--", name, check=False).returncode:
            links[name] = True
    for part in os.environ.get("SPEC_CANDIDATE_LINKS", "").split(","):
        links.setdefault(part.strip(), False)
    for name, toolchain in links.items():
        if link := _safe_candidate_link(src, dst, name, toolchain=toolchain):
            dst_entry, resolved, pattern = link
            dst_entry.parent.mkdir(parents=True, exist_ok=True)
            dst_entry.symlink_to(resolved)
            excludes.append(pattern)
    if excludes:
        path = dst / ".git/info/exclude"
        append_exclude_lines(path, path.read_text("utf-8") if path.exists() else "", excludes)


def materialize_tree(root: Path, env: dict, tree: str, commit: str) -> Path:
    """A private checkout for verifies that must not see unowned working files."""
    checkout = Path(env["GIT_INDEX_FILE"]).parent / "candidate"

    def populate(src: Path, dst: Path, src_tree: str, oid: str, extra: tuple[str, ...] = ()) -> None:
        dst.mkdir(exist_ok=True)
        fmt = stdout(src, "rev-parse", "--show-object-format")
        git(dst, "init", "-q", f"--object-format={fmt}", "-b", branch(src) or "spec-candidate")
        real = (src / stdout(src, "rev-parse", "--git-path", "objects")).resolve()
        (dst / ".git/objects/info/alternates").write_text("\n".join((*extra, str(real))) + "\n", encoding="utf-8")
        for cmd in (("update-ref", "HEAD", oid), ("read-tree", src_tree), ("checkout-index", "--all")):
            git(dst, *cmd)
        for entry in git(dst, "ls-files", "--stage", "-z", text=False).stdout.split(b"\0"):
            if entry.startswith(b"160000 "):
                meta, raw = entry.split(b"\t", 1)
                sub, sub_oid = src / os.fsdecode(raw), meta.split()[1].decode("ascii")
                has_oid = (sub / ".git").exists() and not git(
                    sub, "cat-file", "-e", f"{sub_oid}^{{commit}}", check=False
                ).returncode
                if has_oid:
                    populate(sub, dst / os.fsdecode(raw), sub_oid, sub_oid)

    populate(root, checkout, tree, commit, (env["GIT_OBJECT_DIRECTORY"],))
    (checkout / ".spec").mkdir(exist_ok=True)
    _link_candidate_toolchains(root, checkout)
    return checkout


def branch(root: Path) -> str:
    return hook_value(root, "branch") or stdout(root, "branch", "--show-current", check=False)


def toplevel(root: Path) -> Path | None:
    return Path(out).resolve() if (out := stdout(root, "rev-parse", "--show-toplevel", check=False)) else None


def head(root: Path) -> str:
    return hook_value(root, "head") or stdout(root, "rev-parse", "HEAD", check=False)


def default_branch(root: Path) -> str:
    """Resolve the local default branch without network access."""
    ref = stdout(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", check=False)
    if ref.startswith("origin/"):
        return ref.removeprefix("origin/")
    names = stdout(root, "branch", "--format=%(refname:short)", check=False).splitlines()
    return next((name for name in ("main", "master") if name in names), "")


def worktrees(root: Path, *, check: bool = False) -> list[dict]:
    raw = git(root, "worktree", "list", "--porcelain", "-z", text=False, check=check).stdout
    entries = []
    for record in filter(None, os.fsdecode(raw).split("\0\0")):
        fields = dict((key, value) for key, _, value in (line.partition(" ") for line in record.split("\0")))
        entry = dict(path=Path(fields["worktree"]), branch=fields.get("branch", ""), head=fields.get("HEAD", ""))
        entry.update(dict.fromkeys(fields.keys() & {"locked", "prunable"}, True))
        entries.append(entry)
    return entries


def dirty_paths(root: Path, exclude: tuple[str, ...] = (".spec/",)) -> list[str]:
    fields, paths, i = git(root, "status", "--porcelain=v1", "--untracked-files=all", "-z").stdout.split("\0"), set(), 0
    while i < len(fields):
        f, i = fields[i], i + 1
        if f:
            extra = "R" in f[:2] or "C" in f[:2]
            cands, i = ([f[3:], fields[i]] if extra else [f[3:]]), i + int(extra)
            paths.update(p for p in cands if not any(p.startswith(prefix) for prefix in exclude))
    return sorted(paths)


def lock_dir(root: Path) -> Path:
    return root / (hook_value(root, "common") or stdout(root, "rev-parse", "--git-common-dir")) / "spec-locks"


@contextmanager
def package_lock(root: Path, slug: str):
    """Serialize claim and checkpoint transactions across linked worktrees."""
    path = lock_dir(root) / f"{slug}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if fcntl is None:
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
