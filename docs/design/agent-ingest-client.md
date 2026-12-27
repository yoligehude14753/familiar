# 读其他 AI 工具的会话：客户端那一半

## 2026-12-25 用户决定与当前实现

用户最终选择把年报会话正文同步到 Owner Core。远端桌面端保留本地扫描用于年报匿名计量，同时通过现有 `agents.ingest.plan → diff → push` 通路把已启用来源的转录同步到 Core。Core 继续使用 `agent_ingest` parser，生成 `agent.transcript`、`agent.intent` 与代码变更 observation；写入前经 `SECRET_PATTERNS` 脱敏。正文包含用户和助手消息、工具调用参数、工具结果摘要与代码片段。中央数据可供 Core 上的现有观察检索使用，来源设备离线后仍可查已同步内容。

年度用量聚合仍由同机 Core 或客户端上的 `pam.agent_ingest.local_worker` 使用 `annual_report.parsers` 计算。`agents.ingest.aggregate` 仍只接受设备、年度、parser 版本、覆盖和匿名会话计量，不接收正文或路径。正文同步与年报聚合是两条并行路径，不互相替代。Mac 路径通过定向合成测试和 App typecheck。Windows 路径通过 npm test（405 passed、1 skipped）与 Web relay 定向测试。

1. 读取和同步范围由 Owner 为该设备启用的来源决定。JSONL 只读已写完的行；压缩归档按解压进度分段；SQLite 只读并复用游标。文件截断、覆盖或解析版本变化时重新核对。Core 只从已登记设备提交的发现表路径受理正文，客户端不能指定任意读取路径。
2. 年报计量和正文 observation 使用不同的数据形状。匿名计量按设备、来源、年度和稳定键替换，完整 generation 原子切换；正文 observation 以现有内容去重键写入中央 observations。年报匿名键仍由 Core 下发的 HMAC secret 生成，同 Core 下同来源会话可跨设备关联。
3. 关闭来源会停止该来源后续读取和同步。既有中心 observation 按现有数据源清理入口管理，不因关闭来源自动删除。设备不可达或扫描不完整时，年报保留最近可信统计并报告覆盖状态；已经中央同步的正文继续可查。
4. Participant 权限只分享 Familiar 内被邀请的单一会话及其可见消息附件，不因此获得外部 AI 工具转录、设备来源或 observations 的检索权限。

### 当前未完成项

- `local_worker` 使用 Core 级 HMAC secret，因此同一 Core 下不同设备同一来源的会话可生成相同匿名键，用于去重；它允许跨设备关联。用户选择中央同步正文后，匿名键的设备隔离不再作为本轮阻塞。
- 年报扫描按本地来源、年度和 parser version 构建 generation。Core aggregate 分批暂存，只有最后一批才原子切换 active generation。
- 已复现 coverage 误报。合成文件的一次 parser `OSError` 被 `parse_file` 记录后转换为空列表；`scan_local` 仍报告 `status=complete, errors=0`。上游原因是 parser 为了让单文件错误不打断整年扫描而吞掉失败信号，worker 把“解析为空”和“解析失败”当成同一种结果。正在用带状态的文件结果修正，失败文件应计入 errors 并阻止 active generation 完成切换。
- Mac / Windows 中央正文同步与年报聚合的当前回执仍未绑定最终冻结 Core SHA，整合后要按同一 SHA 重跑。

## Core parser 与上传协议

Core 在服务器上、Claude Code / Codex / Cursor 等在用户的 Mac / Windows 上时，由客户端读盘、Core 解析。
Core 和 agent 在同一台机器上（本机核）时 Core 自己读盘，客户端不读（`plan` 回 `core_reads_local`）。接口见 `proto/CONTRACT.md`「其他 agent 会话摄取」。

以下是当前版本的实现理由和行为，等新 parser worker 通过同版测试后再替换。

## 当前客户端上传原始行，Core 解析

- 发现表（18 家工具在 Mac / Windows 上的路径）、解析器、分段、去重、水位已经在 Core（`core/src/pam/agent_ingest/`），而且常改（新工具、格式变）。
  在 Swift 和 TypeScript 里再各写一份解析器，三份会漂；只传原始行，改格式只改 Core。
- 旧接口 `agents.ingest.publish` 要客户端先解析成 observation，正是这个问题，所以客户端不用它（Core 仍收，兼容旧端）。
- 原样传太大：本机实测 Claude Code 会话 1362 个 4970 MB、Cursor 981 个 396 MB、Codex 36 个 82 MB。Core 在 `plan` 里下发「解析器会看的行和字段」
  （`parse.line_rules`：只留 user / assistant 这类行，去掉 `toolUseResult`、快照这类解析器不看的大字段；工具结果块里的字符串截到 4000 字——
  解析器对工具结果只留前 2000 字，留余量是因为结果会先去首尾空白；用户和助手说的话、工具参数不截），再 raw deflate，
  上传量 Claude 249 MB、Cursor 109 MB、Codex 12 MB。`tests/test_agent_ingest_remote.py` 校验「裁剪后解析 == 原样解析」，改解析器读的字段要同步改裁剪规则。
- SQLite 来源（Cursor IDE 聊天库、OpenCode、Devin）：查询语句也由 Core 下发（`sqlite_child.query`，投影、截断、坏 JSON 保护都在 SQL 里），
  客户端只读执行、按列顺序回数组，Core 用同一个 `convert` 解析。

## 一轮

1. `plan{device_id, platform, home, env?}`：Core 按那台机器的平台、家目录、环境变量算出每个工具的根目录，回文件谓词、裁剪规则、SQLite 的下一批查询、上限和节奏。
   Core 记下这台设备（kv `agent_ingest.devices`）。
2. 客户端在根目录下找文件（跳过 `skip_dirs`），按修改时间从新到旧排；先报一次 `diff{totals}`（文件数、最早时间，算「还剩多少」），
   再分页 `diff{files}`。Core 只回要读的：jsonl 和 `.zst` 给偏移（`.zst` 按解压后的字节算），`.json` 要整份，SQLite 给查询。
3. 读：jsonl 从偏移读到最后一个换行（写到一半的行等下一轮），裁剪、deflate，`push{offset, end, z}`；Core 用带前缀 `node:<device_id>:` 的 Scanner
   照本机读盘的同一套流程解析、出 observation、推进水位。偏移对不上时 Core 回它记的偏移，客户端下一轮从那里读。
4. 每批之间歇 `advice.wait_ms`；`advice.yield`（用户正在用、后台总暂停）或本机有进行中的回合时结束这一轮。节奏取自 ingest 历史回读（`ingest.history.advice`），
   那边没有时退回「每批歇 5 秒，忙时 60 秒并让路」。

Mac（`macos/Sources/PamMac/IngestAgents.swift`）连上 Core 20 秒后跑第一轮，之后会话目录有变化（FSEvents）至少隔 60 秒、没变化每 5 分钟跑，没读完的 1 分钟后接着；
同一次连接里 Core 已经不要的文件、没变的 SQLite 库下一轮不再报（每小时全量报一次）。SQLite 库不复制：`file:<路径>?mode=ro` 只读打开原库 + `query_only`（不回写 -wal、不 checkpoint，和 Core 本机核 `sqlite_child.py` 同一种打开法）。对方拿着锁（Chrome 的 History 是独占锁）时，库没有正在写的日志（无 `-wal` / `-journal` 或长度为 0）就用 `immutable=1` 读，有就这一轮跳过、下一轮再试；App 启动时清掉旧版本复制留下的 `$TMPDIR/pam-ingest-*`（资源审计 A3：Cursor 的 `state.vscdb` 几十 GB，副本开着时原库整理一次就占满）。整份 JSON 会话和 `.zst` 解压后的上限在 `policies/ingest.toml [agent_ingest]`（`json_max_mb`、`zst_inflate_max_mb`），Core 本机读盘边解压边按块读，不整份进内存。

Windows（`windows/src/agent-ingest.ts`，遍历 / 最新文件 / 并发上限 / 区间读取搬自 Orca，见 `third_party/orca/agent-ingest.md`）：读盘在主进程，
连 Core 的 WS 在页面里，壳经 preload 发 `pam:agent-rpc` 给页面，页面（`web/src/lib/agentRelay.ts`）只放行这三个方法。页面每次连上 Core 发 `pam:agent-ingest-ready`，
壳开始一轮轮读（读完歇 5 分钟，没读完 1 分钟）。Electron 43（Node 24，和 Orca 同版本）自带 `node:sqlite` 和 zlib 的 zstd：SQLite 库只读打开 + `query_only`，不改原库；`.zst` 边解压边读。

## 安全

- 设备：调用的连接必须登记过这个 `device_id`（`node.register`，或登录 / hello 时带的就是它）。
- 路径：`diff` / `push` 的每个路径都要落在 Core 为这台设备算出的根目录下、满足同一套谓词，`..`、子 agent 目录、扩展名不对的直接忽略，客户端塞不进任意路径。
- 体积：一次 push ≤40 份 / ≤8 个库，deflate 解压后 ≤64 MB，`.json` 整份上传 ≤32 MB（deflate 后）；jsonl 和 `.zst` 不限总大小，按段传。
- 入库前密钥脱敏：`credentials.SECRET_PATTERNS`，和邮件短信解析共用一份（以前两边各有一套正则）。

## 数据源页

每个工具一行（`sources.list` 的 `agent.<agent>`，`platform` 是读到它的机器），`progress_text` 由 Core 拼好：
「已读 N 个会话，最早到 X」/「正在从新往旧读：已读 N 个会话，读到 X，还剩约 M 个」/「找到 M 个会话，正在从最近的读起」，Web / Android 有就只显示它。
关掉某一行的读取：`plan` 不再下发它、`push` 不收。整源删除（`sources.forget`）清掉水位后，下一次 `plan` 把这台机器的读取进度也清掉，从头再读。

## 已知限制

- 同一份会话在两台机器上都有（同步盘）时，两边各读一次，内容哈希不含设备和路径，所以不会重复入库。

## 本机只读扫描（2026-11-11，Mac，没推到任何 Core）

| 工具 | 会话文件 | 解析出消息 | 出错 |
|---|---|---|---|
| Claude Code | 1362 | 1358 | 0 |
| Codex | 1521（含 .zst 归档；当时 26 个超过 8 MB 跳过，现已改为分段读） | 1514 | 0 |
| Cursor（agent 转录） | 981 | 933 | 0 |
| Pi | 124 | 124 | 0 |

解析出消息之外的是空会话。裁剪后与原样解析一致（按最新的会话抽样）：Claude 300/300、Cursor 300/300、Codex 36/36（未压缩的）、Pi 50/50、Qoder 50/50、Grok 12/12。
全量逐个比对没跑完就停了；旧规则下的全量比对 Pi 是 106/124，新规则只抽样验过。其余工具本机没有数据。

## 分着传，读完就扔

- 由近到远：客户端每轮把会话文件按修改时间从新到旧排，`diff` 一页最多 500 份，Core 只回有新内容的。
- 每批有上限：一份文件一次最多读 4 MB（`limits.chunk`），一次 `push` 压缩后最多 2 MB、40 份（`push_bytes` / `push_files`）；传完一批、Core 回了 offset 才读下一批。
- 大文件分段：每段最多 `chunk_bytes`、切在换行上，同一轮里同一份接着读下一段，批满就推；水位是偏移，下一轮从水位接着读。
  `.zst` 客户端流式解压（Windows `node:zlib`，Mac `Zstd.swift` 译自 fzstd），偏移按解压后字节算，最后一段带 `eof`，Core 见到 `eof` 才算读完；以前记 `too_large` 的从 0 重读。
  SQLite 来源每次最多 300 行（`sql_limit`），游标由 Core 给。
- 水位：每份文件读到的字节偏移和解析状态记在 Core（`agent_files`，路径前缀 `node:<device_id>:`），客户端不记。断网、重启、换一次
  Core 进程后，下一轮 `diff` 从 Core 记的 offset 接着读；文件被截短或重写就从头读，按内容去重。回读的节奏、让路、历史水位独立于增量水位，
  与 `claude/fix-0398-backfill-all`（`ingest/history.py`、`policies/ingest.toml [history]`）同一套，已合进本分支。
- 不堆全量：Core 收到一批当场解析成 observation 入库，原始字节不落盘；客户端读一段、传一段，内存里只有当前这一批。
- 裁剪只是省流量，解析以 Core 为准；三端裁剪的逐字一致不再追（抽样一致率见上）。

## 新装默认值按版本区分（U-04）

是否默认读其他 AI 工具的会话，由配置档 `profiles/<档>.toml` 的 `[defaults.agent_ingest] enabled` 按版本声明：正式版（official-cn、official-global）和 open 档新装默认关，日常版（parallel 档）新装默认开，internal 档保持原值（开）。值经 `profiles/compile.py` 的 `core_seed` 编译进 `core/BUILD_INFO.json` 的 seed，Core 新建 `config.toml` 时由 `fresh_toml()` 叠上（`deploy_config` 与 `load_config` 走同一条路），代码里不再按平台分支硬编码。只对全新安装生效：已有 `config.toml` 的老安装一个字都不改，用户在设置里打开或关闭「读取其他 AI 助手的会话」后是运行时值，盖过配置。壳的 `agents.ingest.plan` 在模块关着时回 `module_disabled`，壳里的读盘循环空转。
