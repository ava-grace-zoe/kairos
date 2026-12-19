"""逐行读取 Codex 普通与压缩会话。"""

import hashlib
import json
import re

from model import Archive, Gap
from evidence import Evidence, environment_context, instruction_context
from store import require, digest, reader

SKIP = {
    "turn_context",
    "world_state",
    "token_usage_record",
    "inter_agent_communication_metadata",
}
EVENTS = {
    "thread_goal_updated",
    "task_started",
    "task_complete",
    "thread_settings_applied",
    "turn_aborted",
    "token_count",
    "item_completed",
    "user_message",
    "agent_message",
    "agent_reasoning",
}
CALLS = {"function_call", "custom_tool_call", "tool_search_call"}
WRAPPER = re.compile(
    r"^(# AGENTS\.md instructions for |<(environment_context|skill|permissions instructions|turn_aborted|external_codex_apps_open_page|recommended_plugins|skills_instructions|app-context|multi_agent_|user_instructions)>)"
)


def mirror(a, role, text):
    if text:
        a.mirrors.append((role, digest(text.strip().encode()), a.pos, text))


def process_media(a, value):
    """只对工具事件中有明确类型的图片块做替换，保留其他文本。"""
    if isinstance(value, list):
        return [process_media(a, v) for v in value]
    if isinstance(value, dict):
        if value.get("type") in ("image", "input_image", "output_image") and (
            "image_url" in value or "data" in value
        ):
            return a.block(value, "tool")
        return {k: process_media(a, v) for k, v in value.items()}
    return value


def generated(a, item, *, extension=False):
    """宿主明确交付的生图结果，按出现位置保留引用。"""
    status = item.get("status")
    if status in ("failed", "cancelled", "canceled") and not item.get("result"):
        return item
    result = item.get("result")
    if (
        (status != "completed" and (extension or status is not None))
        or item.get("failure")
        or not isinstance(result, str)
        or not result
    ):
        a.issue("check_generated_file")
        return item
    block = a.block(dict(type="output_image", data=result), "assistant")
    a.message("assistant", [block], "generated")
    return dict(item, result={"sha256": block["sha256"]})


def event(a, d):
    k = d.get("type")
    if k not in EVENTS:
        raise Gap("unknown_event")
    if k in ("task_started", "task_complete", "turn_aborted"):
        a.evidence.boundary(a, k)
    if k == "thread_goal_updated":
        require("goal" in d, "missing_goal")
        a.tool("goal", None, record=d)
    if k == "item_completed":
        item = d["item"]
        t = item.get("type")
        if t in ("UserMessage", "user_message", "AgentMessage", "agent_message"):
            content = item.get("content", [])
            text = "".join(x.get("text", "") for x in content)
            role = "user" if "user" in t.lower() else "assistant"
            if any(
                x.get("type")
                not in (
                    "Text",
                    "text",
                    "input_text",
                    "output_text",
                    "local_image",
                    "image",
                )
                for x in content
            ):
                raise Gap("check_mirror_blocks")
            if any(x.get("type") in ("local_image", "image") for x in content):
                if a.evidence.image_event(a, role, content):
                    return "event.image_mirror"
                raise Gap("check_mirror_blocks")
            if not text.strip():
                raise Gap("check_mirror_blocks")
            if role == "assistant":
                if item.get("questions"):
                    a.tool("questions", item.get("id"), record=item)
                a.completed.append(
                    (a.pos, a.time, text, item.get("phase"), item.get("id"))
                )
            else:
                mirror(a, role, text)
        elif t in ("CommandExecution", "FileChange", "McpToolCall"):
            cid = item.get("id")
            if not cid or not a.calls[cid]:
                a.issue("independent_tool_event", 0)
                record = process_media(a, item)
                if t == "McpToolCall":
                    a.evidence.images.capture(a.pos, item, record)
                a.tool("event", cid, record=record)
            else:
                a.tool(
                    "status",
                    cid,
                    **{
                        k: item[k]
                        for k in ("duration", "status", "exit_code")
                        if k in item
                    },
                )
        elif t == "Extension" and item.get("kind") == "image_gen.generation":
            record = generated(a, item, extension=True)
            a.tool("event", item.get("id"), record=process_media(a, record))
        elif t in (
            "WebSearch",
            "Extension",
            "SubAgentActivity",
            "Plan",
            "ImageView",
            "CollabAgentToolCall",
            "FunctionCallOutput",
            "DynamicToolCall",
        ):
            a.tool("event", item.get("id"), record=process_media(a, item))
        elif t not in (
            "Reasoning",
            "ContextCompaction",
            "ImageGeneration",
            "reasoning",
            "context_compaction",
        ):
            raise Gap("unknown_completed_item")
        elif t == "ImageGeneration":
            raise Gap("unverified_event_content")
    if k in ("task_complete", "user_message", "agent_message"):
        mirror(
            a,
            "user" if k == "user_message" else "assistant",
            d.get("message") or d.get("last_agent_message"),
        )
        if d.get("images") or d.get("local_images"):
            a.issue("check_event_attachments")
    if k == "turn_aborted" or d.get("error"):
        a.tool("interruption", None, reason=d.get("reason"), error=d.get("error"))
    return "event." + k


def parse(a, x):
    t = x["type"]
    d = x.get("payload")
    a.time = x.get("timestamp")
    if a.pos == a.meta.get("segment_start", 0) + 1 and t != "session_meta":
        raise Gap("missing_header")
    if t == "session_meta":
        if (
            a.pos != a.meta.get("segment_start", 0) + 1
            and d.get("id")
            and d.get("id")
            in (a.meta.get("forked_from_id"), a.meta.get("parent_thread_id"))
        ):
            a.issue("inherited_history", 0)
            return "header.parent"
        if (d.get("id") or d.get("session_id")) != a.meta["session"]:
            raise Gap("identity_mismatch")
        if a.pos != a.meta.get("segment_start", 0) + 1:
            a.issue("multiple_headers", 1)
        for key in [
            "cwd",
            "timestamp",
            "parent_thread_id",
            "forked_from_id",
            "cli_version",
        ]:
            a.meta[key] = d.get(key)
        if d.get("thread_source") == "guardian_review":
            a.meta["thread_source"] = "guardian_review"
        return "header"
    if t in SKIP:
        return "omit." + t
    if t == "event_msg":
        return event(a, d)
    if t == "compacted":
        for index, item in enumerate(d.get("replacement_history") or []):
            if item.get("type") == "message" and item.get("role") in (
                "user",
                "assistant",
            ):
                a.evidence.snapshot(a, item, index)
        a.issue("compacted", 0)
        return "omit.compacted"
    if t != "response_item":
        raise Gap("unknown_record")
    k = d["type"]
    if k in ("reasoning", "additional_tools", "configuration_update", "compaction"):
        return "omit." + k
    if k == "message":
        role = d["role"]
        if role in ("system", "developer"):
            if role == "developer" and a.evidence.previous:
                pos, speaker, blocks = a.evidence.previous
                if pos + 1 == a.pos:
                    a.evidence.previous = (a.pos, speaker, blocks)
            return "omit." + role
        if role not in ("user", "assistant"):
            raise Gap("unknown_role")
        if set(d) - {
            "type",
            "role",
            "content",
            "id",
            "phase",
            "status",
            "internal_chat_message_metadata_passthrough",
            "encrypted_content",
        }:
            a.unknown("unknown_message_fields", d)
        blocks = []
        for index, b in enumerate(d["content"]):
            try:
                blocks.append(a.block(b, role))
            except Gap as e:
                a.unknown(str(e), dict(index=index, block=b))
        a.evidence.record(a, role, blocks)
        if (
            role == "user"
            and len(blocks) == 1
            and WRAPPER.match(blocks[0].get("text", "").strip())
        ):
            text = blocks[0]["text"].strip()
            a.visible.add((role, digest(text.encode())))
            if environment_context(text):
                source = "environment_context"
            elif instruction_context(text):
                source = "instruction_context"
                a.issue(source, 0)
            else:
                # 包装与用户文字可能混在一条记录里，保留待复核。
                a.issue("review_injection", 1)
                a.emit("unknown", reason="possible_injection", record=d)
                return "possible_injection"
            a.emit("context", role=role, blocks=blocks, source=source)
            return source
        a.message(role, blocks, d.get("phase"))
        return role
    if k == "tool_search_output" or k in CALLS or k.removesuffix("_output") in CALLS:
        out = k.endswith("_output") or k == "tool_search_output"
        if k == "tool_search_output":
            d = process_media(a, d)
        elif out:
            value = d["output"]
            if isinstance(value, list):
                value = [
                    a.block(b, "tool") if isinstance(b, dict) else b for b in value
                ]
                a.evidence.images.output(a.pos, d, value)
            d = dict(d, output=value)
        elif k != "tool_search_call" and not isinstance(
            d.get("input" if k == "custom_tool_call" else "arguments"), str
        ):
            raise Gap("missing_arguments")
        cid = d.get("call_id")
        if (
            k == "function_call_output"
            and "call_id" not in d
            and d.get("id")
            and isinstance(d["output"], str)
            and (d.get("namespace"), d.get("name"))
            in (
                ("agent", "codex_apps_open_page"),
                ("agent", "codex_apps_selected_page_part_1_of_1"),
                ("agent", "browser_tabs"),
                ("codex_app", "send_message_to_thread"),
            )
        ):
            a.tool("standalone", None, record=d)
            a.issue("named_agent_output", 0)
            return "agent_output"
        if isinstance(cid, str) and cid:
            if out:
                a.evidence.pending.pop(cid, None)
            else:
                a.evidence.pending[cid] = a.pos
                a.evidence.images.request(cid, d)
        a.tool("output" if out else "request", cid, record=d)
        return k
    if k in (
        "web_search_call",
        "local_shell_call",
        "image_generation_call",
        "agent_message",
    ):
        if k == "image_generation_call":
            d = generated(a, d)
        a.tool("standalone", d.get("id"), record=d)
        return k
    raise Gap("unknown_response")


def chunks(catalog, chain, ver):
    evidence = Evidence()
    for key, base, limit in chain:
        owner = catalog.owners[key]
        cuts = sorted(c for c in catalog.cuts[key] if not limit or c <= limit[0])
        head = {}
        start = offset = 0
        a = None
        with reader(catalog.parts[key]) as f:
            for n, line in enumerate(f, 1):
                if a is None:
                    a = Archive("codex", owner, ver)
                    a.evidence = evidence
                    a.visible = evidence.visible
                    a.meta.update(
                        segment=key,
                        segment_start=base,
                        start_byte=start,
                        start_ordinal=base + n - 1,
                    )
                    sha = hashlib.sha256()
                    if start:
                        for k in ("cli_version", "cwd", "timestamp"):
                            a.meta[k] = head.get(k)
                a.pos = base + n
                a.time = None
                sha.update(line)
                offset += len(line)
                try:
                    x = json.loads(line)
                except ValueError:
                    raise Gap("invalid_json")
                try:
                    kind = parse(a, x)
                except (KeyError, TypeError, AttributeError, ValueError) as e:
                    if n == 1:
                        raise Gap("identity_or_header_mismatch")
                    kind = str(e) if isinstance(e, Gap) else "unexpected_shape"
                    a.unknown(kind, x)
                if n == 1:
                    head = x["payload"]
                a.account(kind, len(line))
                # 只有精确落在行尾的引用才可拆分。其他分支的错误不阻塞当前会话。
                if limit:
                    require(offset <= limit[0], "invalid_history_offset")
                    if offset == limit[0]:
                        require(a.pos == limit[1], "invalid_history_ordinal")
                if offset in cuts:
                    a.meta.update(
                        source_hash=sha.hexdigest(),
                        source_format="jsonl",
                        end_byte=offset,
                        end_ordinal=a.pos,
                    )
                    yield a
                    a = None
                    start = offset
                    if limit and offset == limit[0]:
                        break
            else:
                require(not limit, "truncated_history")
                require(offset, "empty_file")
                if a:
                    a.meta.update(
                        source_hash=sha.hexdigest(),
                        source_format="jsonl",
                        end_byte=offset,
                        end_ordinal=a.pos,
                    )
                    yield a
