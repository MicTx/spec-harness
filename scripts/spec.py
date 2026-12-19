#!/usr/bin/env python3
"""CLI for planning, verifying and delivering Spec packages."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import coordination
import done
import evidence
import gate
import gitx
import local_evidence
import package
import plan
import push
import route


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--root", default=".")
    result.add_argument("--slug")
    result.add_argument("--json", action="store_true", help="emit the full structured result")
    inherited = argparse.ArgumentParser(add_help=False)
    inherited.add_argument("--root", default=argparse.SUPPRESS)
    inherited.add_argument("--slug", default=argparse.SUPPRESS)
    inherited.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    cmds = result.add_subparsers(dest="command", required=True)
    names = (
        "next status list diff done push plan-go plan-lint quick "
        "plan-amend claim report verify decide unblock check review purge doctor learn"
    )
    subs = {n: cmds.add_parser(n, parents=[inherited]) for n in names.split()}
    for cmd in ("claim", "report"):
        subs[cmd].add_argument("task_id", nargs="?" if cmd == "claim" else None)
        subs[cmd].add_argument("--ttl", type=int, default=1800)
        subs[cmd].add_argument("--source")
        subs[cmd].add_argument("--note")
        subs[cmd].add_argument("--worker", required=cmd == "claim")
    subs["claim"].set_defaults(state="running")
    subs["report"].add_argument("--state", choices=("running", "blocked", "submitted", "released"), required=True)
    subs["report"].add_argument("--token", required=True)
    subs["verify"].add_argument("--token")
    subs["next"].add_argument("--task")
    flags = "plan-lint:static plan-amend:revise verify:all decide:park check:check-only purge:check doctor:fix"
    for pair in flags.split():
        cmd, flag = pair.split(":")
        subs[cmd].add_argument("--" + flag, action="store_true")
    subs["quick"].add_argument("goal")
    subs["quick"].add_argument("--done")
    subs["quick"].add_argument("--path", action="append", required=True)
    subs["quick"].add_argument("--verify", required=True)
    subs["plan-amend"].add_argument("--file", required=True)
    subs["plan-amend"].add_argument("--by", default="")
    subs["verify"].add_argument("tasks", nargs="*")
    subs["verify"].add_argument("--from", dest="from_source")
    subs["decide"].add_argument("text", nargs="?")
    subs["decide"].add_argument("--fork")
    subs["decide"].add_argument("--by", default="V1")
    subs["decide"].add_argument("--resolve", metavar="P_ID")
    subs["decide"].add_argument("--choice", choices=("wait", "resolve", "local-commit"))
    subs["decide"].add_argument("--reversal")
    subs["unblock"].add_argument("task_id")
    subs["unblock"].add_argument("--reason", required=True)
    subs["doctor"].add_argument("--host", action="append", default=[])
    rev = subs["review"]
    mode = rev.add_mutually_exclusive_group(required=True)
    mode.add_argument("--context", action="store_true")
    mode.add_argument("--pass", dest="verdict", action="store_const", const="pass")
    mode.add_argument("--fail", dest="verdict", action="store_const", const="fail")
    rev.add_argument("--by", default="")
    rev.add_argument("summary", nargs="?")
    learn_sub = subs["learn"].add_subparsers(dest="learn_action", required=True)
    l_actions = {n: learn_sub.add_parser(n, parents=[inherited]) for n in ("harvest", "apply", "status", "validate")}
    for name in ("harvest", "apply"):
        l_actions[name].add_argument("--topic", default="")
        l_actions[name].add_argument("--skill", default="")
        l_actions[name].add_argument("--home")
        l_actions[name].add_argument("--session-dir", action="append", default=[])
        l_actions[name].add_argument("--no-host-sessions", action="store_true")
        l_actions[name].add_argument("--max-commits", type=int, default=200)
        l_actions[name].add_argument("--max-sessions", type=int, default=30)
    l_actions["harvest"].add_argument("--out")
    l_actions["apply"].add_argument("--from", dest="from_source")
    l_actions["apply"].add_argument("--dry-run", action="store_true")
    l_actions["apply"].add_argument("--replace-description", action="store_true")
    l_actions["validate"].add_argument("--skill", default="")
    return result


def append_decision(root: Path, slug: str, args: argparse.Namespace) -> dict:
    if args.resolve or args.choice:
        if not args.resolve or not args.choice or args.park or args.fork:
            raise ValueError("use --resolve and --choice together, without --park or --fork")
        return package.resolve_parked(root, slug, args.resolve, args.choice, args.by.strip(), (args.text or "").strip())
    directory, spec, _tasks = package.read_package(root, slug)
    name, prefix = ("Parked", "P") if args.park else ("Decisions", "D")
    existing = package.parse_ledger(spec, name, prefix)
    identifier = f"{prefix}{1 + max((int(item['id'][1:]) for item in existing), default=0)}"
    if args.fork:
        fork = next((item for item in package.parse_forks(spec) if item["id"] == args.fork), None)
        if not fork:
            raise ValueError("unknown fork")
        args.by = fork["id"]
        args.text = f"{fork['text'].split('|', 1)[0].strip()} -> {fork['pick']}"
        args.reversal = args.reversal or fork["reversal"] or "checkpoint revert"
    else:
        args.reversal = args.reversal or "checkpoint revert"
    if not args.text or not args.text.strip():
        raise ValueError("decision text is required unless --fork supplies it")
    if not args.by.startswith(("V", "F", "user ")):
        raise ValueError("decision by must cite V<n>, F<n> or user <reference>")
    line = f"- {identifier} | {args.text} | by: {args.by} | reversal: {args.reversal}"
    if f"## {name}" not in spec:
        spec = spec.rstrip() + f"\n\n## {name}\n"
    spec = spec.replace(f"## {name}\n", f"## {name}\n{line}\n", 1)
    (directory / "spec.md").write_text(spec, encoding="utf-8")
    if args.park and package.package_baseline(directory):
        package.append_run(directory, dict(kind="park", id=identifier, ts=package.now()))
    return {"id": identifier, "section": name, "by": args.by}


def run_review(root: Path, slug: str, args: argparse.Namespace) -> dict:
    directory, spec, tasks = package.require_execution_started(root, slug)
    records = package.parse_tasks(tasks)
    patterns = tuple(p for t in records for p in t.globs)
    base = str(package.package_baseline(directory).get("head") or "") or gitx.head(root)
    if args.context:
        with gitx.temporary_index(root) as env:
            package.refresh_product_tree(root, env)
            tree = package.owned_product_tree(root, env, patterns, gitx.head(root))
            raw = gitx.git(root, "diff-tree", "-r", "--name-only", "-z", base, tree, env=env, text=False).stdout
            changed = [os.fsdecode(p) for p in raw.split(b"\0") if p and package.product_path(p)]
            stat = gitx.git(root, "diff", "--stat", base, tree, env=env).stdout.strip()[:2000]
            diff = gitx.git(root, "diff", "--no-color", base, tree, env=env).stdout[:6000]
        goal = next((ln[2:].strip() for ln in spec.splitlines() if ln.startswith("- goal:")), "")
        crit = [{"id": k, "text": t, "task": tid} for k, t, tid in package.criteria(spec)]
        return dict(
            slug=slug, goal=goal, criteria=crit, product_tree=tree, changed_files=changed, diff_stat=stat, diff=diff
        )
    by, summary = args.by.strip(), (args.summary or "").strip()
    if not by or not summary:
        raise ValueError("review --pass/--fail requires --by '<reviewer>' and a summary")
    tree = package.candidate_product_tree(root, records)
    row = dict(kind="review", verdict=args.verdict, product_tree=tree, by=by, summary=summary, ts=package.now())
    package.append_run(directory, row)
    return {"slug": slug, **row}


DELIVERY_ERRORS = (OSError, ValueError, KeyError, subprocess.SubprocessError)


def delivery_check(root: Path, slug: str, args: argparse.Namespace, *, recover: bool = False) -> dict:
    probe = args.command == "check" and args.check_only
    try:
        if recover:
            result = done.recover_archive(root, slug)
            if result is None:
                card = route.archived_card(root)
                if card and card.get("archived"):
                    return {**card, "passed": card["state"] == "delivered", "errors": [], "findings": [], "next": card}
                raise ValueError(f"no interrupted archive to resume: {slug}")
        elif probe:
            result = gate.compute(root, slug)
            gate.record(root, slug, result, probe=True)
        else:
            result = done.finish(root, slug)
    except DELIVERY_ERRORS as exc:
        finding = gate.finding("delivery-error", str(exc), action="inspect-delivery")
        result = gate.add(dict(findings=[], parked=[], tree_fp=None), finding)
        if package.package_dir(root, slug).is_dir():
            try:
                gate.record(root, slug, result, probe=probe)
            except DELIVERY_ERRORS:
                pass
    if result.get("archived"):
        return result
    if not result.get("archive"):
        try:
            result["next"] = route.next_card(root, slug)
        except DELIVERY_ERRORS:
            result["next"] = {"state": "check-failed", "next": "Inspect the package error, then run spec.py check."}
        if probe and result["passed"]:
            result["next"]["next"] = "Preflight passed; run spec.py check for final verification."
        for error in result["errors"]:
            print(f"error: {error}", file=sys.stderr)
        return result
    finish = result["finish"]
    if finish in {"merge", "push"}:
        local_archive = result.get("local_archive")
        try:
            result["push"] = push.deliver(root, slug, push_enabled=finish == "push")
            if local_archive and Path(local_archive).is_dir():
                package.append_run(Path(local_archive), {"kind": "handoff", "finish": finish, "ts": package.now()})
        except DELIVERY_ERRORS as exc:
            result["push"] = {"error": str(exc)}
            gate.add(result, gate.finding("handoff-error", str(exc), action="retry-handoff"))
            print("delivery incomplete: retry the authorized handoff with `spec.py push`.", file=sys.stderr)
    result["next"] = route.completion_card(slug, finish, not result["passed"])
    if finish == "commit" and result["requested_finish"] != finish:
        result["next"]["next"] = "Committed locally by decision; no merge or push performed."
    return result


def emit(args: argparse.Namespace, result: dict) -> None:
    if args.json or args.command in ("claim", "report"):
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    for warning in result.get("push", result).get("warnings", []):
        print(warning, file=sys.stderr)
    gaps = result.get("gaps", [])
    for gap in gaps[:4]:
        who = f"[{gap['task']}] " if gap.get("task") else ""
        print(f"{gap['rule']}: {who}{gap['detail']}")
    if len(gaps) > 4:
        print(f"... and {len(gaps) - 4} more gap(s); run with --json.")
    card = result.get("next")
    if args.command == "quick" and result.get("ready"):
        print(f"{result['slug']}: ready\nEdit the scoped files here, then run spec.py check.")
    elif "land_command" in result:
        print(route.render_task_brief(result))
    elif isinstance(card, dict) or result.get("state"):
        data = dict(card if isinstance(card, dict) else result)
        if "worktree" in result:
            data["worktree"] = result["worktree"]
        print(route.render_brief(data, route.BRIEF_BUDGET))
        if isinstance(result.get("packages"), list):
            archived = [entry["slug"] for entry in result["packages"] if entry["archived"]]
            latest = f", latest {archived[-1]}" if archived else ""
            print(f"Packages: {len(result['packages']) - len(archived)} active, {len(archived)} archived{latest}")
    elif "packages" in result:
        for entry in result["packages"]:
            print(f"{entry['slug']}: {entry['tasks']['checked']}/{entry['tasks']['total']} tasks; {entry['branch']}")
        if not result["packages"]:
            print("No packages.")
    elif "section" in result and "id" in result:
        print(f"{result['id']} ({result['section']}, by {result['by']})")
    elif "files" in result and "task_ids" in result:
        files = ", ".join(f"{f['status']} {f['path']}" for f in result["files"][:8]) or "none"
        tids = result["task_ids"]
        print(
            f"{result['slug']}: {len(result['files'])} file(s) ({files}); +{len(tids['added'])}/-{len(tids['removed'])}"
        )
    elif "tracked_before" in result:
        t0, t1 = result["tracked_before"], result["tracked_after"]
        print(f"purge: local={result['local_mode']}, tracked={t0}->{t1}, files={result['files_on_disk']}")
    elif "diff_stat" in result:
        print(f"{result['slug']} review context ({result['product_tree'][:12]}): {result['goal']}")
        print("Changed: " + (", ".join(result["changed_files"]) or "none"))
        for block in (result["diff_stat"], result["diff"]):
            if block:
                print(block)
    elif "verdict" in result:
        print(f"{result['slug']}: review {result['verdict']} ({result['product_tree'][:12]}) by {result['by']}")
    elif args.command == "learn":
        _emit_learn(args, result)
    else:
        status = "ready" if result.get("ready", result.get("passed", True)) else "blocked"
        print(f"{result.get('slug') or args.command}: {status}")


def _emit_learn(args: argparse.Namespace, result: dict) -> None:
    action = getattr(args, "learn_action", "")
    if action == "harvest":
        clusters = result.get("clusters", [])
        names = ", ".join(c.get("skill_name", c.get("id", "")) for c in clusters[:5]) or "none"
        out = f" -> {result['out']}" if result.get("out") else ""
        print(f"learn harvest: {len(clusters)} cluster(s) ({names}), {len(result.get('warnings', []))} warning(s){out}")
    elif action == "apply":
        skill = result.get("skill") or result.get("skill_name") or "skill"
        state = "dry-run" if result.get("dry_run") else result.get("status", "applied")
        print(f"learn apply: {skill} ({state}) -> {result.get('path', '')}")
    elif action == "status":
        skills = result.get("skills", [])
        if not skills:
            print("learn status: no skills in .spec/skills")
        else:
            for item in skills:
                print(f"{item.get('name', '?')}: {item.get('path', '')}")
    elif action == "validate":
        passed = result.get("passed", result.get("valid", True))
        print(f"learn validate: {'passed' if passed else 'blocked'}")
        for err in result.get("errors", []):
            print(f"  - {err}")


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "doctor":
            import doctor

            return doctor.main(
                ["--root", args.root] + (["--fix"] if args.fix else []) + [a for h in args.host for a in ("--host", h)]
            )
        if args.command == "learn":
            import learn

            if getattr(args, "from_source", None) is not None and not hasattr(args, "from"):
                setattr(args, "from", args.from_source)
            if hasattr(args, "learn_action") and not hasattr(args, "action"):
                args.action = args.learn_action
            result = learn.run_cli(args)
            emit(args, result)
            return 0 if result.get("ready", result.get("passed", result.get("valid", True))) else 1
        if args.command in {"purge", "quick"}:
            if (root := gitx.toplevel(Path(args.root))) is None:
                raise ValueError(f"{args.command} requires a Git checkout")
            result = (
                local_evidence.purge(root, dry_run=args.check)
                if args.command == "purge"
                else plan.start_quick(root, args.slug, args.goal, args.done or args.goal, args.path, args.verify)
            )
            emit(args, result)
            return 0 if result.get("ready", True) else 1
        root = package.resolve_root(args.root)
        if args.command in {"plan-go", "verify", "check", "done", "push"} and not getattr(args, "check_only", False):
            for retired in gitx.legacy_git_hooks(root, retire=True):
                print(f"spec: retired a legacy Spec Git hook: {retired}", file=sys.stderr)
            if gitx.legacy_git_hooks(root):
                print("spec: a legacy Spec Git hook could not be retired; run spec.py doctor", file=sys.stderr)
        if args.command in {"list", "status"}:
            inv = package.inventory(root)
            emit(args, {"packages": inv} if args.command == "list" else dict(route.status_card(root), packages=inv))
            return 0
        recover = False
        if args.command == "push":
            try:
                slug = package.resolve_archived_slug(root, args.slug, latest_quick=not args.slug)
            except package.NoArchivedPackage:
                slug = ""
            record = package.read_archived_package(root, slug)[:2] if slug else None
            if record is not None and not args.slug and package.effective_finish(*record)[0] == "worktree":
                slug = ""
            if not slug:
                branch = gitx.branch(root)
                primary = package.primary_root(root) if local_evidence.is_local(root) else root
                if any(not e["archived"] and e["branch"] == branch for e in package.inventory(root)):
                    raise ValueError("no archived package binds the current branch")
                if primary != root and branch in package.archived_branch_index(primary).values():
                    raise ValueError(f"archived package for {branch} exists only in the primary worktree {primary}")
                files = gitx.dirty_paths(root)
                emit(args, dict(state="unpackaged", slug=branch, files=files, next=route.UNPACKAGED_NEXT))
                return 0
        elif args.command == "next":
            if args.task:
                result = route.task_brief(root, package.resolve_slug(root, args.slug), args.task)
            else:
                try:
                    result = route.next_card(root, package.resolve_slug(root, args.slug))
                except ValueError:
                    if args.slug is not None or (result := route.archived_card(root)) is None:
                        raise
            emit(args, result)
            return 0
        else:
            try:
                slug = package.resolve_slug(root, args.slug, allow_unbound=args.command in {"plan-lint", "plan-go"})
            except ValueError as exc:
                if (
                    args.command != "done" and (args.command != "check" or args.check_only)
                ) or "multiple active packages" in str(exc):
                    raise
                slug, recover = package.resolve_archived_slug(root, args.slug), True
        if args.command == "diff":
            result = package.revision_summary(root, slug)
        elif args.command == "plan-lint":
            result = plan.lint(root, slug, static=args.static)
        elif args.command == "plan-go":
            result = plan.go(root, slug)
            result["next"] = route.next_card(Path(result["worktree"]) if result.get("worktree") else root, slug)
        elif args.command == "plan-amend":
            amendment = Path(args.file) if Path(args.file).is_absolute() else root / args.file
            result = plan.amend(root, slug, amendment.read_text(encoding="utf-8"), revise=args.revise, by=args.by)
        elif args.command in ("claim", "report"):
            result = coordination.update(root, slug, args)
        elif args.command == "verify":
            result = evidence.run_tasks(
                root, slug, None if args.all else args.tasks, from_source=args.from_source, token=args.token
            )
        elif args.command == "unblock":
            result = evidence.unblock_task(root, slug, args.task_id, args.reason)
        elif args.command == "decide":
            result = append_decision(root, slug, args)
        elif args.command in {"check", "done"}:
            result = delivery_check(root, slug, args, recover=recover)
        elif args.command == "review":
            result = run_review(root, slug, args)
        elif args.command == "push":
            archived, spec, _ = package.read_archived_package(root, slug)
            finish, _ = package.effective_finish(archived, spec)
            merge_pending = finish == "merge" and not package.handoff_completed(archived, "merge")
            local_mode = local_evidence.is_local(root)
            handoff_dir = package.primary_root(root) / ".spec" / "specs" / "archive" / slug if local_mode else archived
            result = push.deliver(root, slug, push_enabled=not merge_pending)
            finish_mode = "merge" if merge_pending else "push"
            if local_mode and handoff_dir.is_dir():
                package.append_run(handoff_dir, {"kind": "handoff", "finish": finish_mode, "ts": package.now()})
            result["next"] = route.completion_card(slug, finish_mode)
        emit(args, result)
        if args.command == "check" and args.check_only:
            return int(not result.get("passed"))
        return int(not result.get("ready", result.get("passed", True)))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
