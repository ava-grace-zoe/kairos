"""核对 Codex 的界面事件和压缩历史，只复用已读取的前文证据。"""

import re
import xml.etree.ElementTree as ET

from delivery import ToolImages
from model import Gap, digest, encode


def signature(role, blocks):
    parts = [b["sha256"] for b in blocks if b["type"] == "attachment"]
    text = "".join(b.get("text", "") for b in blocks).strip()
    return digest(encode([role, text, parts]))


class Evidence:
    def __init__(self):
        self.images = ToolImages()
        self.messages = set()
        self.context = set()
        self.previous = None
        self.pending = {}
        self.visible = set()

    def record(self, a, role, blocks):
        self.messages.add(signature(role, blocks))
        self.previous = (a.pos, role, blocks)

    def image_event(self, a, role, content):
        # 本地路径只能作为位置线索，绝不从路径读取文件。
        if not self.previous:
            return False
        pos, speaker, blocks = self.previous
        if pos + 1 != a.pos or speaker != role:
            return False
        images = [
            b
            for b in blocks
            if b["type"] == "attachment" and b["mime"].startswith("image/")
        ]
        media = [b for b in content if b.get("type") in ("local_image", "image")]
        if not images or len(images) != len(media):
            return False
        txt = "".join(b.get("text", "") for b in content).strip()
        body = "".join(b.get("text", "") for b in blocks).strip()
        if (
            txt
            and not body.startswith(txt)
            and not any(txt == b.get("text", "").strip() for b in blocks)
        ):
            return False
        for src, ref in zip(media, images):
            if src["type"] == "image":
                if a.block(src, "tool")["sha256"] != ref["sha256"]:
                    return False
            elif not src.get("path"):
                return False
        a.issue("adjacent_image_event", 0)
        return True

    def snapshot(self, a, item, index):
        role = item["role"]
        blocks = []
        for b in item["content"]:
            try:
                blocks.append(a.block(b, role))
            except (Gap, ValueError, TypeError, AttributeError):
                a.unknown("unsupported_snapshot_block", b)
        if not blocks:
            a.issue("empty_snapshot_message")
            return
        key = signature(role, blocks)
        if key in self.messages:
            return
        # 压缩快照可能包含唯一存留的文本或图片，不能当作真实发言时间。
        marker = (item.get("id"), key)
        if marker in self.context:
            return
        self.context.add(marker)
        a.issue("snapshot_only_content", 0)
        a.emit(
            "context",
            role=role,
            blocks=blocks,
            source="replacement_history",
            index=index,
            message_id=item.get("id"),
        )

    def boundary(self, a, kind):
        if kind == "turn_aborted":
            for cid, loc in self.pending.items():
                a.meta.setdefault("interrupted_calls", []).append(
                    [digest(cid.encode()), loc]
                )
        self.pending.clear()
        self.images = ToolImages()


SKILL_HEADER = re.compile(
    r"<skill>\s*<name>[^<>\r\n]+</name>\s*<path>/[^<>\r\n]*/SKILL\.md</path>"
)
PROJECT_HEADER = re.compile(
    r"# AGENTS\.md instructions for /[^\r\n]*\r?\n\s*<INSTRUCTIONS>"
)


def instruction_context(text):
    """只归类单个完整指令块。正文可以包含 Markdown，不访问其中的路径。"""
    for header, tag in ((SKILL_HEADER, "skill"), (PROJECT_HEADER, "INSTRUCTIONS")):
        match = header.match(text)
        end = f"</{tag}>"
        if match and text.endswith(end):
            body = text[match.end() : -len(end)]
            return bool(body.strip()) and f"<{tag}>" not in body and end not in body
    return False


def environment_context(text):
    """只识别独立的已知环境字段，混入正文、声明或未知标签时保留复核。"""
    if not text.startswith("<environment_context>") or "<!" in text or "<?" in text:
        return False
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return False
    children = {
        "environment_context": {
            "cwd",
            "shell",
            "current_date",
            "timezone",
            "filesystem",
            "subagents",
        },
        "filesystem": {"workspace_roots", "permission_profile"},
        "workspace_roots": {"root"},
        "permission_profile": {"file_system"},
        "subagents": {"agent"},
    }
    attrs = {"permission_profile": {"type"}, "file_system": {"type"}, "agent": {"name"}}
    for node in root.iter():
        if (node.tail or "").strip() or set(node.attrib) - attrs.get(node.tag, set()):
            return False
        if any(c.tag not in children.get(node.tag, ()) for c in node):
            return False
        body = (node.text or "").strip()
        if node.tag == "subagents" and body:
            if not all(
                re.fullmatch(r"- [\w./-]+: [\w.-]+", line.strip())
                for line in body.splitlines()
            ):
                return False
        elif body and (node.tag in children or node.tag in attrs or "\n" in body):
            return False
    return len(root) > 0
