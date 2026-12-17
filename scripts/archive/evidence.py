"""核对 Codex 的界面事件和压缩历史，只复用已读取的前文证据。"""

from model import Gap, digest, encode


def signature(role, blocks):
    parts = [b["sha256"] for b in blocks if b["type"] == "attachment"]
    text = "".join(b.get("text", "") for b in blocks).strip()
    return digest(encode([role, text, parts]))


class Evidence:
    def __init__(self):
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
        a.issue("snapshot_only_content", 1)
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
