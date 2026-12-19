"""归档命令入口。默认仅输出统计与诊断，不打印对话正文。"""

import argparse
from collections import Counter, defaultdict
import json
import os
import plistlib
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import codex
import current
import dsh
import history
import store
import views
from model import Archive, Gap, digest, encode
from store import local, publish, readfile, require

STATUS = ("ok", "agent_check", "agent_repair", "failed")
HOSTS = ("codex", "agy", "antigravity", "dsh")


def source(host):
    if host == "codex":
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    if host == "dsh":
        return Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh").resolve()
    return (
        Path.home()
        / ".gemini"
        / ("antigravity" if host == "antigravity" else "antigravity-cli")
    ).resolve()


def version(host):
    if host == "antigravity":
        try:
            with Path("/Applications/Antigravity.app/Contents/Info.plist").open(
                "rb"
            ) as f:
                return plistlib.load(f).get("CFBundleShortVersionString")
        except (OSError, ValueError, plistlib.InvalidFileException):
            return None
    try:
        val = (
            subprocess.run(
                [host, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
            .stdout.strip()
            .split()[-1]
        )
        return val if re.fullmatch(r"[0-9][a-zA-Z0-9.+-]{0,64}", val) else None
    except (OSError, IndexError, subprocess.SubprocessError):
        return None


def sources(host):
    base = source(host)
    roots = (
        [base / "sessions", base / "archived_sessions"]
        if host == "codex"
        else [base / ("sessions" if host == "dsh" else "conversations")]
    )
    if not any(p.is_dir() for p in roots):
        raise FileNotFoundError()
    result = dsh.Catalog() if host == "dsh" else {}
    for root in roots:
        local(root)
        if not root.exists():
            continue
        for d, dirs, files in os.walk(root, onerror=raise_error):
            if host == "dsh":
                result.source_files += sum(bool(dsh.NAME.fullmatch(n)) for n in files)
                path = dsh.select(d, files)
                if path:
                    sid = path.parent.name
                    require(
                        store.SAFE.fullmatch(sid) and sid not in result,
                        "duplicate_or_unsafe_id",
                    )
                    result[sid] = local(path)
                continue
            for name in files:
                if host == "codex":
                    if not name.startswith("rollout-"):
                        continue
                    _, sid = history.identity(name)
                else:
                    if not name.endswith(".db"):
                        continue
                    sid = name[:-3]
                require(
                    store.SAFE.fullmatch(sid) and sid not in result,
                    "duplicate_or_unsafe_id",
                )
                result[sid] = local(Path(d) / name)
    return history.Catalog(base, result, stamp) if host == "codex" else result


def raise_error(error):
    raise error


def stamp(p):
    files = [p]
    if p.suffix == ".db":
        files.extend([Path(str(p) + s) for s in ["-wal", "-journal"]])
    return [
        (s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if local(f).exists() and (s := f.stat())
        else None
        for f in files
    ]


def reference(meta):
    return dict(
        session=meta["session"],
        snapshot=digest(encode(meta)),
        end_ordinal=meta.get("end_ordinal"),
        end_byte=meta.get("end_byte"),
    )


def build(host, sid, paths, ver, attachments=(), root=None):
    files = {}
    parts = []
    ref = None
    archived = []
    if host == "codex":
        chain = paths.chain(sid, archived if root else None)
        if archived:
            for meta in store.archived_prefix(root, *archived):
                require(
                    meta.get("thread_source") != "guardian_review"
                    and meta["session"] not in paths.guardians,
                    "guardian_history_dependency",
                )
                a = Archive(host, meta["session"], ver)
                a.meta = meta
                parts.append((a, None))
                ref = reference(meta)
        for key, _, _ in chain:
            files[paths.parts[key]] = paths.signatures[key]
        chunks = codex.chunks(paths, chain, ver)
    else:
        path = paths[sid]
        files[path] = stamp(path)
        a = Archive(host, sid, ver)

        def sidecar(file):
            file = local(file)
            require(file.is_file(), "missing_sidecar")
            files.setdefault(file, stamp(file))
            return readfile(file)

        if host == "dsh":
            dsh.load(a, path, source(host), sidecar)
        else:
            import agy

            agy.load(a, path, sidecar)
        chunks = [a]

    def stable():
        if host == "dsh":
            require(
                dsh.select(path.parent, os.listdir(path.parent)) == path,
                "source_changed",
            )
        if host == "codex":
            paths.recheck_head(sid)
        for file, signature in files.items():
            require(stamp(file) == signature, "source_changed")

    pending = list(attachments)
    for a in chunks:
        for arg in pending.copy():
            loc, sep, name = arg.partition("=")
            require(
                sep and loc.isdecimal() and Path(name).is_absolute(),
                "invalid_attachment_spec",
            )
            rows = [r for r in a.streams["dialogue"] if r["location"] == int(loc)]
            if not rows:
                continue
            require(len(rows) == 1, "unknown_attachment_location")
            file = local(Path(name))
            files[file] = stamp(file)
            a.pos = int(loc)
            block = a.media(
                readfile(file), "application/octet-stream", file.name, rows[0]["role"]
            )
            block["evidence"] = "explicit_copy"
            rows[0]["blocks"].append(block)
            a.issue("external_copy_not_historically_verified", 1)
            pending.remove(arg)
        if ref:
            a.meta["history_ref"] = ref
        a.finish()
        streams = store.pack(a)
        ref = reference(a.meta)
        parts.append((a, streams))
        a.streams.clear()
        a.mirrors.clear()
    require(not pending, "unknown_attachment_location")
    stable()
    return parts, stable


def error(e):
    if isinstance(e, Gap):
        return str(e), 2
    if isinstance(e, (OSError, subprocess.SubprocessError)):
        return type(e).__name__, 3
    return "malformed_" + type(e).__name__, 2


def aggregate_coverage(chain):
    counts = defaultdict(Counter)
    for part in chain:
        for k, v in part["coverage"].items():
            counts[k].update(v)
    return dict(counts)


def sum_counts(issues):
    counts = Counter()
    for i in issues:
        if not i["level"]:
            counts[i["issue"]] += i["occurrences"]
    return counts


def triage(rows):
    """技术提醒按原因和版本归并，提取异常保留可重试的会话位置。"""
    groups = defaultdict(set)
    for row in rows:
        sid = row["session"]
        if "error" in row:
            groups[row["exit_code"], row["error"], None].add(sid)
        for i in row.get("issues", []):
            groups[i["level"], i["issue"], i.get("version")].add(sid)
    return [
        dict(
            action="agent_check" if level == 1 else "agent_repair",
            issue=code,
            version=version,
            count=len(ids),
            sample=min(ids),
        )
        for (level, code, version), ids in sorted(
            groups.items(), key=lambda x: (-x[0][0], x[0][1], str(x[0][2]))
        )
    ]


def summary(m, chain):
    counts = Counter()
    issues = []
    edges = defaultdict(lambda: [0, 0, None])
    for part in chain:
        for key, requests, results, location in part.get("tool_edges", []):
            edge = edges[key]
            edge[0] += requests
            edge[1] += results
            edge[2] = edge[2] or location
        counts.update({k: v["count"] for k, v in part["streams"].items()})
        for issue in part["issues"]:
            item = dict(issue)
            # 旧清单仍保留当时的诊断，读取时按现行规则区分观察与缺口。
            if item["issue"] in {
                "unverified_source_version",
                "unverified_host_version",
                "source_version_unavailable",
                "snapshot_only_content",
            }:
                item["level"] = 0
            issues.append(item)
    aborted = {
        (key, loc) for part in chain for key, loc in part.get("interrupted_calls", [])
    }
    gaps = []
    # 按完整逻辑会话配对。解析存在缺口时，不能断言源中没有返回。
    can_classify_missing = m["harness"] == "codex" and not any(
        i["level"] >= 2 for i in issues
    )
    for key, (req, res, loc) in edges.items():
        if (req, res) == (1, 0) and (key, loc) in aborted:
            issues.append(
                dict(issue="interrupted_tool", level=0, location=loc, occurrences=1)
            )
        elif (req, res) == (1, 0) and can_classify_missing:
            issues.append(
                dict(
                    issue="source_missing_tool_output",
                    level=0,
                    location=loc,
                    occurrences=1,
                )
            )
        elif (req, res) != (1, 1):
            gaps.append(loc)
    if gaps:
        issues.append(
            dict(
                issue="unpaired_tool",
                level=2,
                location=min(gaps),
                occurrences=len(gaps),
            )
        )
    if not counts["dialogue"] and not any(
        i["issue"] in ("no_dialogue", "tools_only_session", "empty_session")
        for i in issues
    ):
        issues.append(dict(issue="no_dialogue", level=2, occurrences=1))
    return dict(
        parts=len(chain),
        exit_code=max((i["level"] for i in issues), default=0),
        issues=[i for i in issues if i["level"]],
        observations=dict(sum_counts(issues)),
        history_ref=m.get("history_ref"),
        session=m["session"],
        counts=dict(counts),
        attachments=sum(len(part["attachments"]) for part in chain),
        snapshot=digest(encode(m)),
    )


def plan_root(path):
    root = local(path)
    for host in HOSTS:
        s = source(host)
        require(not root.is_relative_to(s) and not s.is_relative_to(root), "overlap")
    return root


def run(args):
    cmd = args.command
    if cmd == "write":
        root = plan_root(local(args.plan).parent.parent)
    elif cmd in ("read", "verify"):
        root = views.canonical(args.manifest).parents[4]
    elif cmd in ("rebuild-views", "plan"):
        root = plan_root(args.root)
    else:
        return execute(args)
    if cmd == "plan" and not root.exists():
        return execute(args)
    with current.locked(root, exclusive=cmd in ("write", "rebuild-views")):
        return execute(args)


def execute(args):
    cmd = args.command
    if cmd == "rebuild-views":
        return views.rebuild(plan_root(args.root))
    if cmd in ("verify", "read"):
        only = (
            None
            if cmd == "verify"
            else (["dialogue", "tools"] if args.include_tools else ["dialogue"])
        )
        if cmd == "read" and args.include_context:
            only.append("context")
        manifest = views.canonical(args.manifest)
        root, chain, rows = store.resolve(
            manifest, only, cmd == "read" and args.current_only
        )
        m = chain[-1]
        if cmd == "read":
            if args.location is not None:
                rows = [r for r in rows if r["location"] == args.location]
            if args.export_dir:
                require(args.location is None, "export_full_session_only")
                dest = plan_root(args.export_dir)
                require(not dest.is_relative_to(root), "overlap")
                store.export(root, chain, rows, dest)
            else:
                paths = store.attachment_paths(root, chain, manifest.parent)
                if args.manifest.parent.name == "current":
                    for entries in paths.values():
                        for i, path in enumerate(entries):
                            if path.parent == manifest.parent / "files":
                                entries[i] = (
                                    manifest.parent.parent
                                    / "current"
                                    / "files"
                                    / path.name
                                )
                sys.stdout.write("".join(store.render(rows, paths)))
        elif args.compare_source:
            h = m["harness"]
            sid = m["session"]
            src = sources(h)
            require(sid in src, "missing_source")
            parts, _ = build(h, sid, src, m.get("host_version"), args.attach)
            a = parts[-1][0]
            require(a.meta == m, "source_or_adapter_changed")
        return dict(
            summary(m, chain),
            integrity_verified=cmd == "verify",
            retain_source=True,
            source_compared=cmd == "verify" and args.compare_source,
        )

    if cmd == "write":
        p = local(args.plan)
        data = readfile(p)
        require(
            p.name == digest(data) + ".json" and p.parent.name == "plans",
            "invalid_plan",
        )
        plan = json.loads(data)
        host = plan["harness"]
        expected = plan["items"]
        require(host in HOSTS and expected, "invalid_scope")
        root = plan_root(p.parent.parent)
        require(
            str(root) == plan["root"] and str(source(host)) == plan["source"],
            "plan_moved",
        )
    else:
        host = args.harness
        root = plan_root(args.root)
    paths = sources(host)
    ver = plan.get("host_version") if cmd == "write" else version(host)
    guardians = paths.guardians if host == "codex" else set()
    if cmd == "scan":
        rows = [
            dict(
                session=sid,
                bytes=p.stat().st_size,
                format=p.suffix,
                readable=os.access(p, os.R_OK),
            )
            for sid, p in sorted(paths.items())
            if sid not in guardians
        ]
        return dict(
            harness=host,
            host_version=ver,
            count=len(rows),
            excluded_guardian=len(guardians),
            source_files=len(paths.parts)
            if host == "codex"
            else getattr(paths, "source_files", len(rows)),
            sessions=rows,
            exit_code=0 if rows or guardians else 1,
        )
    ids = (
        list(expected)
        if cmd == "write"
        else sorted(paths if args.all else set(args.session))
    )
    require(ids and all(store.SAFE.fullmatch(sid) for sid in ids), "invalid_scope")
    require(not args.attach or len(ids) == 1, "attach_single_session")
    items = {}
    results = []
    seen = set()
    snapshots = set()
    updated = {}
    for sid in ids:
        created = []
        a = streams = None
        row = {"session": sid}
        try:
            require(sid in paths, "missing_source")
            if sid in guardians:
                require(cmd == "plan", "stale_plan")
                results.append(
                    dict(
                        session=sid,
                        excluded="guardian_review",
                        retain_source=True,
                        exit_code=0,
                    )
                )
                continue
            path = paths[sid]
            parts, stable = build(host, sid, paths, ver, args.attach, root)
            chain = [part.meta for part, _ in parts]
            if chain[-1].get("empty_steps") and not any(
                i["level"] >= 2 for i in chain[-1]["issues"]
            ):
                require(cmd == "plan", "stale_plan")
                results.append(
                    dict(
                        session=sid,
                        excluded="empty_session",
                        retain_source=True,
                        exit_code=0,
                    )
                )
                continue
            row.update(summary(chain[-1], chain))
            if parts[0][1] is None:
                row["issues"].append(
                    dict(issue="using_archived_history", level=1, occurrences=1)
                )
                row["exit_code"] = max(row["exit_code"], 1)
            row.update(
                source_bytes=path.stat().st_size,
                coverage=aggregate_coverage(chain),
                source_version=chain[-1].get(
                    "cli_version", chain[-1].get("source_version")
                ),
                attachment_positions=[
                    r["location"] for m in chain for r in m["attachments"]
                ],
            )
            if cmd == "write":
                require(expected[sid] == row["snapshot"], "stale_plan")
                owner = root / "sessions" / host / sid
                previous = current.previous(owner, chain, row["exit_code"])
            size = reused = added = 0
            for a, streams in parts:
                snap = digest(encode(a.meta))
                dest = root / "sessions" / host / a.meta["session"] / snap
                if streams is None:
                    store.open_archive(dest / "manifest.json")
                    continue
                if dest.exists():
                    store.open_archive(dest / "manifest.json")
                elif snap not in snapshots:
                    size += sum(map(len, streams.values())) + len(encode(a.meta))
                snapshots.add(snap)
                for key, raw in a.assets.items():
                    if key in seen or store.blob(root, key, raw).exists():
                        reused += len(raw)
                    else:
                        size += len(raw)
                    seen.add(key)
                if cmd == "write":
                    manifest, n = store.commit(root, a, streams, stable)
                    if n:
                        created.append((manifest.parent, a.meta))
                    added += n
            row.update(estimated_bytes=size, reused_bytes=reused)
            if cmd == "write":
                _, verified, _ = store.resolve(manifest)
                row.update(views.materialize(root, verified, stable))
                created.clear()
                row.update(
                    manifest=str(owner / "current" / "manifest.json"),
                    added_bytes=added,
                    reclaimed_bytes=0,
                )
                if len(chain) == 1:
                    row["net_if_source_removed"] = row["source_bytes"] - added
                if previous:
                    views.retire_links(root, owner, previous, chain[-1])
                    active = {
                        owner / digest(encode(m)) for m in chain if m["session"] == sid
                    }
                    if previous.keys() - active:
                        updated[owner] = row
            del parts
            items[sid] = row["snapshot"]
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as e:
            reason, level = error(e)
            row.update(error=reason, exit_code=level)
            # 未切换入口时只撤销本次新建的段，不能误删复用的段。
            for path, meta in reversed(created):
                try:
                    current.remove_part(path, meta)
                except (OSError, ValueError):
                    row["cleanup_pending"] = True
                    break
            if reason == "identity_or_header_mismatch":
                row["location"] = 1
        row["retain_source"] = True
        row["retry"] = f"kairos-archive plan --harness {host} --session {sid}"
        results.append(row)
    reclaimed = 0
    if updated:
        try:
            freed = current.collect(root, updated)
            reclaimed = sum(freed.values())
            for owner, row in updated.items():
                row["reclaimed_bytes"] = freed.get(owner, 0)
                if "net_if_source_removed" in row:
                    row["net_if_source_removed"] += row["reclaimed_bytes"]
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            for row in updated.values():
                row["issues"].append(
                    dict(
                        issue="cleanup_pending",
                        level=1,
                        occurrences=1,
                        reason=error(e)[0],
                    )
                )
                row["exit_code"] = max(row["exit_code"], 1)
    result = dict(
        harness=host,
        host_version=ver,
        exit_code=max(r["exit_code"] for r in results),
        sessions=[
            r
            for r in results
            if not r.get("excluded") or not getattr(args, "all", False)
        ],
        excluded_guardian=sum(r.get("excluded") == "guardian_review" for r in results),
        excluded_empty=sum(r.get("excluded") == "empty_session" for r in results),
        agent_tasks=triage(results),
        totals=dict(
            Counter(
                "excluded"
                if r.get("excluded") and not r["exit_code"]
                else STATUS[r["exit_code"]]
                for r in results
            )
        ),
        created_at=int(time.time()),
    )
    if cmd == "plan" and items:
        data = encode(
            dict(
                harness=host,
                host_version=ver,
                items=items,
                root=str(root),
                source=str(source(host)),
            )
        )
        path = root / "plans" / (digest(data) + ".json")
        publish(path, data)
        result["plan"] = str(path)
    if cmd == "write":
        result["reclaimed_bytes"] = reclaimed
        path = root / "reports" / (uuid4().hex + ".json")
        result["report"] = str(path)
        publish(path, encode(result))
    return result


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser(prog="kairos-archive", description=__doc__)
    subs = cli.add_subparsers(dest="command", required=True)
    for name in ("scan", "plan"):
        sub = subs.add_parser(name)
        sub.add_argument("--harness", choices=HOSTS, required=True)
        sub.add_argument("--root", type=Path, default=Path.home() / ".kairos/archive")
    select = sub.add_mutually_exclusive_group(required=True)
    select.add_argument("--session", action="append")
    select.add_argument("--all", action="store_true")
    rebuild = subs.add_parser("rebuild-views", help="校验档案并重建项目和附件链接")
    rebuild.add_argument("--root", type=Path, default=Path.home() / ".kairos/archive")
    write = subs.add_parser("write")
    write.add_argument("--plan", required=True, type=Path)
    for parser in [sub, write]:
        parser.add_argument(
            "--attach", action="append", default=[], metavar="位置=绝对路径"
        )
    for name in ("verify", "read"):
        sub = subs.add_parser(name)
        sub.add_argument("--manifest", type=Path, required=True)
        if name == "verify":
            sub.add_argument("--compare-source", action="store_true")
            sub.add_argument(
                "--attach", action="append", default=[], metavar="位置=绝对路径"
            )
        else:
            sub.add_argument(
                "--current-only", action="store_true", help="只读当前会话自身的记录"
            )
            sub.add_argument(
                "--include-context",
                action="store_true",
                help="补读压缩快照独有内容和环境上下文",
            )
            sub.add_argument("--include-tools", action="store_true")
            sub.add_argument("--location", type=int)
            sub.add_argument("--export-dir", type=Path)
    args = cli.parse_args()
    try:
        result = run(args)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as e:
        code, level = error(e)
        result = dict(exit_code=level, error=code, retain_source=True)
    level = result["exit_code"]
    result["status"] = STATUS[level]
    print(
        json.dumps(result, ensure_ascii=False),
        file=sys.stderr if args.command == "read" else sys.stdout,
    )
    return level
