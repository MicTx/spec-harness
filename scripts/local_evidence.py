"""Local-only Spec records, always-local runtime ignores, and repository hygiene checks."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from contextlib import suppress
from pathlib import Path

import gitx
from ledger import _freeze_path, archive_digest, atomic_write_text
from path_safety import validate_source_tree
from pkg_parse import PROTECTED, SLUG_RE, extract_branch, package_dir, package_kind

MARKER_NAME = "spec-local-evidence.json"
EVIDENCE_DIRS = ("specs", "docs", "plans", "archive", "autoplan", "autorun", "artifacts", "cache")
EVIDENCE_FILES = ("charter.md",)
SCOPES = tuple(f".spec/{name}" for name in (*EVIDENCE_DIRS, *EVIDENCE_FILES))
IGNORE_RULES = tuple(f"/.spec/{name}/" for name in EVIDENCE_DIRS) + tuple(f"/.spec/{name}" for name in EVIDENCE_FILES)
EXCLUDE_HEADER = "# Spec Harness local evidence (files stay on disk; architecture stays tracked)"
RUNTIME_IGNORE_RULES = ("/.spec/worktrees/", "/.spec/cache/", "/.spec/specs/*/state.json")
RUNTIME_EXCLUDE_HEADER = "# Spec Harness runtime state (always local; never committed)"
_QUICK_RULE_RE = re.compile(r"^/\.spec/specs/([^/]+)/$")


def is_evidence_path(path: str) -> bool:
    return any(path == scope or path.startswith(scope + "/") for scope in SCOPES)


def _common_dir(root: Path) -> Path | None:
    raw = gitx.git(root, "rev-parse", "--git-common-dir", check=False).stdout.strip()
    return (root / raw).resolve() if raw else None


def marker_path(root: Path) -> Path | None:
    return (c / MARKER_NAME) if (c := _common_dir(root)) is not None else None


def is_local(root: Path) -> bool:
    """Read policy without creating state, including on a fresh clone."""
    if (marker := marker_path(root)) is None:
        return False
    if marker.is_symlink():
        raise ValueError(f"local evidence marker must be a regular file: {marker}")
    if marker.is_file():
        if not isinstance(data := json.loads(marker.read_text("utf-8")), dict) or data.get("version") != 1:
            raise ValueError(f"invalid local evidence marker: {marker}")
        return True
    res = gitx.git(root, "check-ignore", "--no-index", "-q", "--", ".spec/specs/", check=False)
    if res.returncode not in (0, 1):
        raise ValueError(res.stderr.strip() or "Git ignore lookup failed")
    return res.returncode == 0


def _escape_slug(slug: str) -> str:
    return "".join(f"[{c}]" if c in "!#[]*?\\" else c for c in slug)


def _edit_exclude(root: Path, add: tuple[str, ...] = (), drop: set[str] = set(), *, err: str = "") -> list[str]:
    if (common := _common_dir(root)) is None:
        if err:
            raise ValueError(err)
        return []
    exclude = common / "info/exclude"
    if exclude.is_symlink() or exclude.parent.is_symlink():
        raise ValueError("Git exclude file or directory must not be symlinked")
    original = exclude.read_text("utf-8") if exclude.exists() else ""
    lines = original.splitlines()
    if drop:
        kept = [ln for ln in lines if ln not in drop]
        if len(kept) != len(lines):
            exclude.write_text(("\n".join(kept) + "\n") if kept else "", encoding="utf-8")
        return [ln for ln in lines if ln in drop]
    if missing := [ln for ln in add if ln not in lines]:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        prefix = "\n" if original and not original.endswith("\n") else ""
        exclude.write_text(original + prefix + "\n".join(missing) + "\n", encoding="utf-8")
    return missing


def ensure_runtime_ignores(root: Path) -> list[str]:
    with suppress(OSError):
        return _edit_exclude(root, add=(RUNTIME_EXCLUDE_HEADER, *RUNTIME_IGNORE_RULES))
    return []


def prune_quick_exclude(root: Path, slug: str) -> bool:
    return bool(_edit_exclude(root, drop={f"/.spec/specs/{_escape_slug(slug)}/"}))


def ignore_package(root: Path, slug: str, *, archived: bool = False) -> None:
    paths = [f".spec/specs/archive/{slug}"]
    if not archived:
        paths.append(f".spec/specs/{slug}")
    rules = tuple(f"/{_escape_slug(p)}/" for p in paths) if archived or not is_local(root) else ()
    _edit_exclude(root, add=rules, err="quick delivery requires Git metadata")
    for path in paths:
        if gitx.git(root, "check-ignore", "--no-index", "-q", f"{path}/spec.md", check=False).returncode != 0:
            raise ValueError("project ignore rules would expose quick evidence; use a standard package")


def ensure(root: Path) -> None:
    if (common := _common_dir(root)) is None:
        raise ValueError("purge requires a Git worktree")
    if (marker := common / MARKER_NAME).is_symlink():
        raise ValueError("local evidence metadata must not be symlinked")
    _edit_exclude(root, add=(EXCLUDE_HEADER, *IGNORE_RULES, RUNTIME_EXCLUDE_HEADER, *RUNTIME_IGNORE_RULES), err="x")
    content = json.dumps({"version": 1, "paths": list(SCOPES)}, indent=2) + "\n"
    if not marker.exists() or marker.read_text(encoding="utf-8") != content:
        marker.write_text(content, encoding="utf-8")


def _files(root: Path) -> list[Path]:
    if (root / ".spec").is_symlink():
        raise ValueError(".spec must not be a symlink")
    files = []
    for base in (root / scope for scope in SCOPES):
        if base.is_symlink() or base.is_file():
            files.append(base)
        elif base.is_dir():
            for p, dirs, names in os.walk(base, followlinks=False):
                files.extend(Path(p) / n for n in names + [d for d in dirs if (Path(p) / d).is_symlink()])
    return files


def _tracked(root: Path) -> list[str]:
    return [
        os.fsdecode(i) for i in gitx.git(root, "ls-files", "-z", "--", *SCOPES, text=False).stdout.split(b"\0") if i
    ]


def untrack(root: Path) -> int:
    if not (before := _tracked(root)):
        return 0
    if missing := [n for n in before if not os.path.lexists(root / n)]:
        raise ValueError("restore missing evidence before purge: " + ", ".join(missing[:5]))
    if (
        res := gitx.git(root, "rm", "-r", "--cached", "--quiet", "--ignore-unmatch", "--", *SCOPES, check=False)
    ).returncode:
        raise ValueError("evidence index removal failed: " + res.stderr.strip())
    if remaining := _tracked(root):
        raise ValueError("evidence remains tracked: " + ", ".join(remaining[:5]))
    return len(before)


def purge(root: Path, dry_run: bool = False) -> dict:
    root = gitx.toplevel(root) or root
    tracked, files = _tracked(root), _files(root)
    report = dict(local_mode=is_local(root), scopes=list(SCOPES), dry_run=dry_run)
    report.update(tracked_before=len(tracked), tracked_after=len(tracked), files_on_disk=len(files))
    report["bytes_on_disk"] = sum(p.lstat().st_size for p in files)
    if not dry_run:
        ensure(root)
        report.update(untracked=untrack(root), tracked_after=0, local_mode=True, marker=str(marker_path(root)))
    return report


def _archive_target(root: Path, slug: str) -> Path:
    target = (entries[0]["path"] if (entries := gitx.worktrees(root)) else root).resolve()
    for name in (".spec", "specs", "archive", slug):
        if (target := target / name).is_symlink():
            raise ValueError(f"archive destination must not be a symlink: {target}")
    return target


def preflight_archive(root: Path, slug: str) -> None:
    if is_local(root):
        validate_source_tree(root / ".spec/specs" / slug)
        if (target := _archive_target(root, slug)).exists():
            raise ValueError(f"local archive already exists: {target}")


def sync_archive(root: Path, archive: Path, slug: str, *, quick: bool = False) -> str | None:
    if not quick and not is_local(root):
        return None
    target = _archive_target(root, slug)
    if target == archive:
        return str(target)
    if archive.resolve() != archive:
        raise ValueError(f"archive source must not be symlinked: {archive}")
    validate_source_tree(archive)
    if target.exists():
        validate_source_tree(target)
        if not quick or archive_digest(target) != archive_digest(archive):
            raise ValueError(f"local archive already exists: {target}")
    if quick:
        _save_quick_receipt(root, target.parents[3], archive)
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".spec-archive-", dir=target.parent) as temp:
            shutil.copytree(archive, staged := Path(temp) / slug)
            staged.rename(target)
    return str(target)


def _save_quick_receipt(root: Path, primary: Path, archive: Path) -> None:
    slug = archive.name
    receipt, saved = (_freeze_path(package_dir(wt, slug)) for wt in (root, primary))
    if any(path.resolve() != path for path in (receipt, saved)):
        raise ValueError(f"Quick receipt must not be symlinked: {slug}")
    proof = receipt.read_text(encoding="ascii")
    lines = proof.splitlines()
    if len(lines) < 2 or lines[-1] != archive_digest(archive):
        raise ValueError(f"Quick archive receipt mismatch: {slug}")
    ignore_package(primary, slug, archived=True)
    if saved.exists():
        if saved.read_text(encoding="ascii") != proof:
            raise ValueError(f"Quick receipt already exists: {saved}")
    else:
        atomic_write_text(saved, proof, replace=False)


def preserve_quick_archives(wt: Path) -> None:
    for spec_file in (wt / ".spec/specs/archive").glob("*/spec.md"):
        slug = spec_file.parent.name
        spec = spec_file.read_text(encoding="utf-8")
        if SLUG_RE.fullmatch(slug) and package_kind(spec) == "quick":
            sync_archive(wt, spec_file.parent, slug, quick=True)


def removal_warning(primary: Path, wt: Path, branch: str, target: str, *, prepared: bool = False) -> str:
    specs = wt / ".spec/specs"
    managed = branch.startswith("spec/") and wt.parent == (primary / ".spec/worktrees").resolve()
    if not (managed or prepared and not branch.startswith("release/")):
        message = gitx.stdout(wt, "log", "-1", "--format=%B")
        claim = re.search(r"(?m)^Spec: ([\w-]+)\nSpec-Proof: ([a-f0-9]{64})$", message)
        owned = False
        with suppress(OSError, ValueError):
            if claim and branch not in PROTECTED and not branch.startswith("release/"):
                archive = specs / "archive" / claim[1]
                bound = extract_branch((archive / "spec.md").read_text())
                owned = bound == branch and archive_digest(archive) == claim[2]
        if not owned:
            return "external worktree kept; clean up manually"
    if gitx.dirty_paths(wt, exclude=()):
        return "worktree has uncommitted changes"
    if specs.is_dir() and any(p.is_dir() and p.name != "archive" for p in specs.iterdir()):
        return "active Spec package"
    ref = f"refs/heads/{target}"
    if not target or gitx.git(wt, "merge-base", "--is-ancestor", "HEAD", ref, check=False).returncode:
        return "worktree is not merged"
    for name in gitx.git(wt, "ls-files", "-oi", "--exclude-standard", "-z").stdout.split("\0"):
        if not name or name.startswith((".spec/cache/", ".pytest_cache/", ".ruff_cache/")):
            continue
        file = Path(name)
        if file.name == ".DS_Store" or file.suffix == ".pyc" and file.parent.name == "__pycache__":
            continue
        src, dst = wt / name, primary / name
        if name.startswith(".spec/specs/archive/") and dst.is_file() and src.is_file() and src.resolve() == src:
            source, saved = src.read_bytes(), dst.read_bytes()
            if dst.resolve() == dst and (saved == source or src.name == "runs.jsonl" and saved.startswith(source)):
                continue
        return f"ignored local file: {name}"
    return ""


def _scan_hygiene(top: Path, primary: Path, common: Path):
    cur = gitx.worktrees(top)
    dirs = [e["path"] / ".spec/specs" for e in cur if (e["path"] / ".spec/specs").is_dir()]
    active = {p.name for d in dirs for p in d.iterdir() if p.is_dir() and p.name != "archive"}
    probes = zip((".spec/worktrees/p", ".spec/cache/p", ".spec/specs/p/state.json"), RUNTIME_IGNORE_RULES)
    missing = [r for pr, r in probes if gitx.git(top, "check-ignore", "--no-index", "-q", pr, check=False).returncode]
    excl, dead = common / "info/exclude", []
    for ln in excl.read_text("utf-8").splitlines() if excl.is_file() and not excl.is_symlink() else ():
        if (m := _QUICK_RULE_RE.match(ln)) and m[1] != "archive" and not re.search(r"(?<!\[)[*?]", m[1]):
            if re.sub(r"\[(.)\]", r"\1", m[1]) not in active:
                dead.append(ln)
    prunable = [str(e["path"]) for e in cur if e.get("prunable")]
    target, stale_wts, kept = gitx.default_branch(primary), [], {}
    for e in cur[1:]:
        wt, ref = e["path"].resolve(), e["branch"]
        if wt == top or e.get("locked") or e.get("prunable") or not wt.is_dir():
            continue
        if ref.startswith("refs/heads/") and ref[11:] != target:
            if reason := removal_warning(primary, wt, ref[11:], target):
                kept[str(wt)] = reason
            else:
                stale_wts.append((wt, ref[11:]))
    freezes, stale_frz = common / "spec-freezes", []
    archive_roots = {*(d / "archive" for d in dirs), primary / ".spec/specs/archive"}
    for p in sorted(freezes.iterdir()) if freezes.is_dir() else ():
        if not p.is_file() or p.is_symlink() or p.name in active:
            continue
        specs = (ar / p.name / "spec.md" for ar in archive_roots)
        if not any(sp.is_file() and package_kind(sp.read_text("utf-8", "replace")) == "quick" for sp in specs):
            stale_frz.append(p)
    return missing, dead, prunable, stale_wts, stale_frz, kept


def audit_hygiene(root: Path, *, fix: bool = False) -> dict:
    if (top := gitx.toplevel(root)) is None or (common := _common_dir(top)) is None:
        return {"applicable": False, "clean": True}
    primary = entries[0]["path"].resolve() if (entries := gitx.worktrees(top)) else top
    if not (common / "spec-freezes").exists() and not any((e["path"] / ".spec").is_dir() for e in entries):
        return {"applicable": False, "clean": True}
    missing, dead, prunable, stale_wts, stale_frz, kept = _scan_hygiene(top, primary, common)
    fixed: dict[str, list[str]] = {}
    if fix:
        if missing and ensure_runtime_ignores(top):
            fixed["runtime_ignores"] = list(missing)
        if dead and _edit_exclude(top, drop=set(dead)):
            fixed["stale_quick_excludes"] = list(dead)
        for wt, br in stale_wts:
            if gitx.branch(wt) != br or removal_warning(primary, wt, br, gitx.default_branch(primary)):
                continue
            if not gitx.git(primary, "worktree", "remove", str(wt), check=False).returncode:
                fixed.setdefault("removed_worktrees", []).append(str(wt))
                if gitx.git(primary, "branch", "-d", br, check=False).returncode:
                    fixed.setdefault("retained_branches", []).append(br)
        if prunable and not gitx.git(primary, "worktree", "prune", check=False).returncode:
            fixed["pruned_worktrees"] = list(prunable)
        if done_frz := [p.name for p in stale_frz if not p.unlink()]:
            fixed["removed_freezes"] = done_frz
        for d in (primary / ".spec/worktrees", common / "spec-freezes"):
            with suppress(OSError):
                d.rmdir()
        missing, dead, prunable, stale_wts, stale_frz, kept = _scan_hygiene(top, primary, common)
    issues = {"missing_runtime_ignores": missing, "stale_quick_excludes": dead, "prunable_worktrees": prunable}
    issues.update(stale_worktrees=[str(w) for w, _ in stale_wts], stale_freezes=[p.name for p in stale_frz])
    report = dict(applicable=True, clean=not any(issues.values()), **issues)
    if kept:
        report["preserved_worktrees"] = kept
    return dict(report, fixed=fixed) if fix else report
