#!/usr/bin/env python3
"""维护两级规则库，生成原生指令入口；仅使用 Python 标准库。"""

import argparse
import difflib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HARNESSES = ("codex", "antigravity", "claude-code")
BUDGET = 12000
ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


class RuleError(Exception):
    pass


def read(path):
    if path.is_symlink():
        raise RuleError(f"不自动处理软链接：{path}")
    if not path.exists():
        return None
    if not path.is_file():
        raise RuleError(f"路径不是文件：{path}")
    return path.read_bytes().decode("utf-8")


def directory(path):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise RuleError(f"路径不是普通目录：{path}")


def digest(content):
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def absolute(value, name):
    path = Path(value).expanduser()
    if not value or not path.is_absolute():
        raise RuleError(f"{name}必须为非空绝对路径")
    return path


def locations(args):
    home = absolute(os.environ.get("HOME", ""), "HOME")
    global_root = absolute(os.environ.get("AGENT_RETROSPECTIVES_DIR", str(home / ".agent-retrospectives")), "全局数据根")
    project = None
    if args.project:
        project = absolute(args.project, "项目根")
        if not project.is_dir():
            raise RuleError(f"项目根不存在：{project}")
    else:
        try:
            result = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
            if result.returncode == 0:
                project = Path(result.stdout.strip())
        except FileNotFoundError:
            pass
    roots = {"global": global_root}
    if project:
        roots["project"] = project / ".agent-retrospectives"
        if roots["project"].resolve() == global_root.resolve():
            raise RuleError("全局库与项目库不能指向同一目录")
    if args.scope == "project" and not project:
        raise RuleError("未找到项目；请在仓库内执行或使用 --project <绝对根目录>")
    return home, project, roots


def selected(args, roots):
    return roots if args.scope == "all" else {args.scope: roots[args.scope]}


def records(root, archived=False):
    directory(root)
    folder = root / ("archive" if archived else "entries")
    directory(folder)
    if not folder.exists():
        return {}
    return {p.stem: read(p) for p in sorted(folder.glob("*.md"))}


def config(root, required=True):
    directory(root)
    content = read(root / "config.json")
    if content is None:
        if required:
            raise RuleError(f"尚未接入：{root}；先 configure --scope <范围> --harness <工具>")
        return None
    try:
        value = json.loads(content)
    except ValueError as error:
        raise RuleError(f"配置格式错误：{root / 'config.json'}：{error}") from error
    if not isinstance(value, dict) or value.get("version") != 1:
        raise RuleError("配置必须为 version=1 的对象")
    names = value.get("harnesses")
    budget = value.get("budget")
    if not isinstance(names, list) or any(n not in HARNESSES for n in names) or len(names) != len(set(names)):
        raise RuleError("配置的 harnesses 无效或重复")
    if type(budget) is not int or budget <= 0:
        raise RuleError("配置的 budget 必须是正整数")
    return value


def headings(content):
    """忽略围栏代码块里的标题，避免示例被当成条目结构。"""
    fence = None
    for line in content.splitlines():
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            yield line, False
        else:
            yield line, fence is None


def parse_rule(key, content):
    if not ID.fullmatch(key):
        raise RuleError(f"无效规则标识：{key}")
    if "<!-- retrospective:" in content or re.search(r"</?retrospective(?:\s|>)", content):
        raise RuleError(f"{key} 正文含保留的同步标记")
    lines = content.splitlines()
    if not lines or not lines[0].startswith("# ") or not lines[0][2:].strip():
        raise RuleError(f"{key} 缺少标题")
    sections, current = {}, None
    for line, outside in headings(content):
        if outside and line.startswith("## "):
            current = line[3:].strip()
            if current in sections:
                raise RuleError(f"{key} 存在重复章节：{current}")
            sections[current] = []
        elif current:
            sections[current].append(line)
    for name in ("规则正文", "通用示例", "依据与验证状态"):
        if not "\n".join(sections.get(name, [])).strip():
            raise RuleError(f"{key} 缺少「{name}」：旧格式需先审阅迁移，不能自动激活")
    return lines[0][2:].strip(), "\n".join(sections["规则正文"]).strip()


def legacy_keys(rules):
    return [key for key, content in rules.items() if not any(outside and line.strip() == "## 规则正文" for line, outside in headings(content))]


def markers(scope):
    return f'<retrospective scope="{scope}">', "</retrospective>"


def split_block(content, scope):
    content = content or ""
    spans = []
    pending = None
    # 标签独占一行；按配对定位，避免全局和项目共用闭标签时误删其他范围。
    for match in re.finditer(r"(?m)^[ \t]*</?retrospective\b[^\r\n]*", content):
        token = match.group().strip()
        opening = re.fullmatch(r'''<retrospective\s+scope=["'](global|project)["']\s*>''', token)
        if opening and pending is None:
            pending = (opening.group(1), match.start())
        elif re.fullmatch(r"</retrospective\s*>", token) and pending:
            if pending[0] == scope:
                spans.append((pending[1], match.end()))
            pending = None
        else:
            raise RuleError("同步标签损坏、嵌套或未正确配对，请先检查原生入口")
    if pending:
        raise RuleError("同步标签缺少闭标签")

    # 旧注释仅作为输入兼容，下一次替换统一输出标签。
    start, end = f"<!-- retrospective:{scope}:start -->", f"<!-- retrospective:{scope}:end -->"
    if start in content or end in content:
        if content.count(start) != 1 or content.count(end) != 1:
            raise RuleError("旧同步区块标记损坏或重复，请先检查原生入口")
        first, last = content.index(start), content.index(end)
        if first > last:
            raise RuleError("旧同步区块标记顺序错误")
        spans.append((first, last + len(end)))
    if not spans:
        return content, "", False
    if len(spans) != 1:
        raise RuleError("同范围存在重复或新旧混合同步区块，请先核对内容")
    first, last = spans[0]
    return content[:first], content[last:], True


def replace_block(content, scope, body):
    before, after, found = split_block(content, scope)
    if not body:
        if not found:
            return content
        result = before + after
        return result if result.strip() else None
    start, end = markers(scope)
    block = f"{start}\n{body}\n{end}"
    if found:
        return before + block + after
    spacer = "" if not before else ("\n" if before.endswith("\n") else "\n\n")
    return before + spacer + block + "\n"


def target_map(scope, names, home, project):
    if not names:
        return {}
    if scope == "project":
        targets = {project / "AGENTS.md": "rules"}
        if "claude-code" in names:
            targets[project / "CLAUDE.md"] = "import"
        return targets
    codex = absolute(os.environ.get("CODEX_HOME", str(home / ".codex")), "CODEX_HOME")
    paths = {"codex": codex / "AGENTS.md", "antigravity": home / ".gemini/GEMINI.md", "claude-code": home / ".claude/CLAUDE.md"}
    return {paths[name]: "rules" for name in names}


def native_path(path):
    """原生入口可以链接到用户共享文件；写真实目标，保留链接本身。"""
    try:
        return path.resolve(strict=path.is_symlink())
    except (OSError, RuntimeError) as error:
        raise RuleError(f"原生入口链接失效或循环：{path}：{error}") from error


def physical_targets(targets):
    result = {}
    for path, kind in targets.items():
        target = native_path(path)
        # CLAUDE.md 与 AGENTS.md 指向同一文件时，保留正文，不生成自导入。
        if result.get(target) != "rules":
            result[target] = kind
    return result


def render(scope, root, rules):
    legacy = set(legacy_keys(rules))
    rules = {key: content for key, content in rules.items() if key not in legacy}
    if not rules:
        return ""
    parts = [f"## 复盘规则（{'全局' if scope == 'global' else '当前项目'}）", "以下规则仅在所述条件成立时适用；示例及依据按需读取。修改来源文件后同步此区块。"]
    for key, text in sorted(rules.items()):
        title, body = parse_rule(key, text)
        source = root / "entries" / f"{key}.md" if scope == "global" else Path(".agent-retrospectives/entries") / f"{key}.md"
        parts.append(f"### {title}\n\n{body}\n\n来源：[{scope}/{key}](<{source.as_posix()}>)")
    return "\n\n".join(parts)


def native_plan(scope, root, rules, old, new, home, project):
    old_names = old["harnesses"] if old else []
    names = new["harnesses"]
    old_targets = physical_targets(target_map(scope, old_names, home, project))
    targets = physical_targets(target_map(scope, names, home, project))
    body = render(scope, root, rules) if names else ""
    if len(body.encode("utf-8")) > new["budget"]:
        raise RuleError(f"规则正文超预算（{new['budget']} 字节）；请精简、合并或停用，不会截断")
    if "codex" in names:
        base = project if scope == "project" else absolute(os.environ.get("CODEX_HOME", str(home / ".codex")), "CODEX_HOME")
        override = read(native_path(base / "AGENTS.override.md"))
        if override and override.strip():
            raise RuleError(f"非空 override 屏蔽入口：{base / 'AGENTS.override.md'}")
    plans = {}
    # 也检查未选择工具的遗留区块，使配置更新中断后能由 sync 清理。
    known_targets = {}
    linked_targets = set()
    for logical, kind in target_map(scope, HARNESSES, home, project).items():
        try:
            physical = native_path(logical)
            known_targets[physical] = kind
            if physical != logical:
                linked_targets.add(physical)
        except RuleError:
            # 未接入工具的损坏链接不影响当前选择；已接入目标上面已校验。
            continue
    for path in sorted(set(known_targets) | set(old_targets) | set(targets)):
        if path.is_relative_to((root / "entries").resolve()) or path.is_relative_to((root / "archive").resolve()) or path in {(root / "config.json").resolve(), (root / ".write.lock").resolve()}:
            raise RuleError(f"原生入口不能指向规则源文件或内部配置：{path}")
        current = read(path)
        replacement = body if path in targets else ""
        if targets.get(path) == "import":
            before, after, _ = split_block(current, scope)
            reference = "@AGENTS.md" if path.parent == project.resolve() else "@" + str(project / "AGENTS.md").replace(" ", "\\ ")
            accepted = {reference, "@./AGENTS.md"} if reference == "@AGENTS.md" else {reference}
            existing = any(outside and line.strip() in accepted for line, outside in headings(before + after))
            replacement = reference if body and not existing else ""
        updated = replace_block(current, scope, replacement)
        if updated is None and current is not None and path in linked_targets:
            # 真实共享文件即使只剩空白也保留，避免使原生入口链接悬空。
            updated = ""
        # 保守检查单文件体积，不宣称覆盖宿主所有上下文预算。
        if path in targets and updated and len(updated.encode("utf-8")) > 24000:
            raise RuleError(f"原生入口超过保守的 24000 字节上限：{path}；请先整理已有内容")
        if updated != current:
            plans[path] = updated
    return plans


def expected(args, text):
    if text is None:
        if args.expect:
            raise RuleError("规则不存在，无法满足 --expect 版本")
    elif not args.expect or args.expect != digest(text):
        raise RuleError("已有规则需要匹配的 --expect；版本不一致时重新 show 并审阅差异")


def make_plan(args, home, project, root):
    scope = args.scope
    active = records(root)
    archived = records(root, True)
    first_put = args.command == "put" and args.harness
    old = config(root, required=args.command != "configure" and not first_put)
    new = old
    plans = {}
    if first_put:
        names = sorted(set(args.harness))
        if old and names != old["harnesses"]:
            raise RuleError("已有接入配置；改变工具选择请使用 configure")
        if not old:
            new = {"version": 1, "harnesses": names, "budget": BUDGET}
            plans[root / "config.json"] = json.dumps(new, ensure_ascii=False, indent=2) + "\n"
    if args.command == "configure":
        names = args.harness
        if "none" in names and names != ["none"]:
            raise RuleError("none 不能和其他工具同时选择")
        new = {"version": 1, "harnesses": sorted(set(names) - {"none"}), "budget": args.budget}
        if args.budget <= 0:
            raise RuleError("budget 必须为正整数")
        plans[root / "config.json"] = json.dumps(new, ensure_ascii=False, indent=2) + "\n"
    elif args.command == "put":
        if not new["harnesses"]:
            raise RuleError("尚未接入任何工具；先 configure --harness <工具>")
        if args.id in archived:
            raise RuleError("同名规则已归档；先 restore 或使用另一个标识")
        expected(args, active.get(args.id))
        content = read(Path(args.file))
        if content is None:
            raise RuleError(f"草稿不存在：{args.file}")
        parse_rule(args.id, content)
        active[args.id] = content
        plans[root / "entries" / f"{args.id}.md"] = content
    elif args.command in ("archive", "restore", "delete"):
        use_archive = args.command == "restore" or (args.command == "delete" and args.archived)
        source = archived if use_archive else active
        if args.id not in source:
            raise RuleError(f"规则不存在：{scope}/{args.id}")
        expected(args, source[args.id])
        source_path = root / ("archive" if use_archive else "entries") / f"{args.id}.md"
        if args.command != "delete":
            dest = active if use_archive else archived
            if args.id in dest:
                raise RuleError("目标位置已有同名规则，不覆盖")
            dest[args.id] = source[args.id]
            plans[root / ("entries" if use_archive else "archive") / f"{args.id}.md"] = source[args.id]
        del source[args.id]
        plans[source_path] = None
    overlap = set(active) & set(archived)
    if overlap:
        raise RuleError("有效库与归档存在同名规则，请按原操作核对并保留正确位置：" + ", ".join(sorted(overlap)))
    plans.update(native_plan(scope, root, active, old, new, home, project))
    result = {}
    for path, value in plans.items():
        current = read(path)
        for parent in path.parents:
            if parent.exists() and not parent.is_dir():
                raise RuleError(f"父路径不是目录：{parent}")
        if current != value:
            result[path] = (current, value)
    return result, legacy_keys(active)


def preview(plans):
    for path, (old, new) in plans.items():
        print("".join(difflib.unified_diff((old or "").splitlines(True), (new or "").splitlines(True), fromfile=str(path), tofile=str(path))), end="")
    if not plans:
        print("无变更。")


def atomic_write(path, text):
    if text is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, name = tempfile.mkstemp(prefix=".retrospective-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(text.encode("utf-8"))
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def mutate(args, home, project, root):
    plans, legacy = make_plan(args, home, project, root)
    if args.dry_run:
        preview(plans)
        if legacy:
            print("旧格式待迁移，未加载：" + ", ".join(legacy))
        return
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".write.lock"
    if lock_path.is_symlink():
        raise RuleError("锁文件不能是软链接")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        plans, legacy = make_plan(args, home, project, root)
        completed = []
        try:
            for path, (before, after) in plans.items():
                if read(path) != before:
                    raise RuleError(f"执行期间文件被修改：{path}")
                atomic_write(path, after)
                completed.append(str(path))
        except (OSError, RuleError) as error:
            raise RuleError(f"更新中断，可能部分更新；已完成：{completed}。运行 doctor 检查，先核对源文件状态，再用 sync 恢复入口。原因：{error}") from error
    for path in completed:
        print(f"已更新：{path}")
    print("文件与入口同步完成；宿主实际加载请在新会话验证。" if completed else "文件与入口已一致。")
    if legacy:
        print("旧格式待迁移，未加载：" + ", ".join(legacy))


def queries(args, roots):
    matches = []
    for scope, root in selected(args, roots).items():
        for key, content in records(root, args.archived).items():
            path = root / ("archive" if args.archived else "entries") / f"{key}.md"
            if args.command == "show" and key != args.id:
                continue
            if args.command == "search":
                terms = args.terms
                if any(not term.strip() for term in terms):
                    raise RuleError("关键词不能为空")
                if not any(term.casefold() in (key + "\n" + content).casefold() for term in terms):
                    continue
            matches.append((scope, key, path, content))
    if args.command == "show":
        if not matches:
            raise RuleError("规则不存在")
        if len(matches) > 1:
            raise RuleError("两级库存在同名规则，请用 --scope 明确选择")
    for scope, key, path, content in matches:
        print(f"{scope}/{key}\tsha256={digest(content)}\t{path}")
        if args.command == "show":
            print(content, end="" if content.endswith("\n") else "\n")
        elif args.command == "search":
            for number, line in enumerate(content.splitlines(), 1):
                if any(term.casefold() in line.casefold() for term in args.terms):
                    print(f"  {number}: {line}")
    if not matches:
        print("暂无匹配规则。")


def doctor(args, home, project, roots):
    issues = 0
    for scope, root in selected(args, roots).items():
        try:
            rules = records(root)
            overlap = set(rules) & set(records(root, True))
            if overlap:
                raise RuleError("有效库与归档存在同名规则，需按原操作核对保留位置：" + ", ".join(sorted(overlap)))
            cfg = config(root, required=False)
            if cfg is None:
                if rules:
                    raise RuleError("已有规则但尚未接入原生入口")
                print(f"{scope}：空库，尚未接入。")
                continue
            plan = native_plan(scope, root, rules, cfg, cfg, home, project)
            if plan:
                raise RuleError("入口与源文件不一致：" + ", ".join(str(p) for p in plan))
            legacy = legacy_keys(rules)
            print(f"{scope}：文件一致；工具={','.join(cfg['harnesses']) or '未接入'}，新格式规则={len(rules) - len(legacy)}。宿主加载尚需实际验证。")
            if legacy:
                print(f"{scope}：旧格式待迁移，未加载：" + ", ".join(legacy))
        except (OSError, ValueError, RuleError) as error:
            issues += 1
            print(f"{scope}：{error}", file=sys.stderr)
    return 1 if issues else 0


def parser():
    cli = argparse.ArgumentParser(description="管理全局与项目复盘规则，生成原生指令入口。")
    sub = cli.add_subparsers(dest="command", required=True)
    for name in ("list", "search", "show", "configure", "put", "archive", "restore", "delete", "sync", "doctor"):
        p = sub.add_parser(name)
        writing = name in ("configure", "put", "archive", "restore", "delete", "sync")
        p.add_argument("--scope", choices=("global", "project") if writing else ("global", "project", "all"), required=writing, default=None if writing else "all")
        p.add_argument("--project", help="显式指定项目绝对根目录")
        if name in ("list", "search", "show", "delete"):
            p.add_argument("--archived", action="store_true")
        if name == "search":
            p.add_argument("terms", nargs="+", help="任意词命中，按字面忽略大小写")
        if name in ("show", "put", "archive", "restore", "delete"):
            p.add_argument("id")
        if writing:
            p.add_argument("--dry-run", action="store_true")
        if name in ("put", "archive", "restore", "delete"):
            p.add_argument("--expect", help="show 输出的源文件 SHA-256")
        if name == "put":
            p.add_argument("--file", required=True, help="已审阅的规则草稿")
            p.add_argument("--harness", nargs="+", choices=HARNESSES, help="首次保存时同时接入，支持完整 dry-run 预览")
        if name == "configure":
            p.add_argument("--harness", nargs="+", required=True, choices=HARNESSES + ("none",))
            p.add_argument("--budget", type=int, default=BUDGET)
    return cli


def main():
    args = parser().parse_args()
    try:
        if getattr(args, "id", None) and not ID.fullmatch(args.id):
            raise RuleError("规则标识必须为小写英文或数字，使用连字符分词")
        if args.command == "search" and any(not term.strip() for term in args.terms):
            raise RuleError("关键词不能为空")
        home, project, roots = locations(args)
        if args.command in ("list", "search", "show"):
            queries(args, roots)
        elif args.command == "doctor":
            return doctor(args, home, project, roots)
        else:
            mutate(args, home, project, roots[args.scope])
        return 0
    except (RuleError, OSError, ValueError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
