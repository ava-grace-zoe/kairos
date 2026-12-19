"""校验本地链接，并单独计算任务导航的可达性。"""

import os
import subprocess
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from github_slugger import GithubSlugger
from markdown_it import MarkdownIt

MD = MarkdownIt("commonmark").enable(["table", "strikethrough"])
SKIP = {".git", "node_modules", ".venv", "__pycache__", "dist", "build"}
INSTRUCTIONS = {"AGENTS.md", "CLAUDE.md"}


@dataclass
class Page:
    anchors: set[str] = field(default_factory=set)
    links: list[tuple[int, str, bool]] = field(default_factory=list)
    edges: set[Path] = field(default_factory=set)
    index: bool = False


def documents(root, excluded):
    def wanted(path):
        return not any(path.is_relative_to(item) for item in excluded)

    if (root / ".git").exists():
        files = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root,
        )
        paths = (Path(os.fsdecode(s)) for s in files.split(b"\0") if s)
    else:

        def walk():
            for directory, dirs, files in os.walk(root, onerror=raise_error):
                base = Path(directory).relative_to(root)
                dirs[:] = [d for d in dirs if d not in SKIP and wanted(base / d)]
                for name in files:
                    yield base / name

        paths = walk()

    for path in paths:
        if path.suffix.lower() != ".md" or not wanted(path):
            continue
        full = root / path
        if full.resolve().is_relative_to(root) and full.is_file() and not full.is_symlink():
            yield path


def raise_error(error):
    raise error


def heading_text(children):
    return "".join(t.content for t in children if t.type in {"text", "code_inline", "image"})


def parse(source, sections):
    page = Page(index=sections is not None)
    whole_page = sections is not None and "" in sections
    slugger = GithubSlugger()
    active = []
    tokens = MD.parse(source)
    for i, token in enumerate(tokens):
        if token.type == "heading_open":
            level = int(token.tag[1])
            title = heading_text(tokens[i + 1].children)
            anchor = slugger.slug(title)
            page.anchors.add(anchor)
            active = [n for n in active if n < level]
            is_nav = title == "任务入口" if sections is None else anchor in sections
            if is_nav:
                active.append(level)
                page.index = True
        if token.type != "inline":
            continue
        for child in token.children:
            if child.type not in {"link_open", "image"}:
                continue
            image = child.type == "image"
            href = child.attrGet("src" if image else "href")
            nav = not image and (bool(active) or whole_page)
            page.links.append((token.map[0] + 1, href, nav))
    return page


def check_link(root, pages, path, href, nav):
    try:
        url = urlsplit(href)
        if url.scheme or url.netloc:
            return None
        raw = unquote(url.path)
        base = root if raw.startswith("/") else root / path.parent
        full = (base / raw.lstrip("/") if raw else root / path).resolve()
    except (ValueError, OSError, RuntimeError):
        return "无效路径"
    if not full.is_relative_to(root):
        return "超出项目目录"
    if not full.exists():
        return "目标不存在"
    target = full.relative_to(root)
    if target in pages:
        if url.fragment and unquote(url.fragment) not in pages[target].anchors:
            return "章节不存在"
        if nav and target != path:
            pages[path].edges.add(target)
    return None


def routes(pages, entry, scope=None):
    # 广度优先，只保留每页第一次抵达的最短路径，环路不会重复入队。
    found = {entry: [entry]}
    queue = deque([entry])
    while queue:
        current = queue.popleft()
        for target in sorted(pages[current].edges):
            if target in found or (scope and not target.is_relative_to(scope)):
                continue
            found[target] = found[current] + [target]
            queue.append(target)
    return found


def relative(value):
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path == Path("."):
        raise ValueError(f"需要项目内相对路径：{value}")
    return path


def load_pages(args):
    root = args.root.resolve(strict=True)
    entry = relative(args.entry)
    excluded = [relative(p) for p in args.exclude]
    if not root.is_dir():
        raise ValueError(f"不是目录：{root}")
    files = sorted(set(documents(root, excluded)))
    selection = {}
    for spec in args.nav:
        name, _, anchor = spec.partition("#")
        pattern = relative(name)
        matches = [p for p in files if len(p.parts) == len(pattern.parts) and p.match(pattern)]
        if not matches:
            raise ValueError(f"未匹配导航文件：{name}")
        for path in matches:
            selection.setdefault(path, set()).add(unquote(anchor))
    pages = {}
    for path in files:
        pages[path] = parse((root / path).read_text(encoding="utf-8-sig"), selection.get(path))
    for path in {entry, *selection}:
        if path not in pages:
            raise ValueError(f"入口文件不在扫描范围：{path}")
        for anchor in selection.get(path, set()) - {""} - pages[path].anchors:
            raise ValueError(f"指定导航章节不存在：{path}#{anchor}")

    return root, entry, selection, pages


def run(args):
    root, entry, _, pages = load_pages(args)
    errors = warnings = 0
    for path, page in pages.items():
        for line, href, nav in page.links:
            error = check_link(root, pages, path, href, nav)
            if error:
                print(f"ERROR {path}:{line} {error} → {unquote(href)!r}")
                errors += 1

    found = routes(pages, entry)
    if args.tree:
        for route in found.values():
            print(" → ".join(map(str, route)))

    # 仅从本模块内部走，避免根目录的快捷链接掩盖模块漏登。
    modules = {}
    for path, page in pages.items():
        if page.index and path.name in {"README.md", "index.md"} and path.parent != Path("."):
            modules.setdefault(path.parent, set()).update(routes(pages, path, path.parent))

    required = {p for p in pages if p.name not in INSTRUCTIONS} | {entry}
    for path in sorted(required):
        if path not in found:
            print(f"ERROR {path} 从 {entry} 不可达，请检查任务入口")
            errors += 1
            continue
        depth = len(found[path]) - 1
        if depth > args.max_depth:
            print(f"WARN {path} 导航深度 {depth} 超过 {args.max_depth}")
            warnings += 1
        for parent in path.parents:
            if parent in modules:
                if path not in modules[parent]:
                    print(f"WARN {path} 从模块 {parent} 的入口不可达")
                    warnings += 1
                break

    longest = max(len(found[p]) - 1 for p in required if p in found)
    print(
        f"扫描 {len(pages)} 页，可达 {len(required.intersection(found))}/{len(required)}，"
        f"最大深度 {longest}，错误 {errors}，警告 {warnings}"
    )
    return int(errors > 0)
