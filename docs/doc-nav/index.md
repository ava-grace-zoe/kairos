# doc-nav

## 概述

从读者的任务入口检查本地链接、标题锚点和手册可达性。适合给已有仓库做只读体检，也可以把检查接入项目。先看[维护规范](../../skills/doc-nav/assets/navigation.md)和[设计取舍](design.md)。

安装后可在新的 Codex 会话中使用。

- `$doc-nav 只检查这个仓库，列出从任务入口找不到的文档。`
- `$doc-nav 接入这个项目，沿用已有导航，把检查加入现有验证命令。`

## 文件结构

```text
skills/doc-nav/
├── SKILL.md
├── agents/openai.yaml
├── assets/
│   ├── navigation.md
│   └── section.md
└── scripts/
    ├── kairos-doc-nav
    ├── project.py
    └── docs_lint.py
docs/doc-nav/
├── design.md
└── index.md
tests/doc-nav/test_docs_lint.py
```

## 工作流程

### 一次安装

安装 Skill 需要 Node.js，运行命令需要 uv。在 Kairos 根目录运行，确保 `~/.local/bin` 在 PATH 中。已有同名命令时先确认来源。只使用命令行也可以直接运行仓库里的 `skills/doc-nav/scripts/kairos-doc-nav`。

```bash
npx skills add ./skills/doc-nav -g -s doc-nav -a codex -y
mkdir -p ~/.local/bin
ln -s ~/.agents/skills/doc-nav/scripts/kairos-doc-nav ~/.local/bin/kairos-doc-nav
kairos-doc-nav --version
```

### 在目标项目里使用

```bash
kairos-doc-nav check --tree
kairos-doc-nav init --dry-run
kairos-doc-nav init
kairos-doc-nav check --tree
```

`check` 只读，未接入时也能运行。`check`、`init` 和 `update` 都接受一个可选的项目根目录。接入前应已有 README.md 或用 `--entry` 指定现有入口。首次运行需要 uv 下载依赖。根入口默认为 README.md，任意页面的“任务入口”及子章节都可继续导航。用 `--entry` 改起点，用可重复的 `--nav '文件#锚点'` 指定导航区，省略锚点表示整页。用 `--exclude` 排除目录或文件。下面是已有 Forge 工作区的接入预览。

```bash
kairos-doc-nav init ./my-workspace --dry-run --guide docs/standards/documentation.md \
  --nav README.md --nav 'docs/index.md#工作流程' \
  --nav docs/projects/index.md --exclude docs/templates
```

默认接入只涉及两处。已有这两个文件时不新增文件。

- `AGENTS.md` 增加一句维护提示，指向规范章节并给出验证命令。文件不存在时会创建。
- 根入口（默认 `README.md`）增加“文档导航约定”小节和任务链接。若已有专用规范，用 `--guide 路径` 把小节放在那里，根入口只在缺少链接时补登记。

在标记外维护项目自己的规则。运行 `kairos-doc-nav guide` 可查看完整规范与范例。版本和显式偏离默认值的检查参数放在 AGENTS.md 的 doc-nav 注释中，两段内容的校验值放在规范小节的注释中。普通项目不需要维护配置。检查时同名参数可临时覆盖，永久调整可修改注释中的 `check` 选项后复查。不要移除标记或修改校验值。

开发期间已接入独立清单的项目继续使用原来的 `.doc-nav/manifest.json`、项目指南和通用规范，升级保留现有布局。

CI 可从固定版本的 Kairos 检出目录直接运行 `"$KAIROS_ROOT/skills/doc-nav/scripts/kairos-doc-nav" check "$PROJECT_ROOT"`，两个变量分别指向 Kairos 和目标项目根目录。

### 升级

先按[本地安装说明](../../AGENTS.md#skill-本地调试与部署skills-cli)更新全局 doc-nav Skill。命令软链接会使用新副本。项目升级只使用已安装的模板。

```bash
kairos-doc-nav update --dry-run
kairos-doc-nav update
kairos-doc-nav check
```

若本地改过受管内容，先检查输出的差异。把要保留的部分移到项目指南或 AGENTS.md 标记外，再恢复受管部分到上次提交的原文或与新版完全一致。复跑预览后再更新。删除标记或受管文件时需先从版本控制恢复。命令不会自动重建已删除的项目导航。

检查发现断链、失效锚点或不可达文档时返回 1。配置、读取或受管内容冲突返回 2。超过 `--max-depth`（默认 3）或从模块入口找不到时只警告，只有警告也返回 0。根入口深度为 0。行号定位到链接所在段落或表格行。

## Kairos 的导航约定

沿用[维护规范](../../skills/doc-nav/assets/navigation.md)的单一来源和按任务登记原则。根 README 的“可用 Skills”表格负责链接到各技能的入口。每个 `docs/<技能名>/index.md` 在“概述”里链接其设计、讨论、验证或操作手册。其他章节只是普通引用。

在根目录运行 `bun run check:docs --tree`。命令通过 `--nav 'docs/*/index.md#概述'` 选择同层的所有技能入口。模板、技能分发包、测试和 MCP 实现不属于项目手册，排除在导航图外。检查器的回归测试用 `bun run test:docs`。

## 当前进度

- [x] 检查导航与本地 Markdown 链接，支持集中安装和只读体检。
- [x] Kairos 项目文档接入，验证默认零新增文件、旧版兼容、更新冲突和 Forge 工作区。

## 已知问题

- 扫描 Git 已跟踪和未忽略的新文件。非 Git 目录递归扫描，跳过常见依赖与构建目录。仅处理 UTF-8 的 .md 文件。AGENTS.md 和 CLAUDE.md 检查链接但不要求从任务入口可达。`--exclude` 可重复指定相对文件或目录，排除内容不解析，只验证指向它的链接路径。
- 解析 Markdown 链接、图片及标题，支持表格和引用式链接。跳过外部地址和原始 HTML。指向仓库外的本地链接报错。以 / 开头的路径按项目根解释。目录链接只校验存在性，导航请直接链接文件。
- 结构通过后仍需检查命令和语义，可结合 [agent-facing-design](../agent-facing-design/index.md) 做任务走查。
