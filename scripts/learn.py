"""First-principles distillation and incremental `.spec/skills` engine for `/spec learn`."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

import gitx
import learn_sources
import ledger

MAX_ITEMS_PER_SECTION = 25
SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
PRESERVE_START, PRESERVE_END = "<!-- spec-learn:preserve:start -->", "<!-- spec-learn:preserve:end -->"
SECTIONS = (
    ("cot_chains", "## Chain of Thought", " (Causal Reasoning)", ("cause", "mechanism", "invariant", "evidence")),
    ("workflows", "## Business Workflow", "", ("step", "precondition", "verification", "evidence")),
    ("rules", "## Rules & Invariants", "", ("directive", "rationale", "evidence")),
    ("troubleshooting", "## Problem-Solving Playbook", "", ("signature", "root_cause", "probe", "fix", "evidence")),
    ("tradeoffs", "## Viable Paths & Tradeoffs", "", ("option", "when", "pros_cons", "reversal", "evidence")),
)
_FIELDS, _DIMS = {s[0]: s[3] for s in SECTIONS}, tuple(s[0] for s in SECTIONS)
_TPL = {
    "cot_chains": "- **{cause}**: {mechanism} -> {invariant}{ev}",
    "workflows": "{n}. **{step}** — Precondition: {precondition}. Action: {step}. Verify: `{verification}`.",
    "rules": "- **{directive}**: {rationale}{ev}",
    "troubleshooting": (
        "- **Signature**: `{signature}` | **Root Cause**: {root_cause} | **Probe**: `{probe}` | **Fix**: {fix}"
    ),
    "tradeoffs": "- **{option}**: When {when}; trade-off: {pros_cons}; reversal: {reversal}.",
}
_DEF = {
    "cause": "Signal",
    "step": "Step",
    "precondition": "clean",
    "verification": "true",
    "directive": "Always verify",
    "signature": "failure",
    "probe": "git status",
    "option": "Option",
}
_C_RE = re.compile(r"\b(?:because|therefore|root cause|in order to|prevents?|invariant|so that|requires?)\b|->", re.I)
_R_RE = re.compile(r"\b(?:must|never|always|invariant|forbid(?:den)?|require[sd]?|reject(?:s|ed)?|shall)\b", re.I)
_E_RE = re.compile(r"\b(?:error|fail(?:ed|ure)?|exception|traceback|fix|revert|workaround|blocked|regression)\b", re.I)
_T_RE = re.compile(r"\b(?:vs\.?|trade-?off|alternative|fallback|reversal|prefer|instead)\b", re.I)


def _b(text: object, n: int = 280) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 3].rstrip() + "..."


def _slug(text: str, fb: str = "workflow") -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:64].strip("-") or fb


def _stem(item: str) -> str:
    s = re.sub(r"\s*\*\(evidence:[^)]*\)\*\s*$", "", re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", item.strip()))
    s = m.group(1) if (m := re.match(r"^\*\*[^*]+\*\*\s*(?::|—|-)?\s*(.+)$", s)) else s.replace("**", "")
    norm = " ".join(s.lower().split())
    for pat, rep in learn_sources._VOL:
        norm = pat.sub(rep, norm)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _synth_dims(sigs: list[dict], co: list[dict], cp: set[str]) -> dict[str, list[dict]]:
    dims, seen = {k: [] for k in _DIMS}, {k: set() for k in _DIMS}

    def put(k: str, ks: str, *vals: object) -> None:
        if (st := _stem(ks)) not in seen[k] and len(dims[k]) < 12:
            seen[k].add(st), dims[k].append(dict(zip(_FIELDS[k], vals)))

    for s in sigs:
        k, txt, m, ev = (
            s.get("kind", ""),
            _b(s.get("text", "")),
            s.get("meta") or {},
            list(s.get("evidence_refs") or ())[:3],
        )
        if not txt or txt.startswith("tool_use:"):
            continue
        if k in ("assumption", "summary", "goal") or _C_RE.search(txt):
            ps = re.split(r"\s*(?:->|because|therefore)\s*", txt, maxsplit=2, flags=re.I)
            put(
                "cot_chains",
                txt,
                _b(ps[0], 120),
                _b(ps[1] if len(ps) > 1 else txt, 160),
                _b(ps[2] if len(ps) > 2 else "Preserve contract", 120),
                ev,
            )
        if k == "task" or (k in ("git_spec", "session_note") and not txt.startswith("call ")):
            st = _b(txt.split(" verify `")[0], 140)
            put(
                "workflows",
                st,
                st,
                _b(", ".join(m.get("depends_on") or ()) or "clean", 120),
                _b(m.get("verify") or ("git status" if k == "git_spec" else "exit 0"), 120),
                ev,
            )
        if k in ("charter", "lesson", "gate", "criterion", "review") or _R_RE.search(txt):
            put("rules", txt, _b(txt.split(":", 1)[0] if ":" in txt else "Always enforce rule", 100), _b(txt, 220), ev)
        if k in ("failure", "git_fix", "unblock") or _E_RE.search(txt):
            put(
                "troubleshooting",
                txt,
                _b(m.get("sig") or m.get("task") or txt[:60], 80),
                _b(txt, 160),
                _b(m.get("cmd") or "git status --short", 100),
                f"Resolve {k} and re-verify",
                ev,
            )
        if k in ("fork", "decision", "parked") or _T_RE.search(txt):
            opt = _b(m.get("pick") or txt.split(":", 1)[0], 100)
            put(
                "tradeoffs",
                f"{opt} {txt}",
                opt,
                _b(txt, 160),
                "scope vs determinism",
                _b(m.get("reversal") or "revert/re-plan", 120),
                ev,
            )
    for cc in co:
        if len(ps := cc.get("paths") or []) >= 2 and (not cp or cp & set(ps)):
            st = _b(f"Update {ps[0]} alongside {ps[1]}", 140)
            put("workflows", st, st, "coupled modules", "pytest -q", [f"co-change:{cc.get('count', 2)}"])
    return dims


def build_dossier(
    root: Path,
    *,
    topic: str = "",
    skill: str = "",
    home: Path | None = None,
    session_dirs: list[Path] | None = None,
    include_host_sessions: bool = True,
    max_commits: int = 200,
    max_sessions: int = 30,
) -> dict:
    kw = {"topic": topic, "home": home, "session_dirs": session_dirs, "include_host_sessions": include_host_sessions}
    raw = learn_sources.harvest_sources(root, max_commits=max_commits, max_sessions=max_sessions, **kw)
    co, cmap, grp = raw.get("co_changed_clusters") or [], {}, defaultdict(list)
    for cc in co:
        if len(ps := cc.get("paths") or []) >= 2:
            ck = _slug(Path(ps[0]).parts[0] if len(Path(ps[0]).parts) > 1 else Path(ps[0]).stem)
            cmap.setdefault(ps[0], ck), cmap.setdefault(ps[1], ck)
    for sig in raw.get("signals") or ():
        p0, pt = (sig.get("paths") or (None,))[0], Path((sig.get("paths") or ("",))[0]).parts
        sub = (
            f"spec-{pt[1]}" if pt[:1] == (".spec",) and len(pt) > 1 else (pt[0] if len(pt) > 1 else Path(p0 or "").stem)
        )
        grp[cmap.get(p0) or (_slug(sub) if p0 else "general-workflow")].append(sig)
    rn, nd, cs = raw["repo"]["name"] or "repo", topic.strip().lower(), []
    for cid, sigs in grp.items():
        ps = list(dict.fromkeys(p for s in sigs for p in (s.get("paths") or ())))[:10]
        hit = bool(nd and (nd in cid or any(nd in x.lower() for x in [*ps, *(s["text"] for s in sigs)])))
        sc = sum(int(s.get("occurrences", 1)) for s in sigs) + len(ps) * 2 + (50 if hit else 0)
        sn = (
            _slug(skill)
            if skill and (hit or len(grp) == 1)
            else _slug(f"{rn}-{cid}" if cid == "general-workflow" else cid)
        )
        cs.append(
            {
                "id": cid,
                "skill_name": sn,
                "title": _b(" ".join(w.capitalize() for w in cid.split("-")), 80),
                "score": sc,
                "paths": ps,
                **_synth_dims(sigs, co, set(ps)),
            }
        )
    cs.sort(key=lambda c: c["score"], reverse=True)
    brief = "Distill top clusters into 5 SKILL.md sections without raw dumps; apply via `learn apply --from`."
    r = {"schema_version": 1, "generated_at": raw["generated_at"], "repo": raw["repo"], "topic": raw["topic"]}
    return {**r, "sources": raw["sources"], "warnings": raw["warnings"], "clusters": cs[:8], "agent_brief": brief}


def synthesize_skill(dossier: dict, *, skill_name: str = "") -> dict:
    cs, topic = dossier.get("clusters") or [], (dossier.get("topic") or "").strip().lower()
    pk = next((c for c in cs if topic and (topic in c.get("id", "") or topic in c.get("title", "").lower())), None) or (
        cs[0] if cs else {}
    )
    rn = (dossier.get("repo") or {}).get("name") or "project"
    name = skill_name or pk.get("skill_name") or _slug(f"{rn}-workflow")
    sc = f" covering {', '.join(pk['paths'][:3])}" if pk.get("paths") else f" for {rn}"
    ttl, ev = (
        pk.get("title") or " ".join(w.capitalize() for w in name.split("-")),
        [f"repo:{rn}"] + ([f"topic:{topic}"] if topic else []),
    )
    out: dict[str, object] = {
        "name": name,
        "title": ttl,
        "description": _b(f"Workflow & invariants{sc}, via /spec learn.", 260),
    }
    fb = {
        "cot_chains": (f"Changes in {rn}{sc}", "Validate boundaries", "Preserve gate integrity", ev),
        "workflows": (f"Verify {rn} changes", "clean worktree", "run test suite", ev),
        "rules": ("Always keep secrets out of tracked skills", "Validate SKILL.md before commit", ev),
        "troubleshooting": ("check failed", "boundary drift", "git status --short", "isolate and re-run", ev),
        "tradeoffs": ("Append-only merge", "updating .spec/skills", "keeps notes; needs prune", "prune manually", ev),
    }
    for k in _DIMS:
        merged, seen = [], set()
        for c in [pk, *(x for x in cs if x is not pk)] if cs else []:
            for it in c.get(k) or ():
                if (st := _stem(_fmt_item(k, it))) not in seen and len(merged) < MAX_ITEMS_PER_SECTION:
                    seen.add(st), merged.append(it)
        out[k] = merged or [dict(zip(_FIELDS[k], fb[k]))]
    return out


def _split_fm(text: str) -> tuple[dict[str, str], list[tuple[str, str]], str]:
    norm = text.replace("\r\n", "\n")
    lines = norm.splitlines(keepends=True) if norm.startswith("---\n") else []
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return {}, [], norm
    vals, raw, cur = {}, [], None
    for ln in lines[1:end]:
        if m := re.match(r"^([A-Za-z0-9_-]+):(.*)$", ln.rstrip("\n")):
            k, v = m.group(1), m.group(2).strip()
            cur = (k, [ln], [] if v in (">-", ">", "|-", "|") else None)
            vals[k] = "" if cur[2] is not None else v.strip("\"'")
            raw.append(cur)
        elif cur and cur[2] is not None and (ln.startswith((" ", "\t")) or not ln.strip()):
            cur[1].append(ln), ln.strip() and cur[2].append(ln.strip())
            vals[cur[0]] = " ".join(cur[2])
    return vals, [(k, "".join(b)) for k, b, _ in raw], "".join(lines[end + 1 :])


def _split_blocks(body: str) -> list[tuple[str, str | None, str]]:
    blocks, kind, sec, buf, p_depth, in_f = [], "preamble", None, [], 0, False
    for ln in body.splitlines(keepends=True):
        if not in_f:
            p_depth += ln.count(PRESERVE_START)
        in_f = not in_f if ln.strip().startswith("```") and p_depth == 0 else in_f
        if p_depth == 0 and not in_f and ln.startswith("## "):
            buf and blocks.append((kind, sec, "".join(buf)))
            sec = next((k for k, pfx, _, _ in SECTIONS if ln.rstrip("\n").startswith(pfx)), None)
            kind, buf = ("managed" if sec else "custom"), [ln]
        else:
            buf.append(ln)
        if not in_f:
            p_depth = max(0, p_depth - ln.count(PRESERVE_END))
    buf and blocks.append((kind, sec, "".join(buf)))
    return blocks


def _scan_sec(lines: list[str]) -> tuple[list[str], int]:
    items, end_i, p_depth, in_f, i = [], 1, 0, False, 1
    while i < len(lines):
        ln = lines[i]
        if not in_f:
            p_depth += ln.count(PRESERVE_START)
        in_f = not in_f if ln.strip().startswith("```") and p_depth == 0 else in_f
        if p_depth == 0 and not in_f and re.match(r"^\s*(?:[-*]|\d+\.)\s+", ln):
            items.append(ln.strip())
            i += 1
            while i < len(lines) and lines[i].startswith(("  ", "\t")) and PRESERVE_START not in lines[i]:
                i += 1
            end_i = i
        else:
            if not in_f:
                p_depth = max(0, p_depth - ln.count(PRESERVE_END))
            i += 1
    return items, end_i


def _walk_guard(val: object, root: Path | None = None, home: Path | None = None, *, redact: bool = True) -> object:
    if isinstance(val, str):
        s = learn_sources.redact_text(val, root=root, home=home) if redact else val
        if leaks := learn_sources.find_secret_leaks(s):
            raise ValueError(f"unresolved secret/PII pattern: {', '.join(leaks)}")
        return s
    return (
        [_walk_guard(x, root, home, redact=redact) for x in val]
        if isinstance(val, list)
        else ({k: _walk_guard(v, root, home, redact=redact) for k, v in val.items()} if isinstance(val, dict) else val)
    )


def parse_skill_payload(
    text: str, *, is_json: bool = False, root: Path | None = None, home: Path | None = None
) -> dict:
    if is_json:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON payload must be an object")
    else:
        vals, raw_items, body = _split_fm(text)
        if not vals.get("name") or not vals.get("description", "").strip():
            raise ValueError("Markdown payload requires frontmatter `name` and `description`")
        secs = {k: [] for k in _DIMS}
        for kind, sec, raw in _split_blocks(body):
            kind == "managed" and sec and secs[sec].extend(_scan_sec(raw.splitlines(keepends=True))[0])
        title = next((ln[2:].strip() for ln in body.splitlines() if ln.startswith("# ")), "")
        ex = [(k, r) for k, r in raw_items if k not in ("name", "description")]
        data = {
            "name": vals["name"],
            "title": title,
            "description": vals["description"],
            "extra_frontmatter": ex,
            **secs,
        }
    out = _walk_guard(data, root, home)
    if out.get("name") and not SKILL_NAME_RE.match(str(out["name"])):
        raise ValueError(f"invalid skill name: {out['name']}")
    for k in _DIMS:
        its = out.get(k)
        if not isinstance(its, list) or not any(
            (isinstance(x, str) and x.strip()) or (isinstance(x, dict) and any(str(v).strip() for v in x.values()))
            for x in its
        ):
            raise ValueError(f"payload missing non-empty dimension: {k}")
    return out  # type: ignore[return-value]


def _fmt_item(sec: str, item: object, step_num: int = 1) -> str:
    if isinstance(item, str):
        b = item.strip()
        return (
            f"{step_num}. " + re.sub(r"^\d+\.\s*|^[-*]\s*", "", b)
            if sec == "workflows"
            else (b if b.startswith(("- ", "* ")) else f"- {b}")
        )
    d = item if isinstance(item, dict) else {"text": str(item)}
    vals = {k: _b(d.get(k) or _DEF.get(k, ""), 160) for k in _FIELDS[sec]}
    ev = f" *(evidence: {', '.join(d['evidence'][:3])})*" if d.get("evidence") else ""
    return _TPL[sec].format(n=step_num, ev=ev, **vals)


def merge_skill_markdown(
    existing: str | None, skill_name: str, distilled: dict, *, replace_description: bool = False
) -> str:
    def merge_sec(sec: str, raw: str, cands: list) -> str:
        lines = raw.splitlines(keepends=True)
        items, end_i = _scan_sec(lines)
        stems, step_n, added = (
            {_stem(it) for it in items},
            max((int(m.group(1)) for it in items if (m := re.match(r"^(\d+)\.\s+", it))), default=0),
            [],
        )
        for cand in cands:
            if (
                len(items) + len(added) < MAX_ITEMS_PER_SECTION
                and (st := _stem(ln_s := _fmt_item(sec, cand, step_n + 1))) not in stems
            ):
                stems.add(st), added.append(ln_s + "\n")
                step_n += 1
        if not added:
            return raw
        idx = (1 + int(len(lines) > 1 and not lines[1].strip())) if not items else end_i
        head, tail = lines[:idx], lines[idx:]
        head and not head[-1].endswith("\n") and head.__setitem__(-1, head[-1] + "\n")
        return "".join([*head, *added, *tail])

    desc = _b(distilled.get("description") or f"Distilled workflow and rules for {skill_name}.", 260)
    title = _b(distilled.get("title") or " ".join(w.capitalize() for w in skill_name.split("-")), 80)
    if existing is None:
        ex = "".join(r if r.endswith("\n") else r + "\n" for _, r in (distilled.get("extra_frontmatter") or ()))
        h1 = f"---\nname: {skill_name}\ndescription: >-\n  {desc}\n{ex}---\n\n"
        rendered, seen, fm_out = [h1 + f"# {title}\n\n> Distilled via `/spec learn`.\n"], set(), ""
        tail = f"\n{PRESERVE_START}\n<!-- Add notes below; preserved verbatim. -->\n{PRESERVE_END}\n"
    else:
        vals, fm_raw, body = _split_fm(existing)
        cur_d = vals.get("description", "").strip()
        keep_d, norm_ex = bool(cur_d) and not (replace_description and desc), existing.replace("\r\n", "\n")
        if fm_raw and vals.get("name") == skill_name and keep_d:
            fm_out = norm_ex[: len(norm_ex) - len(body)]
        else:
            ex = "".join(r if r.endswith("\n") else r + "\n" for k, r in fm_raw if k not in ("name", "description"))
            fm_out = f"---\nname: {skill_name}\ndescription: >-\n  {cur_d if keep_d else desc}\n{ex}---\n" + (
                "" if body.startswith("\n") else "\n"
            )
        seen, rendered, tail = set(), [], ""
        for kind, sec, raw in _split_blocks(body):
            rendered.append(merge_sec(sec, raw, list(distilled.get(sec) or ())) if kind == "managed" and sec else raw)
            kind == "managed" and sec and seen.add(sec)
    for k, pfx, sfx, _ in SECTIONS:
        if k not in seen:
            rows = [_fmt_item(k, it, i + 1) for i, it in enumerate((distilled.get(k) or ())[:MAX_ITEMS_PER_SECTION])]
            rendered and not rendered[-1].endswith("\n") and rendered.__setitem__(-1, rendered[-1] + "\n")
            rendered.append(f"\n{pfx}{sfx}\n\n" + "\n".join(rows) + "\n")
    return fm_out + "".join(rendered) + tail


def apply_skill(
    root: Path,
    *,
    skill_name: str = "",
    topic: str = "",
    from_path: Path | None = None,
    home: Path | None = None,
    session_dirs: list[Path] | None = None,
    include_host_sessions: bool = True,
    max_commits: int = 200,
    max_sessions: int = 30,
    dry_run: bool = False,
    replace_description: bool = False,
) -> dict:
    wroot, warnings = gitx.toplevel(root) or root.resolve(), []
    if from_path is not None:
        if from_path.is_symlink() or not from_path.is_file():
            raise ValueError(f"invalid or symlinked --from path: {from_path}")
        raw_t = from_path.read_text(encoding="utf-8")
        dist = parse_skill_payload(
            raw_t,
            is_json=(from_path.suffix.lower() == ".json" or raw_t.lstrip().startswith("{")),
            root=wroot,
            home=home,
        )
    else:
        kw = {"topic": topic, "skill": skill_name, "home": home, "session_dirs": session_dirs}
        dos = build_dossier(
            wroot, include_host_sessions=include_host_sessions, max_commits=max_commits, max_sessions=max_sessions, **kw
        )
        warnings.extend(dos.get("warnings") or ()), (dist := synthesize_skill(dos, skill_name=skill_name))
    rname = skill_name or str(dist.get("name") or _slug(f"{wroot.name}-workflow"))
    if not SKILL_NAME_RE.match(rname):
        raise ValueError(f"invalid skill name: {rname}")
    p = wroot
    for part in (".spec", "skills", rname, "SKILL.md"):
        if (p := p / part).is_symlink():
            raise ValueError(f"refusing symlink path: {p}")
    if p.exists() and not p.is_file():
        raise ValueError(f"target is not a regular file: {p}")
    existing = p.read_text(encoding="utf-8") if p.is_file() else None
    merged = merge_skill_markdown(existing, rname, dist, replace_description=replace_description)
    _walk_guard(merged, redact=False)
    st = "created" if existing is None else ("unchanged" if merged == existing else "updated")
    not dry_run and merged != existing and ledger.atomic_write_text(p, merged)
    res = {"skill": rname, "skill_name": rname, "path": f".spec/skills/{rname}/SKILL.md", "status": st}
    return {**res, "dry_run": dry_run, "changed": merged != existing, "ready": True, "warnings": warnings}


def list_skills(root: Path) -> dict:
    wroot, skills, warnings = gitx.toplevel(root) or root.resolve(), [], []
    sdir = wroot / ".spec" / "skills"
    if (wroot / ".spec").is_symlink() or sdir.is_symlink():
        return {"repo": wroot.name, "skills": [], "count": 0, "warnings": ["skipped symlink"], "ready": True}
    for d in sorted(sdir.iterdir()) if sdir.is_dir() else ():
        if d.is_symlink() or not d.is_dir():
            d.is_symlink() and warnings.append(f"skipped symlinked skill dir: {d.name}")
        elif (md := d / "SKILL.md").is_file() and not md.is_symlink():
            vals, _, _ = _split_fm(md.read_text(encoding="utf-8", errors="replace"))
            skills.append(
                {"name": d.name, "path": f".spec/skills/{d.name}/SKILL.md", "description": vals.get("description", "")}
            )
    return {"repo": wroot.name, "skills": skills, "count": len(skills), "warnings": warnings, "ready": True}


def validate_skills(root: Path, *, skill_name: str = "") -> dict:
    wroot, in_git = gitx.toplevel(root) or root.resolve(), gitx.toplevel(root) is not None
    errors, warnings, checked = [], ([] if in_git else ["not a Git checkout; skipped git check-ignore"]), []
    sdir = wroot / ".spec" / "skills"
    ((wroot / ".spec").is_symlink() or sdir.is_symlink()) and errors.append(".spec/skills must not be a symlink")
    skill_name and not SKILL_NAME_RE.match(skill_name) and errors.append(f"invalid skill name: {skill_name}")
    tgts = (
        [sdir / skill_name]
        if skill_name
        else (sorted(sdir.iterdir()) if sdir.is_dir() and not sdir.is_symlink() else [])
    )
    for d in tgts if not errors or skill_name else ():
        if d.is_symlink() or not d.is_dir() or (md := d / "SKILL.md").is_symlink() or not md.is_file():
            errors.append(f"{d.name}: missing or symlinked SKILL.md")
            continue
        try:
            text = md.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"{d.name}: invalid UTF-8 ({exc})")
            continue
        vals, _, body = _split_fm(text)
        (vals.get("name") != d.name or not vals.get("description", "").strip()) and errors.append(
            f"{d.name}: bad frontmatter"
        )
        present = {sec for kind, sec, _ in _split_blocks(body) if kind == "managed" and sec}
        errors.extend(f"{d.name}: missing section {k}" for k in _DIMS if k not in present)
        (leaks := learn_sources.find_secret_leaks(text)) and errors.append(f"{d.name}: leak ({', '.join(leaks)})")
        cmd = ("check-ignore", "--no-index", "-q", "--", f".spec/skills/{d.name}/SKILL.md")
        in_git and gitx.git(wroot, *cmd, check=False).returncode == 0 and errors.append(f"{d.name}: ignored by git")
        checked.append(d.name)
    not tgts and not skill_name and not errors and warnings.append("no skills found in .spec/skills")
    ok = not errors
    return {
        "passed": ok,
        "valid": ok,
        "checked": len(checked),
        "skills": checked,
        "errors": errors,
        "warnings": warnings,
    }


def run_cli(args: argparse.Namespace) -> dict:
    g = lambda k, d="": getattr(args, k, d)  # noqa: E731
    action, root, skill = g("learn_action") or g("action"), Path(g("root", ".")), g("skill") or ""
    home, sdirs = Path(h) if (h := g("home", None)) else None, [Path(d) for d in (g("session_dir", None) or ())] or None
    kw = {"topic": g("topic") or "", "home": home, "session_dirs": sdirs}
    kw.update(
        include_host_sessions=not bool(g("no_host_sessions", False)),
        max_commits=g("max_commits", 200),
        max_sessions=g("max_sessions", 30),
    )
    if action == "harvest":
        res = build_dossier(root, skill=skill, **kw)
        if out := g("out", None):
            if (op := Path(out)).is_symlink():
                raise ValueError(f"refusing symlink --out path: {op}")
            ledger.atomic_write_text(op, json.dumps(res, indent=2, ensure_ascii=False) + "\n")
            res["out"] = str(op)
        return res
    if action == "apply":
        fp = g("from_source", None) or g("from", None)
        kw.update(dry_run=bool(g("dry_run", False)), replace_description=bool(g("replace_description", False)))
        return apply_skill(root, skill_name=skill, from_path=Path(fp) if fp else None, **kw)
    return (
        list_skills(root)
        if action == "status"
        else (
            validate_skills(root, skill_name=skill)
            if action == "validate"
            else (_ for _ in ()).throw(ValueError(f"unknown action: {action}"))
        )
    )
