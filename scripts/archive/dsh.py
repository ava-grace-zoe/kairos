"""读取 DeepSeek Harness 的逐事件日志。按宿主规则选最高一代，保留旧文件。"""

import hashlib
from collections import Counter
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from model import Gap
from store import require, reader

NAME = re.compile(r"session(?:\.v([1-9][0-9]*))?\.jsonl(?:\.zstd)?")
OMIT = set(
    """
permission/preset sandbox/mode approval/policy agent/inbox/spliced
step/start step/end turn/start request/header assistant/attempt
session/title request/context model/selection session/title-llm-request
compaction/start compaction/summary compaction/end
system/message developer/message reasoning-chunks workspace/changes
""".split()
)
CONTEXT = set(
    """
agent-instructions skill-catalog runtime-context plugin compact-checkpoint
time-context model-selection
""".split()
)
EVENTS = set(
    """
job/registered job/settled todo/write llm/retry llm/retry-started
deliverables/presented subagent/descriptor subagent/catalog approval/asked
approval/decided goal/change command/run command/done turn/end session/end-seed
""".split()
)


class Catalog(dict):
    """索引只列当前代，扫描统计包含旧代。"""

    source_files = 0


def select(directory, names):
    generations = {}
    for name in names:
        if not name.startswith("session.") or ".jsonl" not in name:
            continue
        match = NAME.fullmatch(name)
        require(match, "unsupported_dsh_filename")
        gen = int(match[1] or 0)
        require(gen not in generations, "duplicate_dsh_generation")
        generations[gen] = Path(directory) / name
    if generations:
        return generations[max(generations)]


def content(a, parts, role, sidecar):
    blocks = []
    require(isinstance(parts, list), "invalid_dsh_content")
    for part in parts:
        kind = part["type"]
        if kind == "text":
            blocks.append(a.block(part, role))
        elif kind == "reasoning":
            continue
        elif kind == "tool-call" and role == "assistant":
            a.declared[part["id"]] += 1
        elif kind in ("image", "file"):
            ref = part["attachment"]
            algorithm, sep, key = ref["attachmentId"].partition(":")
            require(
                algorithm == "sha256" and sep and re.fullmatch("[0-9a-f]{64}", key),
                "invalid_dsh_attachment",
            )
            base = a.home / "attachments" / "v1"
            location = (
                base
                / ("objects" if kind == "image" else "file-objects")
                / key[:2]
                / key
            )
            if role == "tool":
                blocks.append(
                    dict(
                        omitted="process_media",
                        sha256=key,
                        bytes=ref["bytes"],
                        mime=ref.get("mediaType"),
                    )
                )
                continue
            if kind == "file" and not location.exists():
                name = ref["name"]
                require(
                    Path(name).name == name and name not in ("", ".", ".."),
                    "unsafe_attachment_name",
                )
                location = base / "files" / key[:2] / key / name
            try:
                raw = sidecar(location)
            except Gap as e:
                a.unknown(str(e), part)
                continue
            require(
                hashlib.sha256(raw).hexdigest() == key and len(raw) == ref["bytes"],
                "corrupt_dsh_attachment",
            )
            blocks.append(
                a.media(
                    raw,
                    ref.get("mediaType", "application/octet-stream"),
                    ref.get("name"),
                    role,
                )
            )
        else:
            raise Gap("unknown_dsh_block")
    return blocks


def parse(a, t, d, sidecar, seq):
    if t == "compaction/prune":
        a.shadowed.update(d["shadowedSeqs"])
        return "omit.prune"
    if t in OMIT:
        return "omit." + t
    if t == "user/message":
        src = d["source"]["kind"]
        if src in CONTEXT:
            if any(b.get("type") not in ("text", "reasoning") for b in d["content"]):
                raise Gap("unknown_context_attachment")
            return "omit." + src
        if src in ("agent-message", "subagent-settled", "tool-jobs", "user-approval"):
            a.tool("event", None, name=src, record=d)
        else:
            require(src == "user" and d["role"] == "user", "unknown_dsh_source")
            a.message("user", content(a, d["content"], "user", sidecar))
    elif t == "assistant/message":
        m = d["message"]
        require(m["role"] == "assistant", "unknown_dsh_role")
        blocks = content(a, m["content"], "assistant", sidecar)
        if blocks:
            a.message(
                "assistant", blocks, "interrupted" if d.get("interrupted") else None
            )
        a.fragments.pop((d["turn"], d["step"]), None)
    elif t in ("text-chunks", "assistant/chunk"):
        chunk = d.get("chunk", {})
        if t == "assistant/chunk":
            require(
                chunk["type"]
                in {
                    "text-delta",
                    "reasoning-delta",
                    "tool-call-delta",
                    "block-start",
                    "block-end",
                    "usage",
                    "finish",
                },
                "unknown_dsh_chunk",
            )
        texts = (
            d["texts"]
            if t == "text-chunks"
            else [chunk["text"]]
            if chunk["type"] == "text-delta"
            else []
        )
        if texts:
            a.fragments.setdefault((d["turn"], d["step"]), []).extend(texts)
        return "omit.stream"
    elif t == "tool/call":
        a.tool("request", d["callId"], name=d["name"], arguments=d["arguments"])
    elif t == "tool/result":
        m = d["message"]
        cid = m["source"]["callId"]
        parts = m["content"]
        if m["role"] == "user":
            require(
                len(parts) == 1 and parts[0]["type"] == "tool-result",
                "unknown_dsh_result",
            )
            m = parts[0]
            parts = m["content"]
        else:
            require(m["role"] == "tool", "unknown_dsh_result")
        require(m["toolCallId"] == cid, "dsh_call_mismatch")
        # 裁剪后同一消息可能以缩短版本重新出现，原始返回仍保留。
        mid = d["message"].get("id")
        prev = a.outputs.get((cid, mid))
        replacement = bool(mid and prev is not None and prev in a.shadowed)
        a.outputs[cid, mid] = seq
        if replacement:
            a.issue("pruned_tool_copy", 0)
        a.tool(
            "pruned_copy" if replacement else "output",
            cid,
            output=content(a, parts, "tool", sidecar),
            is_error=m.get("isError"),
            error=d.get("error"),
            meta=d.get("meta"),
        )
    elif t in EVENTS:
        if t == "deliverables/presented" and d["files"]:
            a.issue("delivery_path_only", 1)
        a.tool("event", d.get("callId"), name=t, record=d)
    else:
        raise Gap("unknown_dsh_event")
    return t


def load(a, path, home, sidecar):
    a.outputs = {}
    a.shadowed = set()
    a.home = home
    a.fragments = {}
    a.declared = Counter()
    sha = hashlib.sha256()
    with reader(path) as f:
        for n, line in enumerate(f, 1):
            a.pos = n
            sha.update(line)
            x = json.loads(line)
            t = x["type"]
            if n == 1:
                require(
                    t == "session" and x["id"] == a.meta["session"], "identity_mismatch"
                )
                gen = int(NAME.fullmatch(path.name)[1] or 0)
                require(
                    gen in (0, 3, 4) and gen == x["version"], "unsupported_dsh_version"
                )
                a.meta.update(
                    source_format="jsonl",
                    source_version=gen,
                    cwd=x.get("cwd"),
                    created_at=x["createdAt"],
                    parent_session=x.get("parentSession"),
                    delegation_depth=x.get("delegationDepth"),
                    seeded=x.get("isSeeded"),
                )
                if x.get("parentSession"):
                    a.issue("dsh_parent_session", 1)
                a.account("header", len(line))
                continue
            a.time = None
            try:
                ts = x.get("time", x.get("time0"))
                a.time = datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat()
                kind = parse(a, t, x["data"], sidecar, x.get("seq"))
            except (
                ValueError,
                TypeError,
                KeyError,
                IndexError,
                AttributeError,
                OverflowError,
            ) as e:
                kind = str(e) if isinstance(e, Gap) else "invalid_dsh_event"
                a.unknown(kind, x)
            a.account(kind, len(line))
    require(a.pos, "empty_file")
    if set(a.coverage) <= {
        "header",
        "omit.permission/preset",
        "omit.sandbox/mode",
        "omit.approval/policy",
        "omit.model/selection",
    }:
        a.meta["empty_steps"] = True
    if a.declared != a.calls:
        a.issue("dsh_tool_declarations")
    for texts in a.fragments.values():
        a.unknown("incomplete_text_stream", texts)
    a.meta["source_hash"] = sha.hexdigest()
