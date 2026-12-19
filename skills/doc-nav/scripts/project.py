"""项目接入、受管内容检查和升级。"""

import difflib
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import docs_lint
from github_slugger import GithubSlugger

VERSION = "1.0.0"
MANIFEST = Path(".doc-nav/manifest.json")
STANDARD = Path("docs/standards/doc-nav.md")
AGENTS = Path("AGENTS.md")
BEGIN = "<!-- doc-nav:begin -->"
END = "<!-- doc-nav:end -->"
DEFAULTS = {"entry": "README.md", "nav": [], "exclude": [], "max_depth": 3}
ASSETS = Path(__file__).resolve().parents[1] / "assets"
TITLE = "文档导航约定"
START = "<!-- doc-nav:begin "
GUIDE_START = "<!-- doc-nav:guide "


def read(root, path):
    target = root / docs_lint.relative(path)
    if target.is_symlink() or target.resolve() != target:
        raise ValueError(f"拒绝通过符号链接读写：{path}")
    if any(
        parent.exists() and not parent.is_dir()
        for parent in target.parents
        if parent.is_relative_to(root)
    ):
        raise ValueError(f"目标的上级路径不是目录：{path}")
    if not target.exists():
        return None
    return target.read_bytes().decode("utf-8")


def split_block(text, prefix):
    """只认顶层 HTML 注释，跳过示例代码块里的标记。"""
    markers = []
    lines = text.splitlines(keepends=True)
    for token in docs_lint.MD.parse(text):
        if token.type != "html_block" or token.level:
            continue
        marker = token.content.strip()
        if marker.startswith((START, GUIDE_START, END)):
            markers.append((marker, *token.map))
    if not markers:
        return None
    if len(markers) != 2 or markers[1][0] != END:
        raise ValueError("doc-nav 标记缺失、重复或顺序错误")
    first, start, body = markers[0]
    if not first.startswith(prefix) or not first.endswith(" -->"):
        raise ValueError("doc-nav 起始标记错误")
    _, last, end = markers[1]
    return (
        "".join(lines[:start]),
        first[len(prefix) : -4],
        "".join(lines[body:last]),
        "".join(lines[end:]),
    )


def load(root):
    raw = read(root, MANIFEST)
    if raw is not None:
        state = json.loads(raw)
        if not isinstance(state, dict) or not isinstance(state.get("managed"), dict):
            raise TypeError("旧版清单格式错误")
    else:
        block = split_block(read(root, AGENTS) or "", START)
        if not block:
            return None
        state = json.loads(block[1])
        if not isinstance(state, dict) or state.keys() - {"version", "guide", "check"}:
            raise ValueError("doc-nav 注释格式错误")
        state.setdefault("check", {})
        state.setdefault("guide", "README.md")
    if not isinstance(state.get("check"), dict) or not isinstance(state.get("guide"), str):
        raise TypeError("指南或检查参数格式错误")
    version = state.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("项目版本无效")
    if tuple(map(int, version.split("."))) > tuple(map(int, VERSION.split("."))):
        raise ValueError(f"需要更新 Kairos，项目已使用 {version}")
    return state


def configure(args, state):
    options = state["check"] if state else {}
    if options.keys() - DEFAULTS.keys():
        raise ValueError("存在未知检查选项")
    for key, default in DEFAULTS.items():
        saved = options.get(key, default)
        explicit = getattr(args, key, None)
        if args.command == "init" and state and explicit is not None and explicit != saved:
            raise ValueError("项目已接入，请调整已有的 check 选项")
        value = saved if explicit is None else explicit
        if type(value) is not type(default) or (
            isinstance(value, list) and not all(isinstance(v, str) for v in value)
        ):
            raise ValueError(f"无效检查参数：{key}")
        setattr(args, key, value)
    if args.max_depth < 0:
        raise ValueError("深度不能为负数")


def digest(text):
    # 跨平台检出时只忽略换行符差异。
    return "sha256:" + hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()


def newline(text):
    return "\r\n" if "\r\n" in text else "\n"


def append(text, extra):
    nl = newline(text)
    gap = "" if not text else nl if text.endswith("\n") else nl * 2
    return text + gap + extra.replace("\n", nl) + nl


def link(src, dst):
    return quote(os.path.relpath(dst, src.parent), safe="/-._~")


def register(text, src, dst, sections):
    """只在首次接入时补入口，保留已有导航和普通引用。"""
    page = docs_lint.parse(text, sections)
    if src == dst and (not page.index or (sections and "" in sections)):
        return text
    for _, href, nav in page.links:
        url = urlsplit(href)
        if nav and not url.scheme and not url.netloc:
            path = unquote(url.path)
            if src == dst and unquote(url.fragment) != TITLE:
                continue
            target = path[1:] if path.startswith("/") else (src.parent / path if path else src)
            if os.path.normpath(target) == str(dst):
                return text

    dest = "" if src == dst else link(src, dst)
    item = f"- [维护项目文档]({dest}#{TITLE})"
    if sections and "" in sections:
        return append(text, item)
    tokens = docs_lint.MD.parse(text)
    slugger = GithubSlugger()
    level = None
    for i, token in enumerate(tokens):
        if token.type != "heading_open" or token.level:
            continue
        n = int(token.tag[1])
        if level is not None and n <= level:
            lines = text.splitlines(keepends=True)
            pos = token.map[0]
            return append("".join(lines[:pos]), item) + newline(text) + "".join(lines[pos:])
        heading = docs_lint.heading_text(tokens[i + 1].children)
        anchor = slugger.slug(heading)
        if level is None and (anchor in sections if sections else heading == "任务入口"):
            level = n
    if level is not None:
        if text.endswith("\n") and re.match(r"^[-*+] ", text.splitlines()[-1]):
            return text + item + newline(text)
        return append(text, item)
    if sections:
        raise ValueError(f"无法定位 {src} 中的导航章节")
    return append(text, "## 任务入口\n\n" + item)


def difference(path, old, new):
    return "".join(
        difflib.unified_diff(
            (old or "").splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"当前/{path}",
            tofile=f"新版/{path}",
        )
    )


def legacy_update(root, state):
    guide = docs_lint.relative(state["guide"])
    if guide.suffix.lower() != ".md" or guide in {AGENTS, STANDARD, Path("CLAUDE.md")}:
        raise ValueError("项目指南必须是独立 Markdown 文件")
    block = (
        f"{BEGIN}\n## 文档维护\n\n"
        f"新增、修改、移动或删除文档前，阅读[项目文档规范]({link(AGENTS, guide)})。"
        f"完成后在项目根目录运行 `kairos-doc-nav check`。\n{END}"
    )
    standard = (ASSETS / "navigation.md").read_text(encoding="utf-8")
    previous = state["managed"]
    agents = read(root, AGENTS) or ""
    current = read(root, STANDARD)
    if set(previous) != {str(AGENTS), str(STANDARD)} or not all(
        isinstance(v, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", v) for v in previous.values()
    ):
        raise ValueError("清单受管项异常，未写入")
    if agents.count(BEGIN) != 1 or agents.count(END) != 1 or agents.index(END) < agents.index(BEGIN):
        raise ValueError("AGENTS.md 标记缺失、重复或顺序错误。未写入")
    start = agents.index(BEGIN)
    end = agents.index(END) + len(END)
    old_block = agents[start:end]
    if current is None:
        raise ValueError(f"受管文件已删除：{STANDARD}。未写入")
    conflicts = []
    for path, local, new in [(AGENTS, old_block, block), (STANDARD, current, standard)]:
        if digest(local) not in {previous.get(str(path)), digest(new)}:
            conflicts.append(difference(path, local, new))
    if conflicts:
        raise ValueError(
            "受管内容存在本地修改，未写入。请将定制移到受管范围外。\n" + "\n".join(conflicts)
        )
    updated = agents[:start] + block.replace("\n", newline(agents)) + agents[end:]
    standard = standard.replace("\n", newline(current))
    state["managed"] = {str(AGENTS): digest(block), str(STANDARD): digest(standard)}
    state["version"] = VERSION
    return {
        AGENTS: updated,
        STANDARD: standard,
        MANIFEST: json.dumps(state, ensure_ascii=False, indent=2) + "\n",
    }


def write_file(target, content):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(content.encode())
            stream.close()
            tmp.chmod(target.stat().st_mode & 0o777 if target.exists() else 0o644)
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)


def project_blocks(guide, options):
    # 仅保存非默认值。把摘要留在按需阅读的指南中。
    metadata = {"version": VERSION}
    if guide != Path("README.md"):
        metadata["guide"] = str(guide)
    if options:
        metadata["check"] = options
    config = json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).replace(
        "--", r"\u002d\u002d"
    )
    trigger = (
        f"新增、修改、移动或删除文档前，阅读[{TITLE}]({link(AGENTS, guide)}#{TITLE})。"
        "完成后在项目根目录运行 `kairos-doc-nav check`。\n"
    )
    section = (ASSETS / "section.md").read_text(encoding="utf-8")
    return [(START, config, trigger), (GUIDE_START, f"{digest(trigger)} {digest(section)}", section)]


def compact(args, state):
    root = args.root
    if state:
        guide = docs_lint.relative(state["guide"])
        options = state["check"]
    else:
        _, entry, sections, pages = docs_lint.load_pages(args)
        guide = docs_lint.relative(args.guide or entry)
        options = {k: getattr(args, k) for k, v in DEFAULTS.items() if getattr(args, k) != v}
        if entry.name.upper() in docs_lint.INSTRUCTIONS or any(
            guide.is_relative_to(x) for x in args.exclude
        ):
            raise ValueError("请选择正式文档作为入口和指南")
    if guide.suffix.lower() != ".md" or guide.name.upper() in docs_lint.INSTRUCTIONS:
        raise ValueError("项目指南必须为普通 Markdown 文档")
    if (
        not state
        and entry != guide
        and (root / guide).exists()
        and (root / entry).samefile(root / guide)
    ):
        raise ValueError("入口和指南指向同一文件，请统一路径")
    agents = read(root, AGENTS) or ""
    source = read(root, guide) or ""
    blocks = project_blocks(guide, options)
    files = {AGENTS: agents, guide: source}
    changes = {}
    if not state:
        if split_block(source, GUIDE_START) or BEGIN in agents or (root / STANDARD).exists():
            raise ValueError("已有受管内容或旧版通用规范，请先核对来源")
        if TITLE in docs_lint.parse(source, None).anchors:
            raise ValueError(f"{guide} 已有同名章节，请用 --guide 指定其他指南")
        if guide != entry:
            # 已有可达的指南无需再从根入口重复登记。
            for path, page in pages.items():
                for _, href, nav in page.links:
                    if nav:
                        docs_lint.check_link(root, pages, path, href, nav)
        if guide == entry or guide not in docs_lint.routes(pages, entry):
            registered = register(read(root, entry), entry, guide, sections.get(entry))
            if entry == guide:
                files[guide] = registered
            else:
                changes[entry] = registered

    conflicts = []
    if state:
        old = [split_block(text, prefix) for text, (prefix, _, _) in zip(files.values(), blocks)]
        if not all(old):
            raise ValueError("受管标记或指南缺失，未写入")
        hashes = old[1][1].split()
        if len(hashes) != 2 or not all(re.fullmatch(r"sha256:[0-9a-f]{64}", h) for h in hashes):
            raise ValueError("规范注释中的摘要无效")

    for i, (path, text) in enumerate(files.items()):
        prefix, payload, body = blocks[i]
        rendered = f"{prefix}{payload} -->\n{body}{END}"
        if not state:
            changes[path] = append(text, rendered)
        else:
            before, _, local, after = old[i]
            if digest(local) not in {hashes[i], digest(body)}:
                conflicts.append(difference(path, local, body))
            nl = newline(text)
            ending = nl if after or text.endswith("\n") else ""
            changes[path] = before + rendered.replace("\n", nl) + ending + after
        if not split_block(changes[path], prefix):
            raise ValueError(f"无法写入顶层区块，请检查 {path} 末尾的 Markdown 结构")
    if conflicts:
        raise ValueError("受管内容存在本地修改，未写入。请将定制移到标记外。\n" + "\n".join(conflicts))
    return changes


def manage(args, state):
    root = args.root
    if not state and args.command == "update":
        raise ValueError("尚未接入，请先运行 kairos-doc-nav init")
    if state and args.command == "init":
        if args.guide and args.guide != state["guide"]:
            raise ValueError("已有项目指南，不能重复指定")
        print("项目已接入，未写入。升级请运行 kairos-doc-nav update")
        return 0
    if state and "managed" in state:
        changes = legacy_update(root, state)
    else:
        changes = compact(args, state)
    pending = {}
    for path, new in changes.items():
        old = read(root, path)
        if old != new:
            pending[path] = new
            if args.dry_run:
                print(difference(path, old, new))
    if not pending:
        print("已是最新，无需写入")
    elif args.dry_run:
        print("仅预览，未写入")
    else:
        for path, content in pending.items():
            write_file(root / path, content)
            print(f"写入 {path}")
        print("请运行 kairos-doc-nav check --tree 验证项目导航")
    return 0
