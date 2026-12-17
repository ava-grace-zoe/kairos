"""按本机 agy 1.5.32 的 Protocol Buffers（二进制消息格式）字段读取。"""

import base64
import hashlib
import json
import shutil
import sqlite3
import tempfile
from urllib.parse import unquote, urlsplit
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from model import Gap
from store import local, require


def varint(b, i):
    n = 0
    for shift in range(0, 70, 7):
        x = b[i]
        i += 1
        n |= (x & 127) << shift
        if x < 128:
            return n, i
    raise Gap("invalid_varint")


def fields(b):
    if not isinstance(b, bytes):
        raise Gap("wrong_wire_type")
    out = defaultdict(list)
    i = 0
    while i < len(b):
        tag, i = varint(b, i)
        k, w = tag >> 3, tag & 7
        require(k > 0, "invalid_field")
        if w == 0:
            v, i = varint(b, i)
        else:
            if w == 2:
                n, i = varint(b, i)
            elif w in (1, 5):
                n = 8 if w == 1 else 4
            else:
                raise Gap("unknown_wire_type")
            require(i + n <= len(b), "short_payload")
            v = b[i : i + n]
            i += n
        out[k].append(v)
    return out


def one(obj, k, default=b""):
    values = obj.get(k, [])
    require(len(values) <= 1, "unexpected_repeated_field")
    return values[0] if values else default


def text(obj, k):
    return one(obj, k).decode()


def referenced_path(uri):
    u = urlsplit(uri)
    require(
        u.scheme in ("", "file") and not u.netloc and not u.query and not u.fragment,
        "external_reference",
    )
    return local(Path(unquote(u.path) if u.scheme else uri))


def media(a, data, role):
    d = fields(data)
    raw = one(d, 2)
    if raw:
        return a.media(raw, text(d, 1), text(d, 4) or None, role)
    require(role == "user" and text(d, 5), "missing_upload")
    p = referenced_path(text(d, 5))
    require(p.parent == a.brain / ".user_uploaded", "unsafe_upload")
    ref = a.media(a.sidecar(p), text(d, 1), text(d, 4) or p.name, role)
    ref["evidence"] = "session_upload"
    return ref


def call(a, obj):
    if set(obj) - {1, 2, 3, 4, 5, 6, 7, 8, 9}:
        raise Gap("unsupported_call_fields")
    a.tool(
        "request",
        text(obj, 1),
        name=text(obj, 2),
        arguments=text(obj, 3),
        original=text(obj, 8),
        invalid=text(obj, 4),
        error=text(obj, 5),
    )


def step(a, typ, status, payload):
    s = fields(payload)
    tag = {14: 19, 15: 20, 132: 140, 17: 24, 23: 30, 101: 114}.get(typ)
    require(tag and one(s, 1, 0) == typ and one(s, 4, 0) == status, "unknown_step")
    if status == 5 and tag and set(s) <= {1, 4, 5, tag}:
        a.issue("cleared_step", 1)
        return "omit.cleared"
    require(tag in s, "missing_payload")
    meta = fields(one(s, 5))
    if 1 in meta:
        t = fields(one(meta, 1))
        a.time = datetime.fromtimestamp(one(t, 1, 0), timezone.utc).isoformat()
    d = fields(one(s, tag))
    if set(s) - {1, 4, 5, tag, 158, 31, 148, 147, 133}:
        raise Gap("unknown_step_fields")
    if status not in (3, 6, 7):
        a.issue("unknown_step_status")
    if typ == 14:
        require(
            not set(d)
            - {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15, 16, 17, 18, 19},
            "unknown_user_fields",
        )
        if set(d) & {7, 10, 11, 15}:
            a.issue("review_user_context")
        parts = [fields(v) for v in d[3]]
        for v in parts:
            if set(v) - {1}:
                if (
                    set(v) == {2}
                    and text(d, 2)
                    and set(fields(one(v, 2))) in ({1}, {2}, {11}, {27})
                ):
                    a.tool(
                        "scope", None, reference=base64.b64encode(one(v, 2)).decode()
                    )
                    a.issue("scope_reference", 1)
                else:
                    a.unknown(
                        "unresolved_scope_item", base64.b64encode(one(v, 2)).decode()
                    )
        body = text(d, 2) or "".join(text(v, 1) for v in parts) or text(d, 1)
        blocks = [dict(type="text", text=body)] if body else []
        for v in d[9]:
            try:
                blocks.append(media(a, v, "user"))
            except (Gap, UnicodeError) as e:
                a.unknown(
                    str(e) if isinstance(e, Gap) else "invalid_upload",
                    base64.b64encode(v).decode(),
                )
        for v in d[5]:
            img = fields(v)
            blocks.append(
                a.media(
                    base64.b64decode(one(img, 1), validate=True),
                    text(img, 2),
                    None,
                    "user",
                )
            )
        a.message("user", blocks)
    elif typ == 15:
        require(
            not set(d)
            - {1, 2, 3, 4, 5, 6, 7, 8, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20},
            "unknown_response_fields",
        )
        body = text(d, 8) or text(d, 1)
        blocks = [dict(type="text", text=body)] if body else []
        blocks.extend(media(a, v, "assistant") for v in d[20])
        if blocks:
            a.message("assistant", blocks, "intermediate" if d[7] else None)
        for item in d[7]:
            call(a, fields(item))
        if not blocks and not d[7]:
            a.issue("empty_response", 1)
    elif typ == 132:
        require(not set(d) - {1, 2}, "unknown_result_fields")
        request = fields(one(meta, 4))
        r = fields(one(d, 2))
        require(not set(r) - {1, 2, 3, 4, 5, 6, 7}, "unknown_result_payload")
        val = text(r, 1)
        if not val and 3 in r:
            val = text(fields(one(r, 3)), 2)
        images = []
        for v in r[4]:
            if one(fields(v), 2):
                images.append(media(a, v, "tool"))
            elif text(fields(v), 5):
                images.append(
                    dict(
                        mime=text(fields(v), 1),
                        reference=text(fields(v), 5),
                        omitted="process_media",
                    )
                )
                a.issue("tool_media_reference", 0)
            else:
                a.issue("missing_tool_media")
        full = None
        if 7 in r:
            try:
                p = referenced_path(text(r, 7))
                require(
                    p
                    == a.brain
                    / ".system_generated"
                    / "steps"
                    / str(a.pos)
                    / "output.txt",
                    "unsafe_tool_output",
                )
                full = a.sidecar(p).decode()
            except (Gap, UnicodeError) as e:
                a.issue(str(e) if isinstance(e, Gap) else "unreadable_tool_output")
        a.tool(
            "output",
            text(request, 1),
            name=text(request, 2),
            output=val,
            status=status,
            media=images,
            full_output_uri=text(r, 7),
            full_output=full,
        )
        if not val and not r[4] and not full:
            a.issue("missing_output", 1)

    elif typ == 17:
        error = fields(one(d, 3))
        a.tool(
            "error",
            None,
            error=text(error, 1) or text(error, 2),
            details=text(error, 3),
            status=status,
        )
    elif typ == 101:
        agent = fields(one(d, 4))
        if agent and not one(agent, 11, 0):
            a.tool("agent_message", None, content=text(agent, 4))
        else:
            return "omit.system"
    else:
        a.issue("review_checkpoint", 1)
        return "omit.checkpoint"
    return "step." + str(typ)


def workspaces(base, sid):
    """只取本宿主自己的本地工作区，不跟随工作区路径。"""
    source = local(base / "conversation_summaries.db")
    if not source.is_file():
        return []
    with tempfile.TemporaryDirectory() as temp:
        snap = Path(temp) / source.name
        for suffix in ("", "-wal"):
            file = local(Path(str(source) + suffix))
            if file.exists():
                shutil.copyfile(file, Path(str(snap) + suffix))
        with closing(sqlite3.connect(snap.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            rows = db.execute(
                "SELECT workspace_uris FROM conversation_summaries WHERE conversation_id=? AND app_data_dir=?",
                (sid, base.name),
            ).fetchall()
    if not rows:
        return []
    paths = set()
    for (raw,) in rows:
        items = json.loads(raw or "[]")
        if not isinstance(items, list):
            raise ValueError()
        for item in items:
            if not isinstance(item, str):
                raise ValueError()
            u = urlsplit(item)
            if (
                u.scheme == "file"
                and u.netloc in ("", "localhost")
                and not (u.query or u.fragment)
            ):
                path = unquote(u.path, errors="strict")
                if (
                    path.startswith("/")
                    and ".." not in Path(path).parts
                    and "\0" not in path
                ):
                    paths.add(str(Path(path)))
    return sorted(paths)


def load(a, path, sidecar):
    try:
        paths = workspaces(path.parent.parent, a.meta["session"])
        if paths:
            a.meta["workspaces"] = paths
    except (OSError, sqlite3.Error, ValueError, TypeError):
        a.issue("workspace_index_unavailable", 1)
    a.brain = path.parent.parent / "brain" / a.meta["session"]
    a.sidecar = sidecar
    a.issue("source_version_unavailable", 1)
    # 在私有临时目录重建只读快照，避免在源目录生成共享内存文件。
    require(not Path(str(path) + "-journal").exists(), "active_journal")
    h = hashlib.sha256()
    with tempfile.TemporaryDirectory() as temp:
        snap = Path(temp) / "snapshot.db"
        for suffix in ("", "-wal"):
            f = local(Path(str(path) + suffix))
            if not f.exists():
                continue
            dest = Path(str(snap) + suffix)
            shutil.copyfile(f, dest)
            with dest.open("rb") as data:
                h.update(str(dest.stat().st_size).encode() + b":")
                for chunk in iter(lambda: data.read(1048576), b""):
                    h.update(chunk)
        with closing(sqlite3.connect(snap.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            require(
                db.execute("PRAGMA quick_check").fetchone() == ("ok",), "corrupt_db"
            )
            tables = dict(
                db.execute(
                    "select name,type from sqlite_schema where type in ('table','view')"
                )
            )
            require(
                all(tables.get(k) == "table" for k in ("steps", "trajectory_meta")),
                "unsupported_schema",
            )
            if set(tables) - {
                "steps",
                "trajectory_meta",
                "battle_mode_infos",
                "executor_metadata",
                "gen_metadata",
                "parent_references",
                "trajectory_metadata_blob",
            }:
                a.issue("unknown_tables", 1)
            columns = {r[1] for r in db.execute("pragma table_info(steps)")}
            expected = set(
                "idx step_type status has_subtrajectory metadata error_details permissions task_details render_info step_payload step_format".split()
            )
            if columns != expected:
                a.issue("step_schema_changed")
            identity = db.execute(
                "select trajectory_id,cascade_id from trajectory_meta"
            ).fetchall()
            require(
                len(identity) == 1 and a.meta["session"] in identity[0],
                "identity_mismatch",
            )
            a.meta.update(
                trajectory=list(identity[0]),
                source_hash=h.hexdigest(),
                source_format="sqlite",
                source_version=None,
            )
            if (
                "parent_references" in tables
                and db.execute("select 1 from parent_references limit 1").fetchone()
            ):
                a.issue("parent_reference", 1)
                a.meta["parent_references"] = [
                    base64.b64encode(b).decode()
                    for (b,) in db.execute(
                        "select data from parent_references order by idx"
                    )
                ]
            if not db.execute("select 1 from steps limit 1").fetchone():
                a.meta["empty_steps"] = True
            for idx, typ, status, sub, payload, fmt in db.execute(
                "select idx,step_type,status,has_subtrajectory,step_payload,step_format from steps order by idx"
            ):
                a.pos = idx
                a.time = None
                if sub:
                    a.issue("nested_trajectory")
                try:
                    require(fmt == 0, "unsupported_format")
                    kind = step(a, typ, status, payload)
                except (
                    ValueError,
                    IndexError,
                    AttributeError,
                    TypeError,
                    OverflowError,
                ) as e:
                    kind = str(e) if isinstance(e, Gap) else "invalid_step"
                    a.issue(kind, step_type=typ, step_format=fmt)
                    a.emit(
                        "unknown",
                        reason=kind,
                        record=base64.b64encode(payload or b"").decode(),
                    )
                a.account(kind, len(payload or b""))
