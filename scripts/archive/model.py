"""各宿主共用的事件和覆盖清单。"""

import base64
import hashlib
import json
import re
from collections import Counter, defaultdict


def encode(obj):
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Gap(ValueError):
    pass


class Archive:
    def __init__(self, host, sid, version):
        self.meta = dict(
            format=1,
            adapter=1 if host in ("dsh", "antigravity") else 3,
            policy=1,
            harness=host,
            session=sid,
            host_version=version,
        )
        self.streams = defaultdict(list)
        self.assets = {}
        self.refs = []
        self.coverage = defaultdict(Counter)
        self.issues = {}
        self.pos = 0
        self.time = None
        self.seq = 0
        self.calls = Counter()
        self.results = Counter()
        self.visible = set()
        self.mirrors = []
        self.completed = []
        if (
            version
            != {
                "codex": "0.178.0-alpha.5",
                "agy": "1.5.32",
                "antigravity": "2.41.1",
                "dsh": "0.2.2-rc.5",
            }[host]
        ):
            self.issue("unverified_host_version", 1)

    def issue(self, code, level=2, where=None, **details):
        item = self.issues.setdefault(
            code,
            dict(
                issue=code,
                level=level,
                location=self.pos if where is None else where,
                occurrences=0,
                **details,
            ),
        )
        item["occurrences"] += 1

    def account(self, kind, size):
        self.coverage[kind].update(records=1, bytes=size)

    def emit(self, stream, **data):
        self.seq += 1
        self.streams[stream].append(
            dict(seq=self.seq, location=self.pos, time=self.time, **data)
        )

    def unknown(self, code, data):
        self.issue(code)
        self.emit("unknown", reason=code, record=data)

    def message(self, role, blocks, phase=None):
        if not blocks:
            self.issue("empty_message")
            return
        self.emit("dialogue", role=role, blocks=blocks, phase=phase)
        text = "".join(b.get("text", "") for b in blocks).strip()
        if text:
            self.visible.add((role, digest(text.encode())))
            if role == "assistant" and re.search(
                r"!?\[[^\]]*\]\((?:sandbox:|file:|/|~/)[^)]*\)", text
            ):
                self.issue("local_link_needs_review", 1)

    def media(self, raw, mime, name, role):
        if not raw:
            raise Gap("empty_attachment")
        key = digest(raw)
        ref = dict(
            sha256=key,
            bytes=len(raw),
            mime=mime,
            name=name,
            role=role,
            location=self.pos,
        )
        if role == "tool":
            return dict(ref, omitted="process_media")
        self.assets[key] = raw

        return dict(ref, type="attachment")

    def block(self, b, role):
        if not isinstance(b, dict):
            raise Gap("invalid_block")
        kind = b.get("type")
        if kind in ("input_text", "output_text", "text") and isinstance(
            b.get("text"), str
        ):
            if set(b) - {"type", "text", "annotations", "logprobs"} or b.get(
                "annotations"
            ):
                self.unknown("unmapped_text_fields", b)
            return {"type": "text", "text": b["text"]}
        if kind == "input_audio" and role == "tool" and set(b) == {"type", "audio_url"}:
            data = b["audio_url"]
            if isinstance(data, str) and data.startswith("data:audio/"):
                return self.block({"type": "input_file", "file_data": data}, role)
            raise Gap("unsupported_audio")
        if kind in (
            "input_image",
            "output_image",
            "image",
            "input_file",
            "output_file",
            "file",
        ):
            data = b.get("image_url") or b.get("file_data") or b.get("data")
            if isinstance(data, dict):
                data = data.get("url")
            if not isinstance(data, str):
                raise Gap("attachment_unavailable")
            mime = b.get("mime_type", "application/octet-stream")
            if data.startswith("data:"):
                header, sep, data = data.partition(";base64,")
                if not sep:
                    raise Gap("unsupported_media")
                mime = header[5:]
            elif b.get("image_url"):
                raise Gap("external_attachment")
            try:
                raw = base64.b64decode(data, validate=True)
            except ValueError:
                raise Gap("invalid_base64")
            return self.media(raw, mime, b.get("filename") or b.get("name"), role)
        raise Gap("unknown_content_type")

    def tool(self, action, cid, **data):
        if action in ("request", "output"):
            if not isinstance(cid, str) or not cid:
                self.issue("missing_call_id")
            else:
                (self.calls if action == "request" else self.results)[cid] += 1
        self.emit("tools", action=action, call_id=cid, **data)

    def finish(self):
        # 独立的完成事件（例如异步提问）可能没有对应的正文副本。
        if self.completed:
            original = self.visible.copy()
            for pos, time, text, phase, mid in self.completed:
                if ("assistant", digest(text.strip().encode())) in original:
                    continue
                self.pos, self.time = pos, time
                self.message("assistant", [dict(type="text", text=text)], phase)
                self.streams["dialogue"][-1].update(
                    source="item_completed", message_id=mid
                )
                self.issue("event_only_message", 1)
            rows = sorted(
                (r for records in self.streams.values() for r in records),
                key=lambda r: (r["location"], r["seq"]),
            )
            for seq, row in enumerate(rows, 1):
                row["seq"] = seq
            self.streams["dialogue"].sort(key=lambda r: r["seq"])
        # 快照可能将同一段内容重放多次。只隔离一份文字，保留每次出现的位置。
        unique = {}
        for role, key, pos, body in self.mirrors:
            if (role, key) not in self.visible:
                self.issue("unmatched_mirror", where=pos)
                unique.setdefault((role, key), (body, []))[1].append(pos)
        for (role, key), (body, positions) in unique.items():
            self.pos = positions[0]
            self.time = None
            self.emit(
                "unknown",
                reason="unmatched_mirror",
                record=dict(role=role, text=body, positions=positions),
            )
        self.refs = [
            {k: v for k, v in b.items() if k != "type"}
            for row in sorted(
                self.streams.get("dialogue", []) + self.streams.get("context", []),
                key=lambda r: r["seq"],
            )
            for b in row["blocks"]
            if b.get("type") == "attachment"
        ]
        self.assets = {ref["sha256"]: self.assets[ref["sha256"]] for ref in self.refs}
        for cid in sorted(self.calls.keys() | self.results.keys()):
            if self.calls[cid] != 1 or self.results[cid] != 1:
                where = next(
                    e["location"] for e in self.streams["tools"] if e["call_id"] == cid
                )
                if "segment" in self.meta:
                    self.meta.setdefault("tool_edges", []).append(
                        [
                            digest(str(cid).encode()),
                            self.calls[cid],
                            self.results[cid],
                            where,
                        ]
                    )
                elif (
                    self.calls[cid] == 1
                    and self.results[cid] == 0
                    and not any(i["level"] >= 2 for i in self.issues.values())
                ):
                    self.issue("source_missing_tool_output", 1, where=where)
                else:
                    self.issue("unpaired_tool", 2, where=where)
        if "segment" not in self.meta and not self.streams.get("dialogue"):
            if self.meta.get("empty_steps"):
                self.issue("empty_session", 1)
            elif (
                self.meta["harness"] in ("agy", "antigravity")
                and self.calls
                and not self.coverage.get("step.14")
            ):
                self.issue("tools_only_session", 1)
            else:
                self.issue("no_dialogue")
        self.meta.update(
            coverage=dict(self.coverage),
            issues=list(self.issues.values()),
            attachments=self.refs,
        )
