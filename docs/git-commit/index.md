# git-commit

## 概述

在目标仓库拟写提交信息、规划提交或执行本地提交。参见[拆分取舍](design.md#关键取舍)和[技能指令](../../skills/git-commit/SKILL.md)。

## 文件结构

```text
skills/git-commit/SKILL.md
docs/git-commit/
├── design.md
└── index.md
```

## 工作流程

1. 在目标仓库根目录按用户指定的范围运行 `git status --short -uall`、`git diff` 和 `git diff --cached`，逐一查看范围内的新文件。
2. 同一意图的变更一起提交，默认不拆同一文件。按约定式提交拟写中文标题，例如 `fix(archive): 保留无法归类的消息原文`。只要求拟稿或计划时返回文本即可。
3. 明确要求提交且范围清晰时，用 `git add -- <路径>` 暂存本组完整文件。执行 `git diff --cached`，确认仅含本组变更并按项目要求验证。若已有无关暂存或文件混有范围外改动，先隔离，不能安全隔离时保留现场并说明原因。
4. 用 `git commit -m "<标题>"` 提交，运行 `git log -1 --oneline` 和 `git status --short` 核对提交和剩余变更。失败时停止并报告原因。仅在明确要求时推送。

## 当前进度

- [x] 统一拟稿、计划和提交的范围判断。
- [x] 移除按文件类别拆分及固定确认流程。

## 已知问题

差异命令不展示未跟踪文件的正文。只看文件名无法确认它是否属于本次提交。
