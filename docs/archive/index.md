# Archive（会话归档）

## 概述

准备清理本地会话时，先独立保存双方发言、工具文字记录、本人上传和智能体交付的文件。支持 Codex、Google Antigravity 命令行（`agy`）和桌面端（`antigravity`）、DeepSeek Harness（`dsh`）的本地会话。先看[安装与使用](runbook.md#安装与使用)。

| 目标 | 阅读入口 |
|---|---|
| 用 `$archive` 归档一条会话或读回档案 | [技能入口](runbook.md#技能入口) |
| 判断哪些材料保留、哪些省略 | [保留范围](design.md#什么要留下) |
| 从项目找会话、看附件或迁移旧档案 | [按项目浏览和重建](runbook.md#按项目浏览和重建) |
| 了解存储结构和后续读取方式 | [数据与接口](design.md#数据与接口) |
| 复核本机宿主、数据结构和容量依据 | [只读核对](runbook.md#本机证据与只读核对) |
| 选择来源与核对存储格式 | [Codex](runbook.md#codex) · [agy 与桌面端](runbook.md#agy) · [dsh](runbook.md#dsh) |
| 理解实际命令和退出码 | [命令契约](runbook.md#安装与使用) · [异常处置](runbook.md#异常与智能体接手) |
| 在新旧版本验证保留范围 | [首版验收](runbook.md#首版验收) |

## 文件结构

```text
skills/archive/SKILL.md      手动调用入口
skills/archive/agents/openai.yaml  禁止隐式调用
scripts/kairos-archive       可执行入口
scripts/archive/             main.py、model.py、store.py、views.py、history.py、evidence.py、codex.py、agy.py、dsh.py
tests/archive/test_archive.py  隔离回归
docs/archive/
├── design.md    目标、保留策略、格式与风险
├── index.md     任务入口和进度
└── runbook.md   本机证据、适配、故障处理与验收
```

## 工作流程

1. 本人指定宿主及会话范围，智能体调用程序扫描、预估占用并查看缺口。
2. Codex 先按会话索引和历史边界补齐共享前缀。程序只读提取，分开压缩对话与工具记录，按文件内容去重，逐份回读核对。
3. 报告异常时保留来源。智能体按样本定位、修复并重测。涉及新的信息取舍由本人决定。
4. 本人确认归档范围后自行处理原件。以后凭清单路径读取会话，或导出对话和附件。

## 当前进度

- [x] 按项目和快照浏览，按内容识别附件扩展名，支持旧库重建
- [x] 在原消息中显示可打开的附件路径、大小和来源，导出时保留相对路径
- [x] 明确首版范围、独立档案与异常处理契约
- [x] 记录 Codex 容量试算以及 agy 本地目录与数据库结构
- [x] 解码 agy 事件，完成各宿主的[只读试跑](runbook.md#只读试跑结果)与隔离回归测试
- [ ] 对照真实会话逐项验证各宿主的上传、交付及版本识别
- [x] 分开处理 Antigravity 命令行和桌面记录，读取会话目录内的上传附件与完整工具输出，按版本选择 dsh 日志
- [x] 实现 Codex 共享历史引用、按截止位置补齐、离线展开、按原因归并智能体任务
- [x] 增加手动入口 `$archive`，直接调用本机 `kairos-archive`
- [x] 实现命令行程序、适配器、档案读写和校验
- [ ] 用各宿主的独立样本完成离线验收并测量净占用

## 已知问题

体积试算不含最终的附件集合。只有路径时无法证明文件仍是原交付版本。宿主升级即使不改变字段名，也可能改变字段含义。通过校验仍不等于可以在原宿主恢复运行。
