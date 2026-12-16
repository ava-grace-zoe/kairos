# 两级规则库操作

## 路径与运行

将 `SKILL_DIR` 设为本次 SKILL.md 所在绝对目录，例如安装后的 `/Users/example/.agents/skills/retrospective`，示例用户名不能直接照抄。

```bash
bash "$SKILL_DIR/scripts/experience.sh" --help
```

全局库默认为 `$HOME/.agent-retrospectives`，可由绝对路径 AGENT_RETROSPECTIVES_DIR 替换；项目库为 Git（版本管理工具）识别的根目录下 `.agent-retrospectives`。所有命令可追加 `--project <绝对根目录>` 指定项目，包括非 Git 目录。没有项目时读操作只查全局，项目写入报错。

两个库都有 entries、archive 和 config.json。`.write.lock` 是写操作使用的内部锁文件，不是规则。查询不初始化目录。测试必须同时隔离 HOME、CODEX_HOME 和数据根，不能只改 AGENT_RETROSPECTIVES_DIR：它不会改变原生指令入口。

## 只读

```bash
bash "$SKILL_DIR/scripts/experience.sh" list
bash "$SKILL_DIR/scripts/experience.sh" search '现象' '机制'
bash "$SKILL_DIR/scripts/experience.sh" show rule-id --scope global
bash "$SKILL_DIR/scripts/experience.sh" list --scope project --archived
bash "$SKILL_DIR/scripts/experience.sh" show rule-id --scope project --archived
```

- 默认两级；可选 `--scope global|project|all`。两级同名时 show 要求明确 scope。
- search 为任意词命中，字面匹配且忽略大小写；查以 `-` 开头的词时在词前加 `--`，并把选项放在 `--` 前。没有关键词或空白关键词报错。
- 输出包含范围/标识、完整 SHA-256（安全散列算法，用于校验版本）及源文件路径；show 同时给出原文。search 给出命中行，应用前再 show。
- `--archived` 只查询归档，默认只查询有效条目。旧格式也可读。
- 空库/无命中退出 0；参数、路径或读取错误非零，不能把错误解释成不存在经验。

## 配置原生加载入口

用户授权保存时，一并说明正文会写入的原生入口。只选择实际使用的工具；已有配置无需每次重做。

```bash
bash "$SKILL_DIR/scripts/experience.sh" configure --scope global --harness codex antigravity claude-code --dry-run
bash "$SKILL_DIR/scripts/experience.sh" configure --scope global --harness codex antigravity claude-code
bash "$SKILL_DIR/scripts/experience.sh" configure --scope project --harness codex antigravity claude-code
```

工具名可以只提供一个或两个。列表完整替换已有选择；`--harness none` 取消该级接入并清理旧生成区块，保留规则原文。configure 自动同步已有规则；空库只保存配置，不创建空的原生入口。

| 工具 | 全局入口 | 项目入口 |
| --- | --- | --- |
| codex | `$CODEX_HOME/AGENTS.md`，默认 `$HOME/.codex/AGENTS.md` | `<项目根>/AGENTS.md` |
| antigravity | `$HOME/.gemini/GEMINI.md` | `<项目根>/AGENTS.md` |
| claude-code | `$HOME/.claude/CLAUDE.md` | `<项目根>/CLAUDE.md` 中导入 `@AGENTS.md` |

项目规则仅生成一次到 AGENTS.md。接入 Claude Code 时保留已有 CLAUDE.md 内容，有独立一行的 `@AGENTS.md` 或 `@./AGENTS.md` 就不重复添加；否则在管理区块导入整个项目 AGENTS.md，让原有项目指令继续可见。

原生文件使用 `<retrospective scope="global">…</retrospective>` 或 `<retrospective scope="project">…</retrospective>` 包裹生成内容。只替换对应范围的区块，保留标签外的内容。兼容旧 start/end 注释区块，下次 sync 或其他写操作自动转换；同范围新旧区块并存、重复、嵌套或不完整时先报错，不猜测应保留哪个。

有效原生软链接会保留，写入真实目标，多个入口共用目标时只更新一次；预览显示真实路径，应同时说明共享文件的影响。目标只剩空白时仍保留被链接的真实文件，避免悬空链接。普通生成文件若只剩空白则删除。

## 保存和修改

文件标识使用小写英文或数字及连字符，不含路径或日期。按 `assets/entry.md` 生成 UTF-8（Unicode 文本编码）草稿，含「规则正文」「通用示例」「依据与验证状态」三个非空章节。正文必须把适用条件和关键边界写全，不能放在不会加载的示例里。

```bash
# 首次保存：一条命令预览配置、规则和原生入口，确认后去掉 --dry-run 执行。
bash "$SKILL_DIR/scripts/experience.sh" put rule-id --scope global --file /tmp/approved-rule.md --harness codex --dry-run

# 已配置后的新增；先预览同样不会写文件。
bash "$SKILL_DIR/scripts/experience.sh" put rule-id --scope global --file /tmp/approved-rule.md --dry-run
bash "$SKILL_DIR/scripts/experience.sh" put rule-id --scope global --file /tmp/approved-rule.md

# 更新已有条目：HASH 替换为刚才 show 返回的完整散列。
bash "$SKILL_DIR/scripts/experience.sh" put rule-id --scope project --file /tmp/approved-rule.md --expect HASH
```

用宿主的文件编辑工具制作草稿，或使用带引号的 heredoc（多行文本输入）；不能把规则文本插入会执行命令替换的 shell 字符串。更新保留创建时间、修改更新时间，不扩大已批准内容。

put 自动同步已接入工具。首次可用 --harness 同时接入，避免预览依赖已经写入配置；未配置又未提供工具选择时拒绝保存。已有配置的工具选择变更使用 configure，put 不隐式改变。同名规则若已归档，先 restore，不另造有效副本。写入已有条目要求正确版本；散列冲突时重新阅读、比较并合并，不能只更新 HASH。

## 停用、恢复、删除

```bash
bash "$SKILL_DIR/scripts/experience.sh" archive rule-id --scope global --expect HASH
bash "$SKILL_DIR/scripts/experience.sh" restore rule-id --scope global --expect HASH
bash "$SKILL_DIR/scripts/experience.sh" delete rule-id --scope project --expect HASH
bash "$SKILL_DIR/scripts/experience.sh" delete rule-id --scope project --archived --expect HASH
```

所有操作自动同步入口。archive 从 entries 移到 archive；restore 反向移动；delete 删除指定位置原文。HASH 对应源文件，恢复或删除归档前用 show --archived。目标已有同名条目时报错，不覆盖。常规停用用归档，明确要求彻底删除才用 delete。

## 检查与恢复

```bash
bash "$SKILL_DIR/scripts/experience.sh" doctor
bash "$SKILL_DIR/scripts/experience.sh" sync --scope project --dry-run
bash "$SKILL_DIR/scripts/experience.sh" sync --scope project
```

- 所有写命令支持 `--dry-run`；输出源文件和入口差异，不创建目录。写成功报告更新路径；无变更报告一致。
- 手工修改源文件后运行 sync。doctor 只读比较当前两级配置、源文件和入口；不一致返回非零。它不检测全部宿主设置，也不替代实际会话验收。
- 缺少「规则正文」的旧条目仍可查询，输出明确列出「旧格式待迁移，未加载」，不阻塞新规则。逐条展示迁移草稿并确认，再用 put 更新，不能让旧格式混入常驻指令。已有「规则正文」却缺少其他必需章节的条目仍报错，不把损坏的新格式当成旧格式跳过。
- 默认每级正文预算 12000 字节，可通过 configure --budget 调整。生成后单个原生文件超过 24000 字节也会报错；这是保守检查，不代表宿主总预算。先精简、合并或停用，不静默截断。
- 非空 Codex AGENTS.override.md 屏蔽同级入口时报错。先检查加载选择，不自动改写 override。
- 失效或循环的原生链接、重复或不完整标记、异常目录都会报错。规则源文件不接受软链接；原生入口也不能指向规则原文或内部配置，避免生成内容覆盖来源。先核对真实文件和归属，再处理。
- 同级写操作用锁协调，单文件原子替换；跨文件无事务保证。中途失败报告已完成路径及可能部分更新，用 doctor 定位。若移动中断导致有效库与归档同名，先按已授权的原操作核对内容和应保留的位置，清理多余副本，再 sync 恢复入口。外部编辑器不受锁约束，写前还会比较已读内容。
- 语义冲突、是否已获确认、是否值得提升为全局由 agent 判断，脚本不替用户批准内容。
- 同步只保证文件更新。旧会话不保证刷新；新会话仍需验证宿主加载。远程运行环境需单独提供规则，不会自动读取本机个人目录。
