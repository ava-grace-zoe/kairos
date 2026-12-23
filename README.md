# Kairos

个人 **Agent Skills** 仓库 —— 一个用于扩展 AI 编程助手能力的工具箱。

## 项目结构

```
skills/              Agent Skills（遵循开放 Agent Skills 规范）
├── agent-facing-design/ 设计和审查面向 Agent 的工具与文档
├── doc-nav/         检查文档导航、章节锚点与孤儿文档
├── experiment/       设计对照实验，复核小样本的采集与判分后再扩跑
├── forge-workspace/  创建和扩展带文档、前后端、数据库及测试的完整工程
├── git-commit/       拟写提交信息或按意图提交变更
├── grill-me/         一次追问一个关键问题，检验已有判断
├── archive/          手动调用本地工具归档、校验和读取会话
├── personal-memo/    使用 SQLite 管理个人备忘录，支持分类、关键词和时间检索
├── progress-manager/ 保存/恢复会话工作进度
├── retrospective/    复盘会话，选择改进方式，维护全局与项目规则
└── test-standards/   测试规范参考文档（非独立 Skill）
```

## 安装 Skills

所有 Skills 遵循 [Agent Skills](https://github.com/vercel-labs/skills) 开放格式，可通过 `skills` CLI 安装。

安装全部 Skills：

```bash
npx skills add ava-grace-zoe/kairos
```

安装单个 Skill：

```bash
npx skills add ava-grace-zoe/kairos --skill progress-manager
```

安装后的触发方式取决于助手和技能的调用策略。在 Codex 中，使用 `$grill-me` 显式启动追问。

## 会话归档

[kairos-archive（会话归档工具）](docs/archive/index.md) · 读取 Codex、Google Antigravity 命令行（agy）与桌面端、DeepSeek Harness（dsh）的本地会话，按计划保存对话、工具文字和附件，报告未能核对的内容。

## 可用 Skills

| Skill | 说明 |
|-------|------|
| [`doc-nav`](docs/doc-nav/index.md) | 用 `kairos-doc-nav` 检查、接入和升级项目文档规范 |
| [`agent-facing-design`](docs/agent-facing-design/index.md) | 设计、审查和改进面向 Agent 的工具与文档 |
| [`archive`](docs/archive/index.md) | 用 `$archive` 归档、校验或读取指定会话。需先[安装本地归档工具](docs/archive/runbook.md#安装与使用) |
| [`experiment`](docs/experiment/index.md) | 设计和复核实验，用小样本验证对照条件、数据采集和判分，再决定是否扩大样本 |
| [`forge-workspace`](docs/forge-workspace/index.md) | 工程铸造：初始化 pnpm 全栈工作区，新增前端、后端或共享包；当前通过本地路径安装 |
| [`git-commit`](docs/git-commit/index.md) | 拟写提交信息、规划或执行本地提交 |
| [`grill-me`](docs/grill-me/index.md) | 通过逐轮追问检验假设、发现反例，澄清影响判断的关键取舍 |
| [`personal-memo`](docs/personal-memo/index.md) | 使用 SQLite 管理个人备忘录，默认存储在 `~/person.memo.db`，支持增删改查、分类和时间检索 |
| [`progress-manager`](docs/progress-manager/index.md) | 保存/恢复会话工作进度，用于"保存进度"或"恢复进度/继续上次工作"场景 |
| [`retrospective`](docs/retrospective/index.md) | 从会话证据区分执行遗漏、加载问题和规则缺口，建议合适的改进方式，支持维护并同步全局及项目规则 |

## 开发

维护项目文档时，先阅读[文档导航约定](docs/doc-nav/index.md#kairos-的导航约定)。在仓库根目录运行 `bun run check:docs` 检查导航，追加 `--tree` 查看最短路径。检查需要 uv。

需要 [Bun](https://bun.sh)。

```bash
# 安装全部本地 Skills
bun run link:dev
```

`skills` CLI 从本地路径安装时会复制 Skill 内容，修改 `skills/` 下的源文件不会自动更新已安装副本。每次修改后必须重新安装对应 Skill：

```bash
npx skills remove -g <skill-name> -y
npx skills add ./skills/<skill-name> -g -s <skill-name> -y
npx skills ls -g --json
```

最后一个命令用于验证 Skill 已重新注册；若安装仍使用旧内容，再次执行“移除 → 安装”。

### Forge Workspace 本地使用

模板和生成器一起存放在 `skills/forge-workspace/`，安装时一起复制。pnpm（performant npm，依赖包管理器）负责生成后的工程，Kairos 本身仍使用 Bun。

```bash
# 在 Kairos 根目录安装到 Codex 和 Claude Code
npx skills add ./skills/forge-workspace -g -s forge-workspace -a codex claude-code -y

# 也可直接从源码创建工程；目标目录须为空或不存在
bash skills/forge-workspace/scripts/workspace.sh init --target /tmp/my-product --name my-product

# 新增子项目
bash skills/forge-workspace/scripts/workspace.sh add --workspace /tmp/my-product --type react-app --name admin

# 维护者验证生成器和完整工程
bun install --frozen-lockfile
bun run test:forge
bun run test:forge:smoke
```

完整环境、安装后的入口、启动、版本恢复和失败处理见[操作手册](docs/forge-workspace/runbook.md)，实际运行结果见[验收记录](docs/forge-workspace/validation.md)。当前尚未发布远端版本标签，不能把上述本地可用状态理解为已可远端下载。

### 新增 Skill

在 `skills/` 下创建目录，包含 `SKILL.md` 文件：

```
skills/my-skill/
└── SKILL.md       # YAML frontmatter（name、description、version）+ 指令内容
```

## 许可

私有仓库，保留所有权利。
