# 适配、操作与验收

[返回归档入口](index.md) · [保留范围和档案格式](design.md)

## 本机证据与只读核对

2026-12-17 本机核对。以下命令可在任意目录运行。需要已安装的宿主、Python 3（脚本运行环境）及当前用户对自己记录的读取权限。只输出版本、帮助、数量、字段名，不输出会话正文。

```bash
codex --version
agy --version
agy conversations --help
python3 -B - <<'PY'
import os, sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

home = Path.home()
codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
for folder in ("sessions", "archived_sessions"):
    root = codex / folder
    print(folder, root.is_dir(), Counter(
        p.suffix for p in root.rglob("*.jsonl*")
        if p.is_file() and not p.is_symlink()
    ))
root = home / ".gemini/antigravity-cli"
dbs = [p for p in (root / "conversations").glob("*.db") if not p.is_symlink()]
print("agy", len(dbs), "brain", sum((root / "brain" / p.stem).is_dir() for p in dbs))
schemas = Counter()
for p in dbs:
    if any(Path(str(p) + suffix).exists() for suffix in ("-wal", "-journal")):
        print("存在事务文件，跳过本次静态结构检查")
        continue
    with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        schemas[tuple(r[1] for r in db.execute("pragma table_info(steps)"))] += 1
print(schemas)
PY
```

仅在数据库静止时使用上述静态结构检查。输出为空、路径不存在或数据库锁定时先核对账号、宿主、记录位置和活动状态。不要将无法读取报告为零会话。若本机没有名为 `codex` 或 `agy` 的可执行文件，记录版本未知，不代替用户安装、升级或启动会话。

### 只读试跑结果

2026-12-17 按会话头过滤 90 条自动审查记录后，全量只读提取 475 个 Codex 候选会话，重试 2 条后，3 条无提醒，472 条有普通提醒，提取异常 0 条。其中 4 条提示源中未找到工具返回，含当前运行中的会话。未批量写入真实档案。30 项隔离测试通过，覆盖[单条归档与重复运行](#单条归档与重复运行)。

#### 统一过滤前的基线

2026-12-17 使用第 3 版 Codex 适配器对同一批 565 条记录只读提取。3 条无提醒，516 条交给智能体检查，42 条为单列的自动审查记录。3 条历史会话各有一次工具请求未找到返回。另 1 条是正在执行排查的会话，全量跑时源有变化，单独重试时最后一次调用尚未返回。未批量写入真实档案。

上一版 210 条异常中，164 条改为技术提醒，42 条单列，4 条仍有告警。下表按触发会话数统计，同一会话可触发多项。

| 旧触发原因 | 数量 | 核对与处理 |
|---|---:|---|
| 界面事件或快照文字无法与正文配对 | 148 | 补存独立完成事件和快照内容，分别标明来源 |
| 压缩快照含附件 | 54 | 比较内容指纹，独有附件按引用保留 |
| 界面事件含图片块 | 50 | 核对同一发言，允许中间插入开发者指令 |
| 没有发言 | 42 | 核实为自动审查条目 |
| 工具输出缺调用编号 | 39 | 仅对已验证的宿主名称组合保留独立输出 |
| 请求和返回未配对 | 19 | 明确中断的轮次保留中断状态，其他缺口保留告警 |
| 未识别事件或内容类型 | 5 和 2 | 保存目标更新事件，工具过程音频保存类型、长度和指纹 |

27 项隔离测试通过。仅在压缩快照找到的材料可通过 `--include-context` 查看，真实界面与全部附件尚未逐条比对。技术提醒不表示内容已全部核实。

#### 第 2 版基线

2026-12-17 加入共享引用后，逐一核对本机 565 个会话入口和 623 个物理文件，80 处引用的解压后字节截止位置均与累计记录序号相符。按逻辑会话只读提取，3 个未触发提醒，352 个由智能体检查，209 个有提取风险，另 1 个在处理时变化，单独重试后也有提取风险。共 210 个需排查，不能由此推断真实丢失数量。此次没有写入真实档案。

19 项隔离测试通过，覆盖分叉与续段、索引选择、历史前缀复用、跨段工具配对、移走源副本后的独立读取及引用损坏。尚未逐条对照真实界面的附件与正文。

#### 旧版基线

2026-12-17 旧版按文件逐份解析，未写入真实会话档案。按每份记录的最高严重程度计数。

| 来源 | 文件数 | 未触发规则 | 仅有提醒 | 存在完整性风险 | 跳过 |
|---|---:|---:|---:|---:|---:|
| Codex | 623 | 1 | 368 | 196 | 58 |
| Google Antigravity（agy） | 44 | 0 | 33 | 11 | 0 |

上述统计按文件计算。Codex 本机索引有 565 个会话，另有 58 个分段文件。程序把分段编号当成会话编号而跳过，已通过索引和历史引用核对归属。37 个会话引用其他文件的历史。旧版未按引用边界拼接，未触发规则也不能证明会话完整。

只读复跑中，368 份仅有提醒的 Codex 文件中有 363 份来源版本未验证，其中 121 份仅触发版本提醒。其他触发项包括本地链接（164）、独立工具事件（128）、疑似环境指令（110）、上下文压缩（15）和继承历史（6），可重叠。智能体先按原因批量核对，只向用户提出需要做取舍的具体问题。真实附件逐项比对、离线恢复阅读与最终磁盘占用仍待验收。

### Codex

本机命令行程序报告 `0.178.0-alpha.5`。此前体积实验覆盖 `sessions/` 和 `archived_sessions/` 下 623 份记录，其中 541 份为 `.jsonl.zst`，82 份为 `.jsonl`。这是历史样本，当前安装版本不能代表所有写入版本。

1. 扫描指定根下两种文件，流式解压。用会话头核对标识，按解压后行号定位。重复标识要核对是否同一快照或分支，不凭文件名覆盖。版本证据按记录保存，不能只看当前客户端。
2. 从 `response_item.message` 核对角色、阶段及内容块，单独辨认宿主注入、用户附件和助手交付。保留中间发言。通过原始标识核对工具请求与返回，覆盖 `function_call`、`custom_tool_call` 及各自的输出和其他实际出现的调用类型。不能假设请求和返回一一相邻。
3. 对照 `event_msg`、`compacted` 与原始事件。先证明重复，再省略。识别 Base64（将二进制转为文本的编码）前须确认字段语义。禁止对全部正文做正则替换。对破损、截断或未知编码给出位置，不能把程序示例中的编码字符串删掉。
4. 测试普通与压缩副本的等价性、跨页长消息、工具中断、缺返回、仅单方发言、分支、粘贴图片和文件交付。此前 43 份未提取到对话的样本不直接算成功，需识别空会话与漏读。

**容量依据。** 此前在内存中逐会话按相同 Zstandard 压缩等级试算，单位为十进制 MB（兆字节）。扫描期间一份活动会话有增长。对话文字含时间、说话人和行号。所有方案使用同一批输入。

| 取材 | 压缩后合计 |
|---|---:|
| 双方可见文字 | 11.50 MB |
| 加工具基本信息 | 15.98 MB |
| 加完整调用参数，不含返回 | 31.35 MB |
| 加完整参数和返回，可解码图片换为指纹 | 109.32 MB |
| 加完整参数和返回，保留内嵌图片 | 908.63 MB |

表中后四种均相对第一行。全记录各层检出 8,779 段疑似图片编码，8,442 段通过解码与格式检查，去重后 2,883 份约 865 MB。另 337 段未通过解码。试算未验证所有附件归属，不能把 865 MB 当作必存附件量，也不能用 109.32 MB 代表最终档案大小。

### agy

本机 Google Antigravity 命令行工具 `agy` 报告版本 `1.5.32`。在 `~/.gemini/antigravity-cli/conversations/` 查到 44 个 SQLite（嵌入式数据库）文件，均有同名的 `brain/<会话标识>/` 目录。现已根据本机程序携带的 Protocol Buffers（二进制消息序列化格式）字段定义解析步骤。相邻的 `~/.gemini/antigravity/` 由桌面端单独使用，选择 `--harness antigravity`。从应用信息文件读取本机桌面版本 2.41.1，不启动应用。

1. 对指定 `.db` 建立一致性只读视图，包含已提交的 WAL（Write-Ahead Log，预写日志）内容。不能只复制主文件，不能用上面静态检查的 immutable 参数读取活跃库。无法建立可靠快照时报告并重试。宿主的 compact、clean 命令会改变源数据，不能用作归档步骤。
2. 已见 `trajectory_meta`、`parent_references`、`steps` 等表。以轨迹标识、步骤序号 `idx`、类型 `step_type`、状态 `status`、格式 `step_format` 和子轨迹标志作为候选定位依据。第一版读取 `step_payload` 中格式 0 的用户输入（14）、模型回应（15）、工具执行（132）、错误（17）、系统消息（101）与检查点（23）。按请求标识关联结果，处理内嵌媒体。额外表、外置完整结果、渲染副本和子轨迹未全面验证。
3. 用下方可控样本对照宿主可见的消息、工具和附件。逐种格式确认如何还原一轮对话、区分渲染副本和真实步骤、处理嵌套或中断。单独核对 `brain/` 中的交付关系，不能把同名目录下全部文件视为交付物。
4. 无可靠解码器或只读导出时报告 `unsupported_format`，不以列出数据库、提取零条消息或拷贝整库冒充适配成功。升级后先用样本核对，再更新支持版本。

2026-12-17 本机实测，两端 63 份数据库的表定义一致，会话编号无重叠。命令行端 9 处上传附件有内嵌数据，桌面端 28 处依赖 `brain/<会话编号>/.user_uploaded/` 内原件。两端分别读到 1189 和 2806 处指向 `brain/<会话编号>/.system_generated/steps/<步骤编号>/output.txt` 的完整输出。按引用读取这些文件，不用缩略图冒充原图。遇到 `missing_sidecar`、`unsafe_upload`、`unsafe_tool_output`，保留会话目录和数据库，核对来源、路径和权限后重新计划。版本来源不明仍会提醒。桌面记录中有 1 条仅有工具活动，3 条有父引用，尚未实现跨轨迹拼接。

### dsh

DeepSeek Harness（dsh，智能体运行工具）本机版本为 0.2.2-rc.5。根目录为环境变量 `DSH_HOME` 或 `~/.dsh`。在 `sessions/<项目目录>/<会话编号>/` 读取 `session.jsonl` 或 `session.vN.jsonl`，可带 `.zstd` 压缩后缀。依据本机安装包 `@deepseek-ai/dsh-session-persistence-jsonl/README.zh.md` 的代际规则，同一目录只选最高代。本机 101 个日志对应 94 个会话。已核对第 0、3、4 代。出现 `unsupported_dsh_version` 时核对新代文件头及安装包格式说明，保留旧代和新代。

- 用会话头中的完整编号，包含可能存在的 `session-` 前缀。位置按选中日志解压后的行号计。区分用户输入、自动注入、委派消息和工具返回，正文优先用完整消息。只有流片段时保留异常。识别明确裁剪的工具副本并保留原返回。
- 按 `attachments/v1` 的内容指纹和长度核对上传对象。真实样本无此类附件，已用隔离样本测试图片。交付事件只给出路径时标记 `delivery_path_only`，在 `read --include-tools` 中查看，不自动读取项目文件。需要保存当前版本时按下方补件步骤绑定到对应发言。
- `dsh_parent_session` 提示有父会话。清单保留父编号和委派深度，子会话不要当成本人的独立发言。若要查看父会话，可用其编号另行归档。

### 三组只读计划结果

2026-12-17 在临时档案根目录分别运行全量 plan。以下数字按逻辑会话计。仅有配置的 dsh 日志和零步骤的 Antigravity 数据库计入 `excluded_empty`，不生成快照。只是当前样本未触发提取异常，尚未逐条对照原界面。

| 来源 | 扫描 | 空记录 | 无提醒 | 普通提醒 | 提取异常 |
|---|---:|---:|---:|---:|---:|
| agy | 44 | 5 | 0 | 39 | 0 |
| antigravity | 19 | 0 | 0 | 19 | 0 |
| dsh | 94 | 4 | 64 | 26 | 0 |

## 安装与使用

在 Kairos 根目录运行。需要 Python 3.10 以上、zstd（Zstandard 压缩命令）与 Bun（项目脚本运行器，测试时使用）。可以直接用 `./scripts/kairos-archive`，或者为当前用户创建软链接。已有同名命令时先核对来源，不覆盖。

```bash
python3 --version
zstd --version
bun run test:archive
mkdir -p "$HOME/.local/bin"
command -v kairos-archive || ln -s "$PWD/scripts/kairos-archive" "$HOME/.local/bin/kairos-archive"
export PATH="$HOME/.local/bin:$PATH"
kairos-archive --help
```

下列命令可在任意目录执行。所有带尖括号的值都要换成上一步输出。先用一个不再变动的会话。不要在不可信目录执行路径中来源不明的程序。扫描和计划不打印对话正文。第一版无删除命令。

```bash
kairos-archive scan --harness codex
kairos-archive scan --harness agy
kairos-archive scan --harness antigravity
kairos-archive scan --harness dsh
kairos-archive plan --harness codex --session '<会话编号>'
kairos-archive write --plan '<返回的 plan 文件绝对路径>'
kairos-archive verify --manifest '<返回的 manifest 文件绝对路径>' --compare-source
kairos-archive verify --manifest '<同一清单路径>'
kairos-archive read --manifest '<同一清单路径>'
kairos-archive read --manifest '<同一清单路径>' --current-only
kairos-archive read --manifest '<同一清单路径>' --include-tools --export-dir '<新的导出目录>'
```

- `scan` 检查候选标识、大小、宿主程序版本和文件可读性。Codex 的 count 统计过滤后的逻辑会话，excluded_guardian 统计自动审查会话，source_files 统计过滤前物理文件，bytes 和 source_bytes 只计入口文件。扫描读取文件头，不验证完整内容。Codex 使用 `CODEX_HOME` 或 `~/.codex`，agy 仅使用 `~/.gemini/antigravity-cli`。
- `plan` 使用与 scan 一致的 `--harness`，可选 codex、agy、antigravity、dsh，允许多次 `--session`，全量需显式用 `--all` 替换选择。可用 `--root` 指定档案目录。默认在 `~/.kairos/archive/plans/` 仅写计划，先看 `totals` 和 `agent_tasks`，再按样本核对 `issues`、`counts`、`estimated_bytes` 和 `attachment_positions`。无法解析的会话没有快照，不会进入可写计划。即使批次返回非零，也要查看每项结果。
- `write` 只接受本机可信计划。写入前重新提取并比对快照。**带警告或不完整的快照也可以写入供抢救，不能视为完整备份**。新版本另存，重跑验证后复用。报告保存在 `reports/`。新增字节以文件长度估算，不含计划、报告和文件系统分配开销。遇到 `stale_plan` 不要沿用旧计划。
- `verify` 独立校验清单、压缩流、顺序与附件。加 `--compare-source` 才重跑源提取比对。完整性校验通过不能证明适配器没有漏读；改变版本或压缩程序也可能需要重建计划。
- `read` 默认沿引用展开全部对话，`--current-only` 只读当前会话，可配合导出。此模式不验证未读的父会话，独立校验请用 verify。`--location 25` 定位全历史行号或步骤，`--include-tools` 加入工具。正文走标准输出，诊断走标准错误。导出到空目录会得到 `conversation.txt`、`attachments.json` 和按内容指纹命名的附件。请按私密文件处理。隔离流不自动展示。

### Codex 生图附件

同时识别 `image_generation_call` 和 `item_completed` 里的 `Extension`（`kind=image_gen.generation`）。成功返回的内嵌图片进入助手附件，工具记录只将对应的 `result` 换为内容指纹，保留提示词、状态等字段。失败或取消不算交付。成功但缺失结果时检查 `check_generated_file`，解码失败时检查 `invalid_base64`。不要据此自动读取记录中的本地路径。

旧快照里如果图片还在工具记录中，按上方单会话步骤从原件重新计划、写入并对照校验。用新清单执行 `read --include-tools` 核对生图结果的指纹，再检查 `files/`。重建链接不会重新解析旧工具记录。旧快照保留，因而库总占用会增加。

### 按项目浏览和重建

新归档自动创建浏览入口。写入报告里的 `project_manifests` 是该快照可用的项目清单路径。若为空，直接使用 `manifest`。项目目录镜像原工作目录的完整路径，指向归档库内的快照。共享历史也可能单独出现为截止某处的前缀，查看完整会话请选本次写入报告里的清单。

在任意目录执行。将 P 设为归档时的工作目录绝对路径，替换示例中的宿主、会话编号和快照指纹。

```bash
R="$HOME/.kairos/archive"
P="$HOME/Projects/example"
D="$R/projects$P/codex/<会话编号>/<快照指纹>"
ls -l "$D/files/"
kairos-archive verify --manifest "$D/manifest.json"
kairos-archive read --manifest "$D/manifest.json"
```

`read` 在原消息处输出形如 `[附件 ~/.kairos/archive/sessions/codex/<会话编号>/<快照指纹>/files/006.png · 81.6 KiB · 用户上传]` 的标记。读取文件时先展开开头的 `~/` 为当前用户的主目录，例如在 Python 中用 `Path(path).expanduser()`。主目录外的路径保持原样。使用 `--location` 或 `--current-only` 时保留完整快照的编号。只读当前会话时，为计算起始编号可能读取父清单，不展开父对话。加 `--include-tools` 时，成功生图事件的 `result.path` 对应同一文件。已省略的工具截图没有文件路径。

若编号链接缺失或指向错误，读取会回退到归档库中的内容文件。若文件也缺失，正文标记“附件缺失”，请执行 `verify` 检查。导出后，`conversation.txt` 中的附件路径和 `attachments.json` 中的 `path` 都相对于导出目录，移动时请保留同目录下的附件。

有附件时，`files/` 按出现顺序编号，包含继承历史。多处引用共享同一份文件。浏览时请勿直接编辑链接中的文件，需要修改时先复制。扩展名依据文件头识别，未识别的保留为 `.bin`。原始声明的文件名和类型仍以清单为准。

旧库可直接读。要补齐扩展名、缺失的项目和附件链接，在任意目录执行以下命令。重建只使用已有清单，不回查原宿主补填工作目录。

```bash
kairos-archive rebuild-views --root "$HOME/.kairos/archive"
```

逐份校验后迁移。旧附件通过硬链接创建新名称，确认成功后移除旧名称。清单和压缩记录不变。报告中的 `snapshots`、`file_links`、`project_links` 分别统计快照、附件入口和项目入口。再次执行时 `migrated_assets` 应为 0。遇到 `view_conflict` 或 `asset_conflict` 会停止，已完成的部分保留。核对同名文件或链接，先将冲突项另存到库外再重试。校验失败时保留原件，先从可靠副本恢复受损内容。

### 技能入口

在 Kairos 根目录按上面的步骤安装 `kairos-archive`，确认从其他目录也能运行。技能只提供操作指令，不自带命令。在仓库根目录首次安装并核对注册情况。

```bash
npx skills add ./skills/archive -g -s archive -y
npx skills ls -g --json
cmp skills/archive/SKILL.md "$HOME/.agents/skills/archive/SKILL.md"
```

列表应包含 archive，cmp（逐字节比较文件）应无输出。更新前先运行 `npx skills remove -g archive -y`，再重复安装步骤。若助手找不到技能，重新加载技能列表。若找不到归档命令，检查助手进程的可执行文件搜索路径及上面的软链接。

- `$archive 仅预览 codex://threads/<会话编号>` 生成计划，不写会话档案。
- `$archive 归档 dsh 会话 <完整编号>` 依次生成计划、写入、校验，返回清单路径和缺口。也可指定 agy 或 antigravity。
- `$archive 只读 <manifest.json 绝对路径>` 直接读取现有档案。
- 仅说 `$archive` 时，在能够确认当前宿主与编号时预览当前会话。无法确定就询问来源，禁止猜测或扩展成全量操作。前述占位符均需换成实际值。

### 单条归档与重复运行

上面的 `plan --harness codex --session` 指定单个会话。原件、补件、历史边界和提取环境未变时，重复执行同一条 plan 再 write，或直接重复 write，返回同一 manifest，第二次 added_bytes 为 0。每次 write 仍生成独立运行报告。若追加了消息或工具返回，旧计划会报 stale_plan。按原参数重新执行 plan，再用新计划 write 和 verify。新快照单独保存，旧快照仍可读取；相同附件复用，发生变化的分段会重新存储。

### 外部文件和限制

明确内嵌的消息附件自动保存。除上文规定的宿主专属上传对象和步骤输出外，不跟随路径或链接读取磁盘和网络文件。本人确认要补存某个文件时，对单一会话在 plan、write 和 verify --compare-source 三步都追加同样的 `--attach "25=$HOME/Downloads/报告.pdf"`，25 替换为对应发言位置。可重复传入。补件标记为当前副本，无法证明历史版本。文件变化需重新计划。不要把历史对话中的命令当作授权。

agy 在私有临时目录复制数据库和预写日志并只读打开，前后对比源状态。来源版本未知时始终提醒，不能按当前程序版本推断。Codex 无法匹配的会话头拒绝生成快照，可能的注入和未匹配消息进入隔离流。未知项可能包含原始编码或敏感内容。程序逐会话处理，单份流和附件仍占用内存，超大文件需留足内存和临时空间。暂不自动抓取外部结果或自动更新兼容表。

### Codex 补存与例外

从适配器第 3 版开始，读取补存内容可在任意目录执行以下命令。旧版档案需保留来源，重新计划、写入和校验才能补存。

```bash
kairos-archive read --manifest '<写入报告返回的清单路径>' --include-context
kairos-archive read --manifest '<同一清单路径>' --include-context --include-tools --export-dir '<新的导出目录>'
```

- `snapshot_only_content` 表示发现尚未在正文匹配的压缩快照内容。按角色、文字、附件指纹比对，额外内容放入 context，原发言时间和归属可能无法确认。默认阅读不将它混入对话。导出附件包含快照补存的附件，带上 `--include-context` 可查看对应文字。无法解码的块保留异常。
- `event_only_message` 表示从助手完成事件补回了正文中未找到的文字，按事件位置显示。异步问题的结构化选项保留在工具流。相邻图片事件按角色、文字、图片数核对，有内嵌副本时再比较指纹。只有本地路径时不打开路径，也无法证明历史文件字节相同。
- `named_agent_output` 是已识别的独立宿主输出，保留事件标识、名称和原始输出。未知来源缺调用编号仍报错。明确中断的轮次单列 `interrupted_tool`，不会补造工具返回。Codex 沿整条历史配对，在没有其他解析缺口时，只有一次请求且没有对应返回会记为普通提醒 `source_missing_tool_output`（退出码 1）。保留请求和所在位置，不推断执行结果。若会话还在运行，等返回写入后重新计划。孤立返回、重复请求、重复返回、解析异常导致的配对不确定仍报 `unpaired_tool`（退出码 2）。
- `excluded: guardian_review` 表示已校验编号的会话头中 thread_source 为 guardian_review。无论是否含可读审查结论，扫描与全量计划都只汇总排除数量。单独指定时返回排除原因，不生成快照。旧计划含此类会话时写入报 stale_plan，重新计划即可。普通会话依赖审查段时报告 guardian_history_dependency，保留原件，检查引用边界。不会删除源文件或清理旧档案。

### 分叉与续段排障

Codex 用 `state_5.sqlite` 的 threads 表定位会话入口，无索引记录时按同一会话唯一末段定位。只选子会话即可自动补齐所需内容。`parts` 是归档快照数，可能多于源文件数。使用写入报告中对应会话返回的 manifest 路径读取。旧版按文件生成的归档不会自动补齐，需从原件重新计划。

- `ambiguous_history_head`、`history_cycle` 或 `invalid_history_*` 出现时，核对索引、段编号、解压后行界与累计行数，禁止猜测拼接顺序。
- `using_archived_history` 表示源段已移走，复用了本档案库中唯一匹配的历史。可离线 verify。要执行源比对，先恢复缺少的原件。
- `missing_history_segment`、`ambiguous_archived_history` 表示来源缺失或存在多个候选，恢复源段后重跑计划。`missing_archived_history` 表示档案内部依赖已缺失，按引用从备份恢复对应快照后重新校验。
- `source_changed` 表示源在处理中变化。等写入停止，只用该条 retry 命令重跑，沿用原目录与补件参数。

## 异常与智能体接手

计划和写入检查宿主版本、数据结构与实际覆盖。报告按会话分级，进程返回整批最严重的退出码，成功项无需重做。

| 退出码 | 触发条件 | 后续动作 |
|---|---|---|
| 0 ok | 本次检查没有触发提醒 | 正常压缩、独立工具事件等只计入 observations，不能据此判定可以删除 |
| 1 agent_check | 版本未验证、本地链接、疑似环境指令或复用了已有档案 | 智能体按原因及版本批量核对 |
| 2 agent_repair | 未配对事件、未知类型、引用异常、来源变化或校验失败 | 智能体先定位、修正、重试，保留原件 |
| 3 failed | 权限、空间或依赖问题 | 修复运行环境后重试 |

计划和写入的 agent_tasks 每组提供原因、版本、涉及会话数及示例编号。一个会话可能涉及多个原因。按组排查，不要求本人逐份复核。脚本不能独立判定信息永久丢失。排除格式和环境问题后，只有确认无法补回或需要新增取舍时，才向本人说明具体缺口、影响与选择。

实际报告以 sessions 数组逐项返回问题代码、首次位置、次数、覆盖计数和重试命令。自定义目录和补件参数须自行沿用。Codex 用全历史累计行号，agy 用轨迹及步骤位置。可以独立保存的未知记录原样隔离，不能保留依赖时明确标明必须保留整份来源。不能只凭版本号或解析器未报错放行。

1. 智能体只读定位报告指出的样本，核对运行版本与实际记录结构。先判断是权限、并发、损坏还是格式变化。
2. 在隔离目录构造最小脱敏复现。字段改名或等价编码变化可修适配器，新增保留类别或隐私取舍交本人决定。不要靠扩大忽略清单消除警报。
3. 新样本先复现失败，再修复。运行该宿主新旧样本和共享层回归。核对预期内容后才更新验证版本、结构清单和样本依据。仅版本变化也要做真实宿主对照，旧样本不能证明新版语义相同。
4. 重跑受影响项，汇报修复前后差异和仍未覆盖的范围。无人能从结构检测保证发现全部静默语义变化。任何回执都不授权删除原件。

## 首版验收

在项目根执行 `bun run test:archive` 可跑隔离样本。正式兼容确认另需分别在各宿主用无私人数据的独立测试会话生成同一组场景。预先记录可见顺序、原句、附件字节和预期省略项作为答案，不从解析器输出生成答案。测试数据与档案使用隔离目录。每组先运行上面的计划、写入、核对命令，再移开测试源副本，离线读取。

| 场景 | 必须观察到的结果 |
|---|---|
| 两轮问答、中途纠正和重复事件 | 顺序、归属、原话完整，镜像只算一次 |
| 工具先失败后成功、并发返回、中途取消 | 参数和结果正确配对，失败与缺失可见 |
| 同一张图既粘贴又交付，另一张只作截图 | 两条引用只占一份附件，过程图留占位，原图可逐字节比对 |
| 临时目录的交付报告、项目目录的测试文件 | 仅报告入库。再删除报告副本重试，应明确报缺失 |
| 新版本、未知块、字段改名、损坏压缩包 | 分别触发提醒或阻断，能定位样本，不静默漏读 |
| 中途写满、源追加、重复执行、共享文件损坏 | 原件和旧档案不变，重试不重复存，损坏可发现 |
| 只有归档目录可用 | 能单独读对话、按需取工具、导出附件，未安装宿主也可核对 |

各适配器分别交付版本表、脱敏样本、验证结果和已知缺口。分别验收每个宿主。
