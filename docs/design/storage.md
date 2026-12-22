# 存储：库里只增不删的东西怎么收住

依据：资源审计 2026-11-12（A1 / A4 / B1 / B3 / D2 / D3）。代码 `core/src/pam/store/retention.py`、`core/src/pam/base/diskspace.py`，参数 `core/src/pam/prompts/policies/retention.toml`、`diskspace.toml`、`ingest.toml [ttl]`。

## 补推表 events

- **event.in 不带原文。** 观察入库后发的 `event.in` 写进 events 表时只带 obs_id、来源、时间、会话字段和最多 200 字的摘要（`inbox.wire_event`）。进程内订阅者（`Inbox.on`，主动触发）拿到的仍是带原文的那份；要原文按 obs_id 查 observations。端上没有地方用 `event.in`，网关不再推给端。
- **保留期。** 14 天内的都留，并且至少留最新 5 万条（两条都满足才删）。断线重连只补最近 `replay_max`（5000）条，5 万条够用。`db_maint` 每小时一轮：没有用户回合在跑时，按 seq 从小往大每批 5000 行一个短写事务删，批间停 50 ms；有回合在跑就留到下一轮。按 seq 前缀删：一个会话最后一条 `delta.message_start` 还在，它之后的 `delta.turn_done` 也一定在，`recover_turns` 不受影响。删完不 VACUUM，空页留给新写入重用；`db_maint` 照它原来的阈值决定要不要归还。
- **升级迁移。** 网关起来 60 s 后在后台做一次：旧 `event.in` 按 seq 每批 500 行去掉原文（幂等，进度记 kv `storage.event_in_slim_seq`）；然后给旧行补 `events.session_id`（每批 5000 行，进度 `storage.events_sid_seq`），补完建部分索引 `ix_events_session`。有用户回合在跑就停下等。中途关掉下次接着做。新库、测试库（seq 跨度 ≤ 2 万）开库时当场建好。
- **删会话、删消息** 有了索引后按 `events.session_id` 删，不再在写事务里 `json_extract` 扫整张表；索引没建好之前（升级后第一次迁移做完前）照旧按 payload 找。
- **全文索引的旧词项。** 遗忘 / 删除行之后 FTS 旧段里的词项靠后台增量合并清掉，欠账记在 `storage.fts_scrub_pending`、重启接着合，细节见 `forget-cascade.md`「全文索引的旧词项和检索索引的重建窗口」。
- **WAL。** 开库时 `journal_size_limit` = 64 MB；每小时一轮 `wal_checkpoint`，没有回合在跑时 TRUNCATE，否则 PASSIVE。
- **唤醒队列。** 网关每条连接订阅 bus 只当唤醒信号（`subscribe(wake=True)`，最多攒一条），推送落后时不在内存里攒事件。

## 表与键的属主登记

- **登记表在哪**：`core/src/pam/store/tables.py`，只放数据、不 import 业务模块。`TABLES` 每张表一项，写明属主单元（`core/UNITS.toml` 的单元号）和属主模块、属于哪类数据（`data`：user / keep / login / privacy / share / source / other）、存原文的列（`text_cols`）、「忘掉」「删会话」「删消息」现在会不会清它（`on_hit` / `on_session` / `on_message`）；`KV` 每个键值前缀一项，写明属主、`data` 分类、读者。正式登记之外有 `PENDING_DROP_TABLES` / `PENDING_DROP_KV`：等某个包整体删掉的表和键（现在是渠道），只减不增。
- **数据控制的分类从这里算**：`data_controls.py` 里的 `KEEP_TABLES`、`HOST_TABLES`、`SETTING_KV`、`KEEP_KV` 等同名集合都是按登记表的 `data` 算出来的，不再手抄；导出、重置的行为不变。
- **新表、新键怎么登记**：新加一张表（或一个键值前缀）时，在 `tables.py` 里加一项——属主是写它的那个单元，`data` 想清楚它是用户数据（导出带、重置删）还是本机设置（不导出、重置不删）；存原文的列写进 `text_cols`。没登记的表、没落在任何登记前缀下的键，`core/tests/test_table_owners.py` 会失败。新增非属主写入（别的单元直接写这张表、这个键）也会失败：改成调属主的接口。
- **扫描与基线**：`python3 core/scripts/table_owners.py` 纯静态（标准库 `ast`），打印非属主写入、拼表名的写入、建表位置、`ALTER TABLE` / `db._lock` / `db.conn`、直接写 `kv` 的 SQL、解析不出前缀的键值调用的实扫数字。现状记在 `core/tests/baselines/`：`table_owner_violations.json`、`kv_unresolved.json`、`kv_owner_violations.json` 三份只减不增——新增、或数字变大，用例失败；基线里有而代码里已经没有的条目也失败，要求同步删小：改完代码后跑 `table_owners.py --write-baseline`，它拒绝写入任何比现有基线更大的内容。`table_columns.json` 记每张表的列，列变了要人看过再跑 `--write-columns`（名字像原文的新增 TEXT 列必须先进 `text_cols`，否则拒绝）。
- **GENERIC**：`data_controls`、`db_salvage`、`db_maint`、`retention`、`forget_run` 可以按登记表通用处理任意表，拼出来的表名只许出现在它们和 `db.py`。
- **不在这一步做的**：遗忘钩子与遗忘金丝雀、键值直写收口、会话 / 消息 / 其余表的写接口、建表收归 `DB.ensure`，是后面的包；这一步只登记、记账，不改任何行为。

## 磁盘空间闸（`pam.diskspace`）

各包写大文件前用这两个稳定接口，不自己量盘：

- `free_bytes(path) -> int`：path 所在盘的剩余字节；path 还不存在就看最近一层存在的上级目录；量不到（权限、网络盘）按空间充足算。
- `ensure(path, need, reserve=None) -> int`：剩余 < need + reserve 就抛 `DiskLow`，否则返回剩余。reserve 默认是当前机器 readonly 那一档的线（用户电脑 1 GB、服务器 2 GB）。`DiskLow.code = "disk_full"`，RPC 统一回这个错误码，`message` 是给用户看的「要 X，只剩 Y」。

## 低水位三档

按 Core 数据目录所在的盘算，每 60 s 量一次（只调 statvfs）。用户电脑（macOS / Windows 本机 Core）和服务器各一套阈值，`profile = "auto"` 按系统判断，也能写死：

| 档 | 用户电脑 | 服务器 | 停下的事（高一档包含低一档） |
|---|---|---|---|
| low | < 10 GB | < 20 GB | 自动备份、重写（归档清洗等）、新的大批采集（AI 工具对话、历史回读、文件 / 相册 / 截图 / 书签） |
| critical | < 3 GB | < 5 GB | 所有采集（`ingest.put` 回 `disk_full`）、后台任务（`Background.paused`） |
| readonly | < 1 GB | < 2 GB | 不记新东西：记忆笔记跳过（回 `status:"skipped"`）、观察不入库；聊天照常 |

- 档位进 `hello_ok.disk`、`/v1/health.disk`：`{level, free, profile}`；档位变化时发 `storage.level` 事件（同样字段）。三端在连接条下面放一句提示，ok 不出。
- 其他包按 `diskspace.blocked(app, "<事>")` 判断（返回原因，空串 = 照常）：备份 `backup`、重写 `rewrite`、大批采集 `bulk_ingest`、采集 `ingest`、后台 `background`、记录 `record`。
- 测试库默认关掉这三档（`PAM_DISK_TIERS=0`），开发机剩余少也不影响测试；`tests/test_diskspace.py` 用假 statvfs、假时钟。

## 定期清理

- **工作区 tmp/**：每天一次，在没有回合在跑时删 7 天没动过的文件和空目录（`retention.toml [workspace] tmp_days`）。
- **登录令牌**：每天一次删 `auth_tokens` 里过期超过 7 天的行（`retention.toml [auth_tokens] keep_days_after_expiry`，访问令牌 12 小时、刷新令牌 90 天过期，所以一条刷新令牌最多留 97 天；吊销与否不看，已吊销但没过期的照留）。线上 1,330 行从不清理见 request-lifecycle R-13。`has_tokens` 只数没过期的行。
- **观察保留**：摘要之后 AI 工具对话（`agent.*`）再留 30 天，其他来源 90 天（`ingest.toml [ttl]`，按来源精确写的优先于前缀；还没摘要的不过期、被记忆当出处的只留一行出处，见 data-safe）。规则改短后，之前摘要过的也按「摘要时间 + 新天数」到期。到期按批处理（每批 2000 行一个短写事务，批间 50 ms）。
- **高增长表保留期**（2026-11-20 拍板，登记在 `store/tables.py` 的 `Keep`，`retention.prune_tables` 每小时一轮，只在没有用户回合时跑）：后台流程步骤 `workflow_steps` 的输出正文留 30 天、整行留 180 天；`workflow_runs` 留 180 天（每个流程最近一次永远留）；定时任务运行 `task_runs` 的结果正文留 30 天、整行留 180 天（每个任务最近一次永远留全，调度补跑和「上次怎样」靠它）；主动消息判断 `proactive_log` 留 90 天（每件事最近一条、还在等复看的永远留）。每批 1000 行一个短写事务、批间停 50 ms、一轮最多 100 批，余下留给下一轮。天数在配置表的 `PAM_KEEP_*`（familiar.env），0 = 不清。**不在这里的表**：`usage`（用量账，对得上上游账单）、`approvals` / `pay_orders` / `pay_consents`（审批与付款）、`login_events`（登录审计）、`share_usage`、`observations`（有自己的 ttl）、`events`（上面的 events 保留）。要不要动它们由用户另行拍板。
- **自动备份 / 升级前副本**：自动备份留 2 份、升级前副本留 1 份，空间不够就跳过副本、不挡 Core 启动——这是 one-core 包的代码，按同样的数改；空间判断用 `diskspace.ensure` / `blocked(app, "backup")`。
- **pam-core.log**：Mac / Windows 本机 Core 的日志由 launchd / Electron 以追加方式写到数据目录。Core 启动时和每小时检查一次，超过 20 MB 就复制成 `.1`（旧的依次后移，留 3 份），再把原文件截断为 0（`retention.toml [core_log]`）。启动器不用改。

## 估算（备用服务器 线上，2026-11-12 只读统计）

| | 改前 | 改后 |
|---|---|---|
| event.in 每条 | 平均 6.6 KB（最长 10 万字） | 平均 0.47 KB |
| events 日增（历史回读那天，18 万条 event.in） | 约 0.92 GB | 约 85 MB + 其他事件 7 MB |
| events 日增（平时） | 25–50 MB | 约 10 MB |
| events 总量 | 只增不删，一年 10–20 GB | 最多 14 天的量（平时约 150 MB，回读高峰 1 GB 左右），之后按保留期删 |
| 每台设备每天收的 event.in | 约 0.9 GB | 0 |
| 升级迁移 | — | 线上 18 万行旧 event.in 去原文，约 1.1 GB 变成空页；线上库是 auto_vacuum=INCREMENTAL，`db_maint` 下一轮起按原逻辑每批 4 MB 分批归还（不做整库 VACUUM） |
| 观察表（AI 工具对话） | 留 90 天 | 留 30 天，Cursor / Claude Code 这类大头少存约 2/3 |
| 工作区 tmp/ | 只增不删 | 留 7 天 |
| 自动备份 / 升级前副本（用户电脑，库约 2 GB 时） | 5 + 2 份，约 14 GB | 2 + 1 份，约 6 GB；剩余不够就不做 |
| pam-core.log | 只增不删 | 最多 4 × 20 MB |
