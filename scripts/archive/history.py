"""按 Codex 的历史边界把共享前缀拆成可独立校验的快照。"""

import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

import codex
from model import Gap
from store import local, require

NAME = re.compile(r"([a-fA-F0-9-]{36})(?:_([a-fA-F0-9-]{36}))?\.jsonl(?:\.zst)?$")


def identity(name):
    match = NAME.search(name)
    require(match, "unsupported_filename")
    owner, segment = match.groups()
    return owner, segment or owner


def header(path, owner):
    with codex.reader(path) as f:
        row = json.loads(f.readline())
    d = row["payload"]
    require(
        row["type"] == "session_meta" and (d.get("id") or d.get("session_id")) == owner,
        "identity_or_header_mismatch",
    )
    if d.get("thread_source") == "guardian_review":
        return True, None
    ref = d.get("history_base")
    if ref is None:
        return False, None
    require(
        isinstance(ref, dict)
        and isinstance(ref.get("thread_id"), str)
        and all(
            type(ref.get(k)) is int and ref[k] > 0
            for k in ("end_byte_offset", "end_ordinal_exclusive")
        ),
        "invalid_history_base",
    )
    return False, (
        ref["thread_id"],
        ref["end_byte_offset"],
        ref["end_ordinal_exclusive"],
    )


class Catalog(dict):
    def __init__(self, base, paths, stamp):
        super().__init__()
        self.parts = paths
        self.guardians = set()
        self.parents = {}
        self.errors = {}
        self.cuts = defaultdict(set)
        self.signatures = {}
        self.owners = {}
        groups = defaultdict(set)
        for key, path in paths.items():
            owner, _ = identity(path.name)
            self.owners[key] = owner
            groups[owner].add(key)
            try:
                self.signatures[key] = stamp(path)
                guardian, ref = header(path, owner)
                if guardian:
                    self.guardians.add(owner)
                self.parents[key] = ref
                if ref:
                    self.cuts[ref[0]].add(ref[1])
            except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
                self.errors[key] = (
                    e if isinstance(e, Gap) else Gap("identity_or_header_mismatch")
                )

        # 同一会话可能反复换段。只取索引指定的入口，其他段通过历史引用进入。
        indexed = {}
        db = local(base / "state_5.sqlite")
        self.db = db
        if db.is_file():
            con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
            try:
                for owner, name in con.execute("select id, rollout_path from threads"):
                    if owner in groups and NAME.search(Path(name).name):
                        indexed[owner] = identity(Path(name).name)[1]
            finally:
                con.close()
        self.indexed = indexed
        self.heads = {}
        self.head_errors = set()
        for owner, keys in groups.items():
            candidates = keys - {
                self.parents[k][0] for k in keys if self.parents.get(k)
            }
            head = indexed.get(owner)
            if head is None and len(keys) == 1:
                head = next(iter(keys))
            if head is None and len(candidates) == 1:
                head = next(iter(candidates))
            if head not in keys:
                self.head_errors.add(owner)
                head = min(keys)
            self.heads[owner] = head
            self[owner] = paths[head]

    def recheck_head(self, sid):
        if sid not in self.indexed:
            return
        con = sqlite3.connect(local(self.db).as_uri() + "?mode=ro", uri=True)
        try:
            row = con.execute(
                "select rollout_path from threads where id=?", (sid,)
            ).fetchone()
            require(
                row and identity(Path(row[0]).name) == (sid, self.heads[sid]),
                "source_changed",
            )
        finally:
            con.close()

    def chain(self, sid, archived=None):
        require(sid not in self.head_errors, "ambiguous_history_head")
        key = self.heads[sid]
        result = []
        seen = set()
        limit = None
        while True:
            require(key not in seen, "history_cycle")
            seen.add(key)
            if key not in self.parts and archived is not None and limit:
                archived.extend((key, *limit))
                return result[::-1]
            require(key in self.parts, "missing_history_segment")
            require(
                self.owners[key] not in self.guardians, "guardian_history_dependency"
            )
            if key in self.errors:
                raise self.errors[key]
            ref = self.parents[key]
            result.append((key, ref[2] if ref else 0, limit))
            if not ref:
                return result[::-1]
            key = ref[0]
            limit = ref[1:]
