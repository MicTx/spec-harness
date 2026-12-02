"""Small Git interface shared by the task-package commands."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

GIT_CONTEXT = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_PREFIX"})
GIT_ENV_PREFIXES = ("GIT_CONFIG_", "GIT_OBJECT_DIRECTORY")
GIT_ENV_EXACT = frozenset({"GIT_INDEX_FILE", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "SSH_ASKPASS", "GIT_SSH_COMMAND"})
GIT_TRANSPORT = frozenset({"GIT_SSH_COMMAND", "GIT_SSH", "SSH_ASKPASS", "GIT_ASKPASS", "GIT_SSH_VARIANT"})
LEGACY_GIT_HOOK_MARKER = b"SPEC_CHECK_ALL_SCRIPT"
CANDIDATE_TOOLCHAIN_DIRS = (
    "node_modules",
    ".venv",
    "venv",
    "target",
    ".tox",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    "vendor",
    "Pods",
    "build",
    "dist",
)


def clean_env(*, index_file: Path | None = None, remote: bool = False) -> dict[str, str]:
    """Strip repo-context and GIT_CONFIG_* overrides; keep transport vars only for remote calls."""
    strip = GIT_CONTEXT | GIT_ENV_EXACT | (frozenset() if remote else GIT_TRANSPORT)
    env = {k: v for k, v in os.environ.items() if k not in strip and not k.startswith(GIT_ENV_PREFIXES)}
    env.update({k: os.environ[k] for k in (GIT_TRANSPORT if remote else ()) if k in os.environ})
    return {**env, "GIT_OPTIONAL_LOCKS": "0", **({"GIT_INDEX_FILE": str(index_file)} if index_file else {})}


def git(root: Path, *args: str, check: bool = True, remote: bool = False, **options) -> subprocess.CompletedProcess:
    text, env = options.pop("text", True), options.pop("env", clean_env(remote=remote))
    cmd = ["git", "-C", str(root), *args]
    return subprocess.run(cmd, capture_output=True, text=text, check=check, env=env, **options)


def legacy_git_hooks(root: Path, *, retire: bool = False) -> list[str]:
    """Retire (rename) pre-v3 Spec Git hooks marked with LEGACY_GIT_HOOK_MARKER."""
    hooks = git(root, "rev-parse", "--git-path", "hooks", check=False).stdout.strip()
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


def stdout(root: Path, *args: str) -> str:
    return git(root, *args).stdout.strip()


def _maybe_out(root: Path, *args: str) -> str:
    res = git(root, *args, check=False)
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
        if revision is not None:
            git(root, "-c", "core.splitIndex=false", "read-tree", revision, env=env)
        elif (src := root / (index_file or stdout(root, "rev-parse", "--git-path", "index"))).exists():
            shutil.copy2(src, index)
        else:
            git(root, "-c", "core.splitIndex=false", "read-tree", "--empty", env=env)
        yield env


def _append_excludes(dst: Path, excludes: list[str]) -> None:
    if not excludes:
        return
    exclude_file = dst / ".git" / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_file.read_text(encoding="utf-8") if exclude_file.exists() else ""
    prefix = "\n" if existing and not existing.endswith("\n") else ""
    exclude_file.write_text(existing + prefix + "\n".join(excludes) + "\n", encoding="utf-8")


def _safe_candidate_link(
    src: Path, src_root: Path, dst: Path, dst_root: Path, raw: str
) -> tuple[Path, Path, str] | None:
    text = raw.strip()
    if not text:
        return None
    rel = Path(text)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or rel.as_posix() == "." or rel.parts[0] == ".git":
        return None
    src_entry = src / rel
    if not src_entry.exists():
        return None
    resolved = src_entry.resolve()
    if not resolved.is_relative_to(src_root) or resolved == src_root:
        return None
    dst_entry = dst / rel
    if dst_entry.exists() or dst_entry.is_symlink():
        return None
    cur = dst
    for part in rel.parts[:-1]:
        cur = cur / part
        if (cur.is_symlink() or cur.exists()) and (not cur.is_dir() or not cur.resolve().is_relative_to(dst_root)):
            return None
    return dst_entry, resolved, f"/{rel.as_posix()}"


def _link_candidate_toolchains(src: Path, dst: Path) -> None:
    """Symlink gitignored toolchain dirs and validated SPEC_CANDIDATE_LINKS into the candidate checkout."""
    excludes: list[str] = []
    for name in CANDIDATE_TOOLCHAIN_DIRS:
        src_entry, dst_entry = src / name, dst / name
        if (
            src_entry.is_dir()
            and not dst_entry.exists()
            and not dst_entry.is_symlink()
            and git(src, "check-ignore", "-q", "--", name, check=False).returncode == 0
        ):
            dst_entry.symlink_to(src_entry.resolve())
            excludes.append(f"/{name}")

    src_root, dst_root = src.resolve(), dst.resolve()
    for raw in os.environ.get("SPEC_CANDIDATE_LINKS", "").split(","):
        link = _safe_candidate_link(src, src_root, dst, dst_root, raw)
        if link is None:
            continue
        dst_entry, resolved, pattern = link
        dst_entry.parent.mkdir(parents=True, exist_ok=True)
        dst_entry.symlink_to(resolved)
        excludes.append(pattern)

    _append_excludes(dst, excludes)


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
    return _maybe_out(root, "branch", "--show-current")


def toplevel(root: Path) -> Path | None:
    return Path(out).resolve() if (out := _maybe_out(root, "rev-parse", "--show-toplevel")) else None


def head(root: Path) -> str:
    return _maybe_out(root, "rev-parse", "HEAD")


def default_branch(root: Path) -> str:
    """Resolve the local default branch without network access."""
    ref = _maybe_out(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if ref.startswith("origin/"):
        return ref.removeprefix("origin/")
    names = set(_maybe_out(root, "branch", "--format=%(refname:short)").splitlines())
    return next((name for name in ("main", "master") if name in names), "")


def worktrees(root: Path) -> list[dict]:
    """Enumerate `git worktree list` entries with path, branch, and locked/prunable flags."""
    entries, cur = [], None
    for line in _maybe_out(root, "worktree", "list", "--porcelain").splitlines() + [""]:
        if line.startswith("worktree "):
            cur = {"path": Path(line[9:]), "branch": ""}
        elif cur is not None and line.startswith("branch "):
            cur["branch"] = line[7:]
        elif cur is not None and (key := line.split(" ", 1)[0]) in {"locked", "prunable"}:
            cur[key] = True
        elif not line and cur is not None:
            entries.append(cur)
            cur = None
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


@contextmanager
def package_lock(root: Path, slug: str):
    """Advisory cross-worktree lock for serializing package checkpoints and ledger writes."""
    if not (rel := _maybe_out(root, "rev-parse", "--git-path", f"spec-locks/{slug}.lock")):
        yield
        return
    lock_path = root / rel
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
