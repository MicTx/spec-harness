"""Deterministic, API-key-free multi-source harvester for `/spec learn`."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Iterable

import gitx
import ledger
import package
import pkg_parse

MAX_LINE_BYTES, MAX_FILE_BYTES, MAX_ZSTD_BYTES = 256 * 1024, 2 * 1024 * 1024, 4 * 1024 * 1024
_SKIP_SEC = frozenset({"preamble", "project_context", "skills", "mcp_servers"})
_SA = r"\b(?:token|password|passwd|secret|api_key|apikey)\s*[:=]\s*['\"]?(?!\[REDACTED\])[^\s'\",;]{6,}"
REDACT_PATTERNS = tuple(
    (n, re.compile(p, f))
    for n, p, f in (
        ("api-key", r"(?<![A-Za-z0-9_])sk-(?:proj-|ant-api\d+-)?[A-Za-z0-9_-]{20,}", 0),
        ("github-token", r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})", 0),
        ("aws-access-key", r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b", 0),
        ("slack-token", r"\bxox[baprs]-[A-Za-z0-9-]{20,}", 0),
        ("private-key", r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----", 0),
        ("bearer-token", r"\bBearer\s+(?!\[REDACTED\])[A-Za-z0-9._~+/=-]{8,}", re.I),
        ("secret-assign", _SA, re.I),
        ("internal-url", r"https?://[^/\s]+\.internal(?:[:/]|$)", re.I),
        ("private-path", r"/(?:Users|private|home)/[A-Za-z0-9_.-]+/", 0),
    )
)
_SYS_RE = re.compile(r"<(?:SYSTEM_MESSAGE|RULE\[[^\]]*\])>.*?</(?:SYSTEM_MESSAGE|RULE\[[^\]]*\])>", re.S)
_NOISE_RE = re.compile(
    r"^(?:Next:|Charter:|Pending:|Parked:|Failure:|Scope:|\[agy-fast startup snapshot\]|"
    r'Traceback \(most recent call last\):|\s*File "[^"]+", line \d+|\s+at .+:\d+:\d+)'
)
_B64_RE = re.compile(
    r"(?<![A-Za-z0-9+/=_-])(?=[A-Za-z0-9+/=]*[A-Z])(?=[A-Za-z0-9+/=]*[a-z0-9])[A-Za-z0-9+/]{40,}={0,2}"
)
_LS_RE = re.compile(r"^(?:total \d+|[drwx-]{10}\s+\d+\b.*|\s*[MADRC?!]{1,2}\s+\S+)$")
_HINT_RE = re.compile(
    r"\b(?:error|fail|exception|traceback|fix|bug|revert|root cause|because|invariant|"
    r"must|never|always|decision|workaround|warning|blocked|prevent|guard|regression)\b",
    re.I,
)
_FIX_RE = re.compile(r"\b(?:fix|fixes|fixed|revert|hotfix|workaround|regression|prevent|guard|harden)\b", re.I)
_FOOTER_RE = re.compile(r"(?m)^(Spec|Spec-Proof|Spec-Verify):\s*(.+)$")
_VOL = tuple(
    (re.compile(p), r)
    for p, r in (
        (r"\b\d{4}-\d{2}-\d{2}[tT ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[zZ]|[+-]\d{2}:?\d{2})?\b", "<ts>"),
        (r"\b\d{2}:\d{2}:\d{2}\b", "<clock>"),
        (r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "<uuid>"),
        (r"\b(?=[0-9a-f]*[a-f])[0-9a-f]{7,64}\b", "<sha>"),
        (r"#\d+|\b\d+\b", "<num>"),
    )
)


def _ok(p: Path, *, d: bool = False) -> bool:
    return not p.is_symlink() and (p.is_dir() if d else p.is_file())


def _loads(raw: str, store: _Store | None = None, label: str = "") -> object:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        store and label and store.warn(f"{label} json failed: {exc}")
        return None


def redact_text(
    text: str, *, root: Path | None = None, home: Path | None = None, extra_hosts: Iterable[str] = ()
) -> str:
    if not text:
        return ""
    out = text
    for base, ss, se in (*(((root, "", "<repo>"),) if root else ()), (home or Path.home(), "~/", "~")):
        for c in sorted({base.resolve(), Path(os.path.abspath(base))}, key=lambda p: len(str(p)), reverse=True):
            if px := c.as_posix().rstrip("/"):
                out = out.replace(px + "/", ss).replace(px, se)
    for h in sorted({x.strip() for x in extra_hosts if x and x.strip().lower() != "github.com"}, key=len, reverse=True):
        out = re.sub(re.escape(h), "<private-remote>", out, flags=re.I)
    for n, pat in REDACT_PATTERNS:
        if n == "private-path":
            out = pat.sub("<user-home>/", out)
        elif n == "internal-url":
            out = pat.sub(lambda m: "<private-url>" + (m.group(0)[-1] if m.group(0)[-1] in ":/" else ""), out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


def find_secret_leaks(text: str) -> list[str]:
    return [n for n, p in REDACT_PATTERNS if p.search(text)] if text else []


def discover_repo_roots(root: Path) -> list[Path]:
    cands = [root.resolve()] + ([t.resolve()] if (t := gitx.toplevel(root)) else [])
    return list(dict.fromkeys([*cands, *(e["path"].resolve() for e in gitx.worktrees(root))]))


class _Matcher:
    def __init__(self, roots: list[Path], raw_root: Path | None = None) -> None:
        self.exact, self.slugs, self.wt_p, self.wt_s = set(), set(), [], []
        for p in [*roots, *([Path(os.path.abspath(raw_root))] if raw_root else ())]:
            px = p.as_posix().rstrip("/") or "/"
            cs = re.sub(r"[^A-Za-z0-9]", "-", px)
            pr, pn = f"--{px.strip('/').replace('/', '-')}--", f"--{cs.strip('-')}--"
            self.exact.add(px)
            self.slugs.update((cs, pr, pn))
            self.wt_p += [f"{px}/.spec/worktrees/", f"{px}/.claude/worktrees/"]
            self.wt_s += [f"{cs}--spec-worktrees-", f"{cs}--claude-worktrees-"]
            for s in ("--spec-worktrees-", "--claude-worktrees-", "-.spec-worktrees-", "-.claude-worktrees-"):
                self.wt_s += [pr[:-2] + s, pn[:-2] + s]

    def match_path(self, val: object) -> bool:
        if not isinstance(val, str) or not (raw := val.strip()):
            return False
        norm = (urllib.parse.unquote(urllib.parse.urlsplit(raw).path) if raw.startswith("file://") else raw).rstrip(
            "/"
        ) or "/"
        return norm in self.exact or any(norm.startswith(p) for p in self.wt_p)

    def match_slug(self, name: str, kind: str) -> bool:
        return name in self.slugs or (
            (kind == "claude" or name.endswith("--")) and any(name.startswith(p) for p in self.wt_s)
        )


def _read_lines(path: Path, store: _Store | None = None, label: str = "") -> list[str]:
    try:
        if path.suffix == ".zstd":
            if not shutil.which("zstd"):
                store and store.warn("dsh: zstd decoder unavailable; skipped")
                return []
            proc = subprocess.Popen(["zstd", "-dc", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                raw = proc.stdout.read(MAX_ZSTD_BYTES) if proc.stdout else b""
            finally:
                proc.stdout and proc.stdout.close()
                proc.poll() is None and proc.terminate()
                proc.wait(timeout=5)
        elif (sz := path.stat().st_size) <= MAX_FILE_BYTES:
            raw = path.read_bytes()
        else:
            half = MAX_FILE_BYTES // 2
            with path.open("rb") as fh:
                head = fh.read(half).rsplit(b"\n", 1)[0]
                fh.seek(max(half, sz - half))
                raw = head + b"\n" + fh.read(half).split(b"\n", 1)[-1]
        return [ln.decode("utf-8", "replace") for ln in raw.splitlines() if len(ln) <= MAX_LINE_BYTES]
    except (OSError, subprocess.SubprocessError) as exc:
        store and label and store.warn(f"{label} read failed ({path.name}): {exc}")
        return []


def _recent(paths: Iterable[Path], limit: int) -> list[Path]:
    out = []
    for p in paths if limit > 0 else ():
        try:
            _ok(p) and out.append((p.stat().st_mtime, p))
        except OSError:
            pass
    return [p for _, p in sorted(out, key=lambda x: x[0], reverse=True)[:limit]]


def _walk(base: Path, suffixes: tuple[str, ...], skip: set[str] | None = None) -> list[Path]:
    out = []
    for cur, dirs, files in os.walk(base, followlinks=False) if _ok(base, d=True) else ():
        cp = Path(cur)
        dirs[:] = [d for d in sorted(dirs) if (not skip or d not in skip) and not (cp / d).is_symlink()]
        out.extend(cp / n for n in sorted(files) if Path(n).suffix.lower() in suffixes and _ok(cp / n))
    return out


def _db_q(path: Path, store: _Store, label: str, *queries: tuple[str, bool]) -> list[list[tuple]] | None:
    if path.is_symlink() or not path.is_file():
        path.is_symlink() and store.warn(f"{label}: skipped symlink")
        return None
    uri, err = (path.resolve().as_uri() if path.is_absolute() else f"file:{path}"), ""
    for sfx in ("?mode=ro", "?mode=ro&immutable=1"):
        conn = None
        try:
            conn = sqlite3.connect(f"{uri}{sfx}", uri=True, timeout=0.5)
            res = []
            for sql, opt in queries:
                try:
                    res.append(conn.execute(sql).fetchall())
                except sqlite3.Error as exc:
                    if not opt:
                        raise exc
                    res.append([])
            return res
        except sqlite3.Error as exc:
            err = f"{label}: sqlite failed ({exc})"
        finally:
            conn is not None and conn.close()
    err and store.warn(err)
    return None


class _Store:
    def __init__(self, root: Path, home: Path, hosts: tuple[str, ...]) -> None:
        self.root, self.home, self.hosts, self.items, self.warnings = root, home, hosts, {}, []

    def r(self, text: str) -> str:
        return redact_text(text, root=self.root, home=self.home, extra_hosts=self.hosts)

    def warn(self, msg: str) -> None:
        c = self.r(msg)[:200]
        c and c not in self.warnings and self.warnings.append(c)

    def add(self, k: str, raw: object, src: str, ref: str = "", paths: Iterable = (), meta: dict | None = None) -> None:
        if not isinstance(raw, str):
            return
        kept = [
            s
            for ln in _SYS_RE.sub(" ", raw).splitlines()
            if (s := _B64_RE.sub("", ln.strip()).strip())
            and not _NOISE_RE.match(s)
            and not (_LS_RE.match(s) and not _HINT_RE.search(s))
        ]
        if len(red := self.r(" ".join(" ".join(kept).split()))) < 6:
            return
        norm = " ".join(red[:280].lower().split())
        for pat, rep in _VOL:
            norm = pat.sub(rep, norm)
        h = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
        sref, sp = (self.r(ref)[:120] if ref else ""), [self.r(p)[:160] for p in paths if p]
        if ent := self.items.get((k, h)):
            ent["occurrences"] += 1
            sref and sref not in ent["evidence_refs"] and len(ent["evidence_refs"]) < 8 and ent["evidence_refs"].append(
                sref
            )
            ent["paths"].extend(x for x in sp if x not in ent["paths"] and len(ent["paths"]) < 8)
            return
        ent = {
            "kind": k,
            "text": red[:280],
            "paths": list(dict.fromkeys(sp))[:8],
            "evidence_refs": [sref] if sref else [],
            "occurrences": 1,
            "source": src,
            "hash": h,
            "meta": meta or {},
        }
        self.items[(k, h)] = ent

    def add_md(self, path: Path, src: str, kind: str, ref: str, limit: int = 60) -> None:
        lines = _read_lines(path, self, src)
        sample = lines if len(lines) <= limit else lines[: limit // 2] + lines[-(limit // 2) :]
        for ln in sample:
            s = ln.lstrip()
            if s.startswith(("#", "- ", "* ")):
                self.add(kind, s[2:].strip() if s.startswith(("- ", "* ")) else s.lstrip("# "), src, ref)


def _blocks(val: object) -> list[str]:
    if isinstance(val, str):
        return [val]
    out = []
    for it in val if isinstance(val, list) else ():
        if isinstance(it, str):
            out.append(it)
        elif isinstance(it, dict) and it.get("section") not in _SKIP_SEC and it.get("name") not in _SKIP_SEC:
            bt, txt = it.get("type", ""), it.get("text") or it.get("thinking") or it.get("content")
            bt in ("text", "thinking", "reasoning", "") and isinstance(txt, str) and out.append(txt)
            bt == "tool_use" and it.get("name") and out.append(f"tool_use:{it['name']}")
    return out


def _harvest_spec(root: Path, store: _Store) -> dict[str, int]:
    counts, seen, pkgs, add = {"active": 0, "archived": 0, "docs": 0, "lessons": 0}, set(), [], store.add
    for base in dict.fromkeys([root.resolve(), package.primary_root(root).resolve()]):
        if not _ok(sd := base / ".spec", d=True):
            continue
        for arch, pd in ((False, sd / "specs"), (True, sd / "specs/archive")):
            for p in sorted(pd.iterdir()) if _ok(pd, d=True) else ():
                if p.is_symlink():
                    store.warn(f"spec: skipped symlink {p.name}")
                elif p.is_dir() and (arch or p.name != "archive") and p.resolve() not in seen:
                    seen.add(p.resolve())
                    pkgs.append((arch, p))
        for df, k in ((sd / "charter.md", "charter"), (sd / "lessons.md", "lesson")):
            if _ok(df) and df.resolve() not in seen:
                seen.add(df.resolve())
                for ln in _read_lines(df, store, df.name):
                    if k == "lesson" or ln.strip().startswith(("-", "*")):
                        add(k, ln.lstrip("-* ").strip(), "spec", f"spec:{df.name}")
                        counts["lessons"] += int(k == "lesson")
        for md in [p for fd in (sd / "docs", sd / "plans", sd / "archive") for p in _walk(fd, (".md",))]:
            if md.resolve() not in seen:
                seen.add(md.resolve())
                counts["docs"] += 1
                store.add_md(md, "spec", "doc", f"spec:{md.name}")
    for arch, pkg in pkgs:
        counts["archived" if arch else "active"] += 1
        ref = f"spec:{pkg.name}"
        if _ok(sf := pkg / "spec.md") and (sl := _read_lines(sf, store, "spec")):
            sp = "\n".join(sl)
            sin = pkg_parse.scope_patterns(sp, True)
            for ln in pkg_parse.section(sp, "Goal"):
                if ln.startswith(("goal:", "done means:", "done:", "kind:", "repair-of:")):
                    add("goal", f"{pkg.name} {ln}", "spec", ref)
            for sec, k, px in (
                ("Assumptions", "assumption", "A"),
                ("Decisions", "decision", "D"),
                ("Parked", "parked", "P"),
            ):
                for r in pkg_parse.parse_ledger(sp, sec, px):
                    add(k, f"{r['id']}: {r['text']}", "spec", ref, sin)
            for fk in pkg_parse.parse_forks(sp):
                add("fork", f"{fk['id']}: {fk['text']}", "spec", ref, sin, fk)
            for c, t, tk in pkg_parse.criteria(sp):
                add("criterion", f"{c}: {t} (task={tk})", "spec", ref, sin)
        if _ok(tf := pkg / "tasks.md") and (tl := _read_lines(tf, store, "tasks")):
            try:
                tasks = pkg_parse.parse_tasks("\n".join(tl))
            except ValueError:
                tasks = []
            for t in tasks:
                m_ = {"id": t.id, "verify": t.command, "origin": t.origin, "depends_on": list(t.depends_on)}
                add("task", f"{t.title} verify `{t.command}`", "spec", ref, t.globs, m_)
            for ln in () if tasks else tl:
                re.match(r"^\s*-\s*\[[ x!>]\]\s+", ln) and add("task", ln.strip(), "spec", ref)
        for ln in _read_lines(pkg / "runs.jsonl", store, "runs") if _ok(pkg / "runs.jsonl") else ():
            if not isinstance(r := _loads(ln), dict):
                continue
            rk, g = r.get("kind", "run"), r.get
            if rk == "run" and g("exit") not in (None, 0):
                m_ = {"task": g("task", ""), "cmd": g("cmd", ""), "sig": g("sig", "")}
                txt = f"{m_['task']} cmd=`{m_['cmd']}` sig={m_['sig']} {g('directive', '')}"
                add("failure", txt, "spec", ref, meta=m_)
            elif rk == "gate":
                for f in g("findings", ()):
                    if isinstance(f, dict):
                        add("gate", f"{f.get('code', '')} ({f.get('action', '')}): {f.get('detail', '')}", "spec", ref)
            elif rk in ("unblock", "park-decision", "review"):
                tx = (
                    f"unblock {g('task', '')}: {g('reason', '')}"
                    if rk == "unblock"
                    else (
                        f"{g('id', '')} pick={g('choice', '')}: {g('reason', '')}"
                        if rk == "park-decision"
                        else f"review {g('verdict', '')}: {g('summary', '')}"
                    )
                )
                add("decision" if rk == "park-decision" else rk, tx, "spec", ref)
        _ok(cp := pkg / "completion-summary.md") and store.add_md(cp, "spec", "summary", f"{ref}/summary", 40)
    return counts


def _harvest_git(root: Path, max_commits: int, store: _Store) -> tuple[dict[str, int], list[dict]]:
    counts, co = {"commits": 0, "fix_commits": 0, "spec_commits": 0}, Counter()
    if gitx.toplevel(root) is None or max_commits <= 0:
        return counts, []
    res = gitx.git(
        root, "log", f"-n{max_commits}", "--format=%x1e%H%x1f%cI%x1f%s%x1f%b%x1d", "--name-only", check=False
    )
    if res.returncode != 0:
        store.warn(f"git log failed: {res.stderr.strip()}")
        return counts, []
    for rec in res.stdout.split("\x1e"):
        hdr, _, fblob = rec.partition("\x1d")
        hdr = hdr.strip()
        if len(parts := hdr.split("\x1f", 3)) < 3 or not hdr:
            continue
        sha, _, subj, body = parts[0], parts[1], parts[2], (parts[3] if len(parts) > 3 else "")
        files = [f.strip() for f in fblob.splitlines() if f.strip()][:20]
        counts["commits"] += 1
        if footers := _FOOTER_RE.findall(body):
            counts["spec_commits"] += 1
            tags = ", ".join(f"{k}:{v}" for k, v in footers if k == "Spec") or "Spec-Proof"
            store.add("git_spec", f"{subj} ({tags})", "git", f"git:{sha[:7]}", files)
        if _FIX_RE.search(subj) or _FIX_RE.search(body):
            counts["fix_commits"] += 1
            fb = next((ln.strip() for ln in body.splitlines() if ln.strip() and not ln.startswith("Spec")), "")
            store.add("git_fix", f"{subj}: {fb}" if fb else subj, "git", f"git:{sha[:7]}", files)
        sf = sorted(set(files))
        for i in range(len(sf)) if 2 <= len(sf) <= 12 else ():
            for j in range(i + 1, len(sf)):
                co[(sf[i], sf[j])] += 1
    return counts, [{"paths": [a, b], "count": c} for (a, b), c in co.most_common(15) if c >= 2]


def _extract_jsonl(host: str, fp: Path, rows: list[dict], m: _Matcher, trusted: bool = False) -> tuple[bool, list]:
    cwds, ext, matched = [], [], trusted
    for r in rows:
        rt = r.get("type", "")
        if host in ("claude", "pi"):
            if (host == "claude" or rt == "session") and isinstance(c := r.get("cwd"), str) and c.strip():
                cwds.append(c.strip())
            msg = r.get("message") if isinstance(r.get("message"), dict) else (r if host == "pi" else {})
            role = rt if host == "claude" else msg.get("role", "")
            ok_c = host == "claude" and rt in ("user", "assistant")
            ok_p = host == "pi" and rt == "message" and role in ("user", "assistant", "toolResult")
            if ok_c or ok_p:
                ext.extend(
                    ("session_user" if role == "user" else "session_reasoning", t) for t in _blocks(msg.get("content"))
                )
            elif host == "claude" and rt == "attachment" and isinstance(r.get("summary"), str):
                ext.append(("session_note", r["summary"]))
        elif host == "dsh":
            for ck in ("cwd", "workspace", "root_path"):
                isinstance(r.get(ck), str) and r[ck].strip() and cwds.append(r[ck].strip())
            if isinstance(txt := r.get("content") or r.get("text") or "", str) and txt:
                ext.append(("session_user" if (r.get("role") or r.get("type")) == "user" else "session_reasoning", txt))
        elif host == "codex" and rt not in {"token_count", "token_usage_record", "world_state"}:
            pl = r.get("payload") if isinstance(r.get("payload"), dict) else {}
            if rt == "session_meta":
                matched = matched or any(
                    m.match_path(c) for c in [pl.get("cwd"), *(pl.get("runtime_workspace_roots") or [])]
                )
            elif rt == "response_item" and pl.get("type") in ("message", "reasoning"):
                ext.extend(("session_reasoning", t) for t in _blocks(pl.get("content") or pl.get("summary")))
            elif rt == "response_item" and pl.get("type") == "function_call" and pl.get("name"):
                ext.append(("session_note", f"call {pl['name']} {str(pl.get('arguments', ''))[:120]}"))
            elif rt == "event_msg" and pl.get("type") in ("task_started", "task_complete", "turn_aborted"):
                ext.append(
                    ("session_note", f"{pl['type']}: {pl.get('last_agent_message', '') or pl.get('reason', '')}")
                )
    if host == "codex":
        return matched, ext
    ok = any(m.match_path(c) for c in cwds) if cwds else (m.match_slug(fp.parent.name, "pi") if host == "pi" else True)
    return ok, ext


def _harvest_hosts(home: Path, m: _Matcher, limit: int, store: _Store, counts: dict[str, int]) -> None:
    add = store.add

    def _subs(p: Path, kind: str, nodash: bool = False) -> list[Path]:
        out = []
        for s in sorted(p.iterdir()) if _ok(p, d=True) else ():
            if _ok(s, d=True) and (m.match_slug(s.name, kind) or (nodash and not s.name.startswith("--"))):
                out.extend(x for x in s.iterdir() if x.suffix == ".jsonl" and _ok(x))
        return out

    def _emit(host: str, fp: Path, trusted: bool = False) -> bool:
        lines = [ln for ln in _read_lines(fp, store, host) if ln.strip()]
        rows = [r for ln in lines if isinstance(r := _loads(ln), dict)]
        lines and not rows and store.warn(f"{host}: corrupt jsonl ({fp.name})")
        ok, pairs = _extract_jsonl(host, fp, rows, m, trusted)
        if not ok:
            return False
        counts[host] += 1
        ref = f"{host}:{fp.parent.name if host == 'dsh' else fp.name}"
        for k, txt in pairs:
            add(k, txt, host, ref)
        return True

    dsh = []
    for fp in _walk(home / ".dsh/sessions", (".jsonl", ".zstd")):
        pn = fp.parent.parent.name
        if fp.name in ("session.v4.jsonl", "session.v4.jsonl.zstd") and (
            m.match_slug(pn, "pi") or m.match_slug(pn, "claude")
        ):
            if not (fp.name.endswith(".zstd") and _ok(fp.parent / "session.v4.jsonl")):
                dsh.append(fp)
    codex_seen: set[Path] = set()
    cfs = _walk(home / ".codex/sessions", (".jsonl",)) + _walk(home / ".codex/archived_sessions", (".jsonl",))
    for host, fs in (
        ("claude", _subs(home / ".claude/projects", "claude")),
        ("codex", cfs),
        ("pi", _subs(home / ".pi/agent/sessions", "pi", True)),
        ("dsh", dsh),
    ):
        for fp in _recent(fs, limit * (10 if host == "codex" else 5)):
            if counts[host] >= limit:
                break
            _emit(host, fp) and host == "codex" and codex_seen.add(fp.resolve())
    ch = home / ".claude/history.jsonl"
    for ln in _read_lines(ch, store, "claude-history") if _ok(ch) else ():
        if isinstance(r := _loads(ln), dict) and m.match_path(r.get("project")):
            add("session_user", r.get("display"), "claude", f"claude:history:{r.get('sessionId', '')}")
    if _ok(cd := home / ".codex", d=True):
        dbs = [p for p in cd.iterdir() if p.name.startswith("state_") and p.suffix == ".sqlite" and _ok(p)]
        dbs.sort(key=lambda p: (int(mx.group(1)) if (mx := re.search(r"(\d+)", p.stem)) else 0, p.name), reverse=True)
        q = "SELECT id, cwd, title, first_user_message, rollout_path FROM threads ORDER BY updated_at DESC"
        for db in dbs:
            if res := _db_q(db, store, f"codex:{db.name}", (q, False)):
                for tid, cwd, title, first_msg, rollout in res[0]:
                    if m.match_path(cwd):
                        add("session_user", title, "codex", f"codex:{tid}")
                        add("session_user", first_msg, "codex", f"codex:{tid}")
                        rp = Path(rollout) if isinstance(rollout, str) and rollout else None
                        if rp and counts["codex"] < limit and _ok(rp) and rp.resolve() not in codex_seen:
                            _emit("codex", rp, True) and codex_seen.add(rp.resolve())
                break
    chats, pr_map = [], {}
    for s in sorted((home / ".gemini/tmp").iterdir()) if _ok(home / ".gemini/tmp", d=True) else ():
        if _ok(s, d=True) and _ok(cd := s / "chats", d=True):
            pr = next((s / n for n in (".project_root", "project_root") if _ok(s / n)), None)
            pr_ok = bool(pr and m.match_path(" ".join(_read_lines(pr, store, "gemini")).strip()))
            for p in cd.iterdir() if (pr is None or pr_ok) else ():
                if p.suffix == ".json" and _ok(p):
                    chats.append(p)
                    pr_map[p] = pr_ok
    for fp in _recent(chats, limit * 10):
        if counts["gemini"] >= limit:
            break
        if (data := _loads("\n".join(_read_lines(fp, store, "gemini")), store, f"gemini:{fp.name}")) is None:
            continue
        cands = [data.get(k) for k in ("project_root", "cwd", "workspace_path")] if isinstance(data, dict) else []
        ok_g = any(m.match_path(c) for c in cands) or (pr_map[fp] and not any(isinstance(c, str) and c for c in cands))
        if not ok_g:
            continue
        counts["gemini"] += 1
        msgs = data.get("messages", []) if isinstance(data, dict) else data if isinstance(data, list) else []
        for msg in (x for x in msgs if isinstance(x, dict)):
            kind = "session_user" if (msg.get("type") or msg.get("role")) == "user" else "session_reasoning"
            for t in _blocks(msg.get("content")) + _blocks(msg.get("thoughts")):
                add(kind, t, "gemini", f"gemini:{fp.name}")
    if _ok(ag := home / ".gemini/antigravity", d=True):
        q1 = "SELECT conversation_id, title, preview, raw_summary, workspace_uris FROM "
        q1 += "conversation_summaries ORDER BY last_modified_time DESC"
        q2 = "SELECT conversation_id, user_body, agent_body FROM conversations_fts"
        if res := _db_q(ag / "conversation_summaries.db", store, "antigravity:summaries", (q1, False), (q2, True)):
            fts = {str(cid): (ub, ab) for cid, ub, ab in res[1]}
            for cid, title, preview, raw_sum, uris_raw in res[0]:
                pu = _loads(uris_raw) if isinstance(uris_raw, str) and uris_raw.lstrip().startswith("[") else None
                uris = pu if isinstance(pu, list) else [u.strip() for u in str(uris_raw or "").split(",") if u.strip()]
                if any(m.match_path(u) for u in uris):
                    counts["gemini"] += 1
                    scid = str(cid)
                    ub, ab = fts.get(scid, (None, None))
                    for k_, t in (
                        ("session_reasoning", title),
                        ("session_reasoning", preview),
                        ("session_reasoning", raw_sum),
                        ("session_user", ub),
                        ("session_reasoning", ab),
                    ):
                        add(k_, t, "gemini", f"antigravity:{scid}")
                    if _ok(bdir := ag / "brain" / scid, d=True):
                        for md in _recent((p for p in bdir.iterdir() if p.suffix == ".md"), 10):
                            store.add_md(md, "gemini", "session_note", f"antigravity:{scid}/{md.name}")
                    if counts["gemini"] >= limit:
                        break
    if _ok(zb := home / ".zcode", d=True):
        q2 = "SELECT task_id, title, task_status, workspace_path, root_path, worktree_root, searchable_text FROM tasks"
        if res := _db_q(
            zb / "v2/tasks-index.sqlite", store, "zcode:tasks-index", ("SELECT * FROM project_roots", True), (q2, False)
        ):
            proj_ok = {
                c
                for r in res[0]
                if any(m.match_path(x) for x in r if isinstance(x, str))
                for c in r
                if isinstance(c, str)
            }
            for tid, title, status, wp, rp, wr, stext in res[1]:
                if any(m.match_path(c) or (isinstance(c, str) and c in proj_ok) for c in (wp, rp, wr)):
                    counts["zcode"] += 1
                    add("session_note", f"[{status}] {title}: {stext or ''}", "zcode", f"zcode:{tid}")
                    if counts["zcode"] >= limit:
                        break
        for fp in _recent(_walk(zb / "workspace", (".json", ".md")), limit * 5):
            blob = "\n".join(lines := _read_lines(fp, store, "zcode"))
            if fp.suffix == ".json" and isinstance(obj := _loads(blob), dict):
                if any(m.match_path(obj.get(k)) for k in ("workspace_path", "root_path", "cwd", "project")):
                    counts["zcode"] += 1
                    add("session_note", json.dumps(obj, ensure_ascii=False)[:280], "zcode", f"zcode:{fp.name}")
            elif fp.suffix == ".md" and any(re.search(re.escape(p) + r"(?:$|[/\s\"'`])", blob) for p in m.exact):
                counts["zcode"] += 1
                add("session_note", lines[0] if lines else "", "zcode", f"zcode:{fp.name}")


def _harvest_local(fp: Path, store: _Store) -> bool:
    if not (lines := _read_lines(fp, store, "repo_local")):
        return False
    ref = f"repo_local:{fp.name}"
    if fp.suffix == ".jsonl":
        for ln in lines:
            if isinstance(r := _loads(ln), dict):
                txt = r.get("content") or r.get("text") or r.get("message") or ""
                if isinstance(txt, dict):
                    for b in _blocks(txt.get("content")):
                        store.add("session_reasoning", b, "repo_local", ref)
                elif isinstance(txt, str):
                    store.add("session_note", txt, "repo_local", ref)
    elif fp.suffix == ".json":
        if (obj := _loads("\n".join(lines))) is None:
            return False
        store.add("session_note", json.dumps(obj, ensure_ascii=False)[:280], "repo_local", ref)
    else:
        store.add_md(fp, "repo_local", "session_note", ref, 80)
    return True


def harvest_sources(
    root: Path,
    *,
    topic: str = "",
    home: Path | None = None,
    session_dirs: list[Path] | None = None,
    include_host_sessions: bool = True,
    max_commits: int = 200,
    max_sessions: int = 30,
) -> dict:
    """Deterministically harvest Spec packages, Git history, and agent sessions."""
    roots, home_dir = discover_repo_roots(root), (home if home is not None else Path.home())
    primary, hosts = roots[0], set()
    for ln in gitx.git(root, "remote", "-v", check=False).stdout.splitlines():
        if len(ps := ln.split()) >= 2:
            h = urllib.parse.urlsplit(ps[1]).hostname or (
                ps[1].split("@", 1)[1].split(":", 1)[0] if "@" in ps[1] and ":" in ps[1] else ""
            )
            h and h.lower() != "github.com" and hosts.add(h)
    matcher, store = _Matcher(roots, raw_root=root), _Store(primary, home_dir, tuple(sorted(hosts)))
    spec_counts, (git_counts, co_changed) = _harvest_spec(root, store), _harvest_git(root, max_commits, store)
    seen_l, local_files = set(), []
    for base in dict.fromkeys([primary, package.primary_root(root).resolve()]):
        for name in (".spec", ".agents", ".zcode", ".claude", ".codex", ".pi"):
            skip = {"skills", "cache", "specs", "worktrees", "docs", "plans", "archive"} if name == ".spec" else None
            for fp in _walk(base / name, (".jsonl", ".json", ".md"), skip=skip):
                if (real := fp.resolve()) not in seen_l:
                    seen_l.add(real)
                    local_files.append(fp)
    sess = dict.fromkeys(("claude", "codex", "pi", "gemini", "zcode", "dsh"), 0)
    sess["repo_local"] = sum(1 for fp in _recent(local_files, max_sessions) if _harvest_local(fp, store))
    include_host_sessions and _harvest_hosts(home_dir, matcher, max_sessions, store, sess)
    for ed in session_dirs or ():
        if ed.is_dir():
            fs = (p for p in ed.iterdir() if p.suffix.lower() in (".jsonl", ".json", ".md") and _ok(p))
            sess["repo_local"] += sum(1 for fp in _recent(fs, max_sessions) if _harvest_local(fp, store))
    signals = list(store.items.values())
    if needle := topic.strip().lower():
        signals.sort(
            key=lambda s: (
                needle in s["text"].lower() or any(needle in p.lower() for p in s["paths"]),
                s["occurrences"],
            ),
            reverse=True,
        )
    return {
        "schema_version": 1,
        "generated_at": ledger.now(),
        "repo": {"name": primary.name, "branch": gitx.branch(root) or "", "roots_matched": len(roots)},
        "topic": topic.strip(),
        "sources": {"spec_packages": spec_counts, "git": git_counts, "sessions": sess},
        "warnings": store.warnings[:40],
        "signals": signals,
        "co_changed_clusters": co_changed,
    }
