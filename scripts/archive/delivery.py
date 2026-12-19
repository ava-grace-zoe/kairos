"""按会话自身的证据匹配正文嵌图。只解析字符串，不访问链接或运行历史代码。"""

import json
import re
from urllib.parse import unquote

LINK = re.compile(r"(!?)\[([^\]\n]*)\]\(<?((?:sandbox:|file:|/|~/)[^)>\n]+)>?\)")
# 只接受静态目录、文件名数组以及按原顺序逐项展示的批量看图调用。
BATCH = re.compile(
    r'\s*const\s+base\s*=\s*("[^"\\]+")\s*;\s*'
    r"const\s+files\s*=\s*(\[[^\]]+\])\s*;\s*"
    r"const\s+rs\s*=\s*await\s+Promise\.all\(files\.map\(path\s*=>\s*"
    r"tools\.view_image\(\{\s*path\s*:\s*`\$\{base\}/\$\{path\}`"
    r'(?:\s*,\s*detail\s*:\s*"high")?\s*\}\)\)\)\s*;\s*'
    r"for\s*\(const\s+r\s+of\s+rs\)\s*image\(r\.image_url\);?\s*"
)


# 另一种批量请求直接列出绝对路径，按数组顺序输出。
ABSOLUTE_BATCH = re.compile(
    r"\s*const\s+paths\s*=\s*(\[[^\]]+\])\s*;\s*"
    r"const\s+rs\s*=\s*await\s+Promise\.all\(paths\.map\(path\s*=>\s*"
    r'tools\.view_image\(\{path,\s*detail:\s*"(?:original|high)"\}\)\)\)\s*;\s*'
    r"rs\.forEach\(x\s*=>\s*image\(x\.image_url\)\);?\s*"
)
# 逐张打印路径时，要求调用、路径标签和输出图片三者顺序一致。
LABELLED = re.compile(
    r"\s*const\s+paths\s*=\s*(\[[^\]]+\])\s*;\s*"
    r"for\s*\(const\s+p\s+of\s+paths\)\s*\{\s*"
    r'const\s+r\s*=\s*await\s+tools\.view_image\(\{path:p(?:,\s*detail:"(?:original|high)")?\}\);\s*'
    r"text\(p\);\s*image\(r\.image_url\);\s*\}\s*"
)
# 一次截图、写入和展示使用同一变量，中间只允许输出页面信息。
CAPTURE = re.compile(
    r"(?:^|\n)\s*(?:globalThis\.|const\s+)(\w+)\s*=\s*await\s+\w+\.screenshot\(\{[^{}]*\}\);\s*"
    r'await fsPromises\.writeFile\(("[^"\\]+"),\s*\1\);\s*'
    r"(?:nodeRepl\.write\(\{[^;{}]*\}\);\s*)?await nodeRepl\.emitImage\(\1\);?\s*$"
)


def local_links(a, text, blocks):
    if "](" not in text and ":codex-file-citation{" not in text:
        return
    images = a.evidence.images if a.meta["harness"] == "codex" else None
    # 示例代码里的图片语法不会在用户界面显示为图片。
    text = re.sub(r"(?ms)^```[^\n]*\n.*?^```[ \t]*$|`[^`\n]*`", "", text)
    for _ in re.finditer(r':codex-file-citation\{[^}]*\bpath="[^"]+"[^}]*\}', text):
        a.issue("local_reference", 0)
    for image, _, url in LINK.findall(text):
        if not image or not images:
            a.issue("local_reference", 0)
            continue
        path = unquote(url.removeprefix("sandbox:").removeprefix("file://"))
        if path not in images.by_path:
            a.issue("local_reference", 0)
            continue
        candidate = images.by_path[path]
        if not candidate or candidate[0] >= a.pos:
            a.issue("inline_image_unresolved", 1)
            continue
        location, _, raw = candidate
        ref = a.block(raw, "assistant")
        ref.update(name=path, evidence="inline_tool_image", tool_location=location)
        blocks.append(ref)
        a.issue("inline_image_saved", 0)


class ToolImages:
    """按轮缓存有路径证据的图片块。相同路径出现不同字节后不再自动选取。"""

    def __init__(self):
        self.requests = {}
        self.by_path = {}

    def request(self, cid, item):
        if item.get("name") == "view_image" or (
            item.get("name") == "exec" and "tools.view_image(" in item.get("input", "")
        ):
            self.requests[cid] = item

    def remember(self, path, location, key, raw):
        if not isinstance(path, str) or not path.startswith(("/", "~/")):
            return
        previous = self.by_path.get(path)
        if path in self.by_path and (not previous or previous[1] != key):
            self.by_path[path] = None
        else:
            self.by_path[path] = (location, key, raw)

    def uncertain(self, code, keys):
        # 已见工具图片，但未能验证路径与返回的对应关系。只标记线索，不绑定附件。
        for path in re.findall(r'["\x27]((?:/|~/)[^"\x27\n]+)["\x27]', code):
            prior = self.by_path.get(path)
            if not prior or keys != {prior[1]}:
                self.by_path[path] = None

    def capture(self, location, item, record):
        if (item.get("server"), item.get("tool"), item.get("status")) != (
            "node_repl",
            "js",
            "completed",
        ):
            return
        result = record.get("result")
        if not isinstance(result, dict) or result.get("isError"):
            return
        content = result.get("content", [])
        if not isinstance(content, list):
            return
        images = [
            i
            for i, b in enumerate(content)
            if isinstance(b, dict) and b.get("omitted") == "process_media"
        ]
        args = item.get("arguments")
        code = args.get("code") if isinstance(args, dict) else None
        if (
            len(images) != 1
            or not isinstance(code, str)
            or code.count("emitImage(") != 1
        ):
            return
        match = CAPTURE.search(code)
        if not match and ".writeFile(" in code:
            self.uncertain(code, {content[images[0]]["sha256"]})
        if match:
            i = images[0]
            self.remember(
                match[2][1:-1],
                location,
                content[i]["sha256"],
                item["result"]["content"][i],
            )

    def output(self, location, item, blocks):
        req = self.requests.pop(item.get("call_id"), None)
        if not req:
            return
        indices = [
            i
            for i, b in enumerate(blocks)
            if isinstance(b, dict)
            and b.get("omitted") == "process_media"
            and b["mime"].startswith("image/")
        ]
        if not indices:
            return
        paths = self.paths(req, blocks, indices)
        if len(paths) != len(indices):
            self.uncertain(
                req.get("input") or req.get("arguments", ""),
                {blocks[i]["sha256"] for i in indices},
            )
            for i in indices:
                if i and isinstance(blocks[i - 1], dict):
                    label = blocks[i - 1].get("text", "").strip()
                    if label.startswith(("/", "~/")) and "\n" not in label:
                        self.by_path[label] = None
            return
        for path, i in zip(paths, indices):
            self.remember(path, location, blocks[i]["sha256"], item["output"][i])

    @staticmethod
    def paths(req, blocks, indices):
        try:
            if req["name"] == "view_image":
                args = json.loads(req.get("arguments", "{}"))
                return [args.get("path")] if isinstance(args, dict) else []
            code = req.get("input", "")
            absolute = ABSOLUTE_BATCH.fullmatch(code)
            if absolute:
                return json.loads(absolute[1])
            batch = BATCH.fullmatch(code)
            if batch:
                base, names = map(json.loads, batch.groups())
                if all(isinstance(n, str) and "/" not in n for n in names):
                    return [base + "/" + n for n in names]
                return []
            labelled = LABELLED.fullmatch(code)
            if labelled:
                paths = json.loads(labelled[1])
                labels = [
                    blocks[i - 1].get("text", "").strip()
                    for i in indices
                    if i and isinstance(blocks[i - 1], dict)
                ]
                if paths == labels:
                    return paths
            return []
        except ValueError:
            return []
