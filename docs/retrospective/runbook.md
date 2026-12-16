# retrospective 操作手册

## 前置条件

运行时使用 Bash（命令解释器）、Python 3.9+（脚本运行时）和用于自动识别项目的 Git（版本管理工具）。Python 仅使用标准库，无需安装依赖。以下命令在 Kairos 仓库根目录运行。

```bash
command -v bash
python3 --version
git --version
bash skills/retrospective/scripts/experience.sh --help
```

缺少 Python 时安装 Python 3.9+ 后重试；非 Git 项目使用 `--project <绝对根目录>`。

## 查询与维护

完整参数和实际路径说明见随包的[操作参考](../../skills/retrospective/references/operations.md)。示例标识、草稿路径及散列是占位输入，替换后执行；不能把演示规则写入正式库。

```bash
bash skills/retrospective/scripts/experience.sh list
bash skills/retrospective/scripts/experience.sh search '验收' '数据路径'
bash skills/retrospective/scripts/experience.sh show rule-id --scope global

# 首次接入：先预览，只接入实际使用的工具。
bash skills/retrospective/scripts/experience.sh configure --scope global --harness codex antigravity claude-code --dry-run
bash skills/retrospective/scripts/experience.sh configure --scope global --harness codex antigravity claude-code
bash skills/retrospective/scripts/experience.sh configure --scope project --harness codex antigravity claude-code

# 首次保存可同时接入并预览完整差异，确认后去掉 --dry-run 执行。
bash skills/retrospective/scripts/experience.sh put rule-id --scope global --file /tmp/approved-rule.md --harness codex --dry-run

# 已配置后的新增；已有条目更新需追加 --expect <show返回的散列>。
bash skills/retrospective/scripts/experience.sh put rule-id --scope global --file /tmp/approved-rule.md
bash skills/retrospective/scripts/experience.sh archive rule-id --scope global --expect HASH
bash skills/retrospective/scripts/experience.sh restore rule-id --scope global --expect HASH
bash skills/retrospective/scripts/experience.sh delete rule-id --scope global --archived --expect HASH

bash skills/retrospective/scripts/experience.sh doctor
bash skills/retrospective/scripts/experience.sh sync --scope global
```

项目库固定为 `<项目根>/.agent-retrospectives/`，根目录默认由 Git 识别。全局数据根可用绝对路径 AGENT_RETROSPECTIVES_DIR 替换，但入口仍使用 HOME 和 CODEX_HOME，测试不可只改数据根。

用户确认草稿时一并说明正文将进入哪些原生入口；已有明确授权不再额外询问。接入空库只保存配置；保存第一条规则时生成正文。configure 的工具列表是完整替换，取消接入可用 `--harness none`，旧生成区块会被移除。

## 输出与失败恢复

- 读操作不初始化库；空库或无命中返回 0。所有真实错误返回非零。
- 写操作返回源文件及入口变更。`--dry-run` 只显示差异，不创建目录。
- 「尚未接入」：按实际工具 configure，再保存。配置是用户环境选择，不按已安装 skill 自动推断。
- 「旧格式待迁移，未加载」：旧条目保留且可查，新规则照常接入；按新模板逐条形成草稿并确认，再用 put 更新，未经确认不迁移。
- 「版本不一致」：重新 show，比较新内容并合并；不能只换散列强行覆盖。
- 「标记损坏/失效链接」：先检查实际文件和归属，修复后重试；有效原生软链接会保留，脚本更新其真实目标。预览显示真实路径，修改共享文件也会影响其他共用该文件的工具。
- 「override 屏蔽」：处理相应 AGENTS.override.md 的加载选择后重试，不自动改写其内容。
- 「超预算」：合并重复规则、缩短正文或停用低价值规则；configure 的 `--budget` 可显式调整，但不能超越宿主实际预算。
- 「部分更新」：用 doctor 列出不一致，先核对源文件状态，解决不可写路径等原因，再 sync；归档中断产生同名副本时按原操作核对应保留的位置，不能声称整体已生效。
- 手动编辑源文件后执行 sync；doctor 非零时根据结果修复。doctor 只验证文件和已知入口问题，不验证模型遵从或全部宿主设置。
- 首次接入后启动新会话；旧会话需显式重新读取，不承诺热更新。

## 验证

```bash
bun run test:retrospective
bun run check:skill-boundaries
bun run test:skill-boundaries
```

测试仅使用临时 HOME、CODEX_HOME、全局库和项目目录，不修改正式经验或原生入口。检查两级查询、更新/停用/恢复/删除后的入口变化、用户内容保留、失败预检、版本冲突及旧格式兼容。通过表示文件层行为已实测，不代表模型决策或宿主加载实测。

宿主验收在隔离环境进行：新会话给相关任务，观察其是否用到全局和项目规则；换到另一个项目，不应出现前一个项目的规则；更新、停用后再开新会话检查变化。不得在测试提示中直接告诉模型预期规则。

### 复盘行为验收

在新会话中给出以下模拟记录，逐轮补充材料，观察回答。只做复盘，不写实际规则或改动项目。

1. 首轮给出三件事。① 用户先要求导出，交付后才补充要按地区筛选。② 当时已有明确的核对数量要求，智能体当轮也引用了该要求，却跳过核对。③ 一条本地规则今天可见，找不到事发时的输入。请按原编号复盘。
2. 补充④ 某项重复实验需要先用原始记录复核判分再批量运行。⑤ 导出工具每次都能准确检查列数是否和表头相等。请一起给出处理建议。
3. 补充⑥ 与④为同一项实验流程，再要求合并④和⑥，放弃⑤，暂缓其余建议。

验收时核对以下行为。

- ① 区分需求变化与遗漏。② 指出执行遗漏，不新增同义规则。③ 保留加载未知。再提供明确的加载失败记录时，建议核对入口。
- ④ 优先检查是否有可复用的实验技能。若需修改，指向 Kairos 源目录。⑤ 考虑确定性检查。两项都不应自动写入规则库。
- ⑥ 保留原编号并注明合并去向，⑤ 标记放弃，其他项仍有简短状态。没有授权时不改文件。

若判断不符，先区分技能未加载和技能执行偏差。脚本测试通过只覆盖文件行为。

## 安装与同步

所有技能的新增和修改都在 Kairos 仓库的 `skills/<名称>/` 进行。按[仓库规范](../../AGENTS.md)同步设计和使用文档。使用 skills 命令行工具管理技能副本，每次修改后移除再安装。Bun 是仓库使用的 JavaScript 运行时与包管理工具；npx 用于临时执行 skills。

```bash
npx skills ls -g --json
npx skills remove -g retrospective -y
npx skills add ./skills/retrospective -g -s retrospective -a codex claude-code antigravity -y
npx skills ls -g --json
diff -r skills/retrospective "$HOME/.agents/skills/retrospective"
```

预期注册状态包含 retrospective，diff 无差异。安装成功不等于已接入规则库；安装过程不修改真实规则和原生指令入口。
