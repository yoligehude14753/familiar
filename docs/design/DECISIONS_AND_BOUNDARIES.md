# 决策与边界（DECISIONS_AND_BOUNDARIES）

> 唯一现行「来龙去脉」决策记录（2026-12-27 建立）。项目现状、里程碑与证据边界看 [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md)；本文只回答：**当时矛盾是什么、用户怎么拍板、代码落在哪、后果与替代了哪条旧决定**，防止后续迭代反复绕圈。
>
> 每条固定字段：**日期 / 矛盾 / 决定 / 理由 / 代码落点 / 后果 / 替代的旧决定**。用户未签字的一律标 `PENDING SIGN-OFF`，不得当作已实现事实或已上线口径。

## 1. 锁定产品决策（Q1–Q8 与 P0 主轴）

### P0 · 个人助理主轴与裁剪
- **日期**：2026-12-26（规划定稿，用户锁定）
- **矛盾**：团队版 / 企业版 / 日记扩展分散主线，且双版本增加壳与 Core 复杂度。
- **决定**：**个人助理为主轴**；Team/Enterprise（`piroam`）后置不动；`diaries` 保持关，**不删代码 / 数据**。
- **理由**：一条主线先把个人助理体验与数据安全做完整，避免同时维护两套产品语义。
- **代码落点**：`core/src/pam/modules/REGISTRY.toml`（模块边界）、`core/src/pam/conf/edition.py:unrestricted`（包内版本开关）。
- **后果**：新功能默认按个人助理评估；团队与日记不进入本波验收，也不得顺手删除旧数据。
- **替代的旧决定**：双版本并行 / 团队功能随主线发版。

### Q1 · Plan 1B：单前台主管 + 多后台真并行与统一 `task_steer`
- **日期**：2026-12-26
- **矛盾**：主聊遇耗时任务会卡死；旧补充输入按原文文本匹配、多任务时默认猜“最近任务”，并且子 agent / 浏览器 / 命令各自为政。
- **决定**：**Plan 1B**——单前台主管遇耗时活秒派后台，主聊几秒回空闲；**统一 `task_steer`** 覆盖全部真实可接收任务的后台执行体；忙时保留 `Enter` / 反转 / 排队语义；补充回执按稳定 `message_id` 绑定；**不建多前台双写流**。
- **理由**：保留单一前台权威，同时把等待模型/工具的时间真正并行化；不引入两套会话写入源的竞态。
- **代码落点**：`core/src/pam/turn/session_loop.py:dispatch_of`（派发后快速交还）、`core/src/pam/jobs/task_steer.py:TaskSteerTarget` / `mark` / `delivered`、`core/src/pam/turn/turn_queue.py:InputQueue` / `claim_steers`、`core/src/pam/jobs/delegated.py`、`web/src/lib/chat.ts`。
- **后果**：后台任务可见、可补充、可取消；主聊不再被单件长任务锁死；补充与排队走同一账本。旧原文匹配与“最近任务”猜测不得复活。
- **替代的旧决定**：补充输入按原文匹配 / 多前台双写流 / 各自私有的任务发送通道。

### Q2 · 单一「无限模式」开关（`edition.unrestricted` ↔ `orchestration.unlimited`）与多端额度治理
- **日期**：2026-12-26；2026-12-27 用户签字修订为单一开关。
- **矛盾**：把“自主把任务扇出到多设备/外部 Agent”和 `edition.unrestricted`（浏览器人机验证、高敏手机等）拆成两个开关会造成状态裂脑；自动扩展任务可能静默烧用户自有付费 Key。
- **决定**：2026-12-27 用户签字（详见 §5）：只保留**一个「无限模式」持久开关**——`policies/edition.toml` 的 `unrestricted` 是唯一权威；`orchestration.unlimited` 的读取与写入都映射到 `edition.unrestricted`（`orchestration_unlimited()` 直接返回 `unrestricted()`），`edition.set` 与 `orchestration.set` 各发 `edition.updated` 与 `orchestration.updated` 两个事件，最新 Web 权限页只渲染一个统一开关。浏览器人机验证自动化、高敏手机模块与跨设备 / 跨 Agent 自主编排共用这个开关；**严格保留 `paid_fallback` / `bg_paid` 付费防火墙**（绝不静默切到自有付费 Key）；额度治理对标 T3 Code + Cindy/Orca + Paseo：只读额度窗口快照喂主管、遇限冷却换源、准入硬并发与幂等账本；本地/托管/直连引擎默认不限累计用量，但不得按 `kind==OWN` 粗判免费。
- **理由**：单一开关消除两套状态裂脑与用户理解成本；付费防火墙保护用户钱包；额度快照让主管在换源前就看见限流与冷却。
- **代码落点**：`core/src/pam/conf/edition.py:unrestricted` / `orchestration_unlimited` / `set_orchestration_unlimited` / `routes`，`core/src/pam/prompts/policies/edition.toml` / `orchestration.toml`，`core/src/pam/model/llm.py:_model_unlimited_eligible` 与 `paid_fallback_needs_ok` 分支，`core/src/pam/runtime/capabilities.py:_gather_quota`，`web/src/pages/Permissions.tsx:UnrestrictedRow`、`web/src/lib/orchestration.ts`、`web/src/lib/quota.ts`、`web/src/components/QuotaPanel.tsx`。
- **后果**：跨设备编排与高敏能力同开同关（默认关）；开启后仅 eligible 来源可自动扩展；遇付费来源必须用户确认；额度窗口与冷却状态进入 `CapabilityManifest`。
- **替代的旧决定**：双开关独立并存 / 自动扩展可静默切付费来源。

### Q3 · 本地模型接入根治与无原生 `tools` 策略
- **日期**：2026-12-26
- **矛盾**：本地引擎接入“正在接上…”卡死 120 秒；旧 `engines.py` 双重 `discover()`、在锁内做耗时探测/推理；无原生 `tools` 的模型失败慢且可能被设为主力；`models.updated` 不及时。
- **决定**：统一收口到现成异步 operation（受理即返回 `operation_id`，Web 只追踪阶段与终态）；先读元数据 + **极速 `reply`→`tools`**（失败立刻停、秒级直报原因，不再白等 `json_schema` / `vision`）；**不支持原生 `tools` 不设为主力模型**、不做 XML fallback；`json_schema` / `vision` / `quick` 后置异步补测且不覆写有效证据；Strata 保留一键装，**五大引擎（Strata / llama.cpp / Ollama / vLLM / SGLang）+ 通用 OAI 一等接入**；`commit_source()` 立即发 `models.updated`；`autosetup` 连续 3 次失败停止。
- **理由**：本地模型最常见问题是慢或能力不齐；秒级告知原因比长时间假死更可修复；不把安全/工具调用可靠性押在 XML 猜测上。
- **代码落点**：`core/src/pam/model/recovery.py:RECOVER_BUDGET_S` 与 `only_checks=("reply", "tools")`，`core/src/pam/model/engines.py:discover` / `kick`，`core/src/pam/model/model_sources.py`，`core/src/pam/entry/runtime_rpc.py`（`models.updated`），`web/src/components/NoModelEntry.tsx`、`web/src/pages/Models.tsx`。
- **后果**：五大引擎与通用 OAI 接入都有统一阶段、终态和失败原因；本地模型冷启动按后台异步验证；不把未验证模型写为默认来源。
- **替代的旧决定**：锁内同步探测 / 双重 discover / 无条件整套 quick 重跑 / XML fallback。

### Q4 · 单一权威 Core（不走双写 Hybrid 默认）
- **日期**：2026-12-26
- **矛盾**：一台设备一个 Core 仍是用户可感知的复杂来源；`desk_hybrid` 双写会话把状态同步复杂度引入主线；多端壳登录报 `web`、Worker 不可发现。
- **决定**：**单核心 Core**（常驻机或本机，一人一核）；非主核本机端定位为**本机工具 + 本机其他 Agent（DSH/Codex/Claude 等）+ 本机 GPU 执行端**，走 `Nodes + AgentWorkers + ResourceLease + CapabilityManifest + portable ToolContext`；`desk_hybrid` 保持 `default=false, hidden=true`，保留数据不误删；`AgentWorkers.register_node` 是 Worker 能力唯一事实源、`Nodes` 是设备在线与命令唯一事实源。
- **理由**：单写权威消除双写冲突；本机资源作为执行端参与统一能力视图，比再造一个“本机主核”可验证；保留旧数据支持回退。
- **代码落点**：`core/src/pam/entry/agent_workers.py:AgentWorkers.register_node`，`core/src/pam/mesh/nodes.py:Nodes`，`core/src/pam/runtime/capabilities.py:CapabilityManifest` / `for_app`，`core/src/pam/base/tool_api.py:ToolContext` / `to_wire` / `from_wire`，`core/src/pam/model/resource_lease_store.py:ResourceLeaseStore`，`core/src/pam/model/resource_lease_peer.py:ResourceLeaseCoordinator`，`core/src/pam/hybrid/__init__.py`（默认关），`web/src/pages/ProjectSettings.tsx`。
- **后果**：跨设备/跨 Agent 派发走同一能力快照与租约；工具上下文可序列化传递权限/来源/受众；不再要求用户维护双写混合模式。
- **替代的旧决定**：双写 Hybrid 作为默认方向 / 多主核同时写同一会话。

### Q5 · 多端壳与 Core 统一（全部做完；Wave 5 执行）
- **日期**：2026-12-26
- **矛盾**：Android 原生 UI 与 Web 分裂；Mac 首装/设置留在原生 SwiftUI；Win/Linux 壳只提供页面却不算 Core 节点（网页登录与握手仍报 `web`，无 `node.register` / Worker / 本地模型 / 电脑操作与剪贴板节点）。
- **决定**：**全部做完**：① Android 走方案 A（统一 React WebView + 保留 Kotlin 前台服务/NodeExecutor/手机代操 + 跨端统一 Native Transport Bridge）；② Mac 保留 `OwnMachineInstaller.swift` SSH 桥，UI 收口到 React；③ Win/Linux 做完一等节点（Worker/本地模型 + `computer_use` + 剪贴板）。
- **理由**：一套 Web UI 与一条 Native Transport Bridge 才能避免 4 端各自实现登录/重连/附件；原生只保留必须的系统能力。
- **代码落点（Wave 5 合同）**：`web/src/lib/bridge.ts`、`web/src/lib/client.ts`、`macos/Sources/PamMac/OwnMachineInstaller.swift`、`macos/Sources/PamMac/FileOpen.swift`、`windows/src/main.ts`、`android/app/src/main/java/dev/yoli/pam/MainActivity.kt`；具体新增 bridge/transport/node 文件以 Wave 5 blueprint 为准。
- **后果**：当前基线尚未完成全端统一；Wave 5 前不得宣称多端壳一致；不得删掉 Kotlin 原生能力或 Mac SSH 桥来“简化”。
- **替代的旧决定**：各端维护独立 UI/传输栈 / Win-Linux 只做网页壳。

### Q6 · Memory 与 Markdown：保留可编辑，根治检索/写入/遗留硬伤
- **日期**：2026-12-26
- **矛盾**：`MEMORY.md` / `USER.md` 同时是编辑源和生成结果；聊天 `memory.note` 与 consolidate 字段不对称（缺 `about` / `topic`）；53k `memory_items` 与旧 claims 全表 `LIKE`；`memory_vectors.py` 无生产调用者；`Memory.flush()` 同步 `reindex()` 阻塞事件循环。
- **决定**：**保留 `MEMORY.md` / `USER.md` 用户可编辑**（不强改只读）；`note` 与整理共用 `memory_source` 规范化入口（`about` / `topic` / provenance）；`memory_fts` 单口径覆盖 claims + items + 文件分块 + topic，增加规范化 bigram 列，去掉全表 `LIKE` 扫描；删除死模块 `memory_vectors.py`（保留 `Memory._embed()` 做去重）；`flush` 改写为 `await reindex_batch()`。
- **理由**：用户可编辑是已锁定的产品行为；单一写入漏斗与单一索引消除裂脑与慢查询；删除无调用代码降低维护面。
- **代码落点**：`core/src/pam/mem/memory.py:Memory.note` / `search` / `flush` / `rebuild_index` / `reindex_batch`，`core/src/pam/mem/memory_source.py:add_claim` / `transition`，`core/src/pam/mem/privacy_scope.py:PrivacyScope.load`，`core/src/pam/mem/forget.py:Forget`，`core/src/pam/mem/forget_run.py:run` / `verify_scope`。
- **后果**：检索走一个 FTS 投影（trigram + bigram），中文两字与 topic 可召回；记忆文件仍由用户直接编辑；不再维护向量召回表。
- **替代的旧决定**：四套召回入口（claim/item/old-claim/topic 各自 LIKE）/ Markdown 与 claims 双写 / 同步整表重建。
- **签字结果**：2026-12-27 用户签字确认 `MEMORY.md` / `USER.md` 保持用户可编辑，不改为只读投影；详见 §5。

### Q7 · 回滚、隐私与遗忘一次设计好
- **日期**：2026-12-26
- **矛盾**：迁移前备份在空间不足或写失败时会跳过并继续升级；`ForgetReport.error` 只记日志不否定 `verified_clean`；`PrivacyScope` 只覆盖部分输入面；`comm` 跨会话消息可能绕过遗忘词。
- **决定**：任何迁移前**强制完成可验证的成对备份**，备份失败直接中止迁移（消灭跳过备份）；**唯一 `PrivacyScope` + `Forget` 引擎**覆盖全表/全文件/`agent_sessions.db`/迁移快照/`comm` 输入边界；`ForgetReport.error` 直接否决 `verified_clean`，验证按注册表重扫全部清理面；补偿队列未清空不算干净。
- **理由**：数据迁移与“忘掉”是用户不可逆信任点；备份与审计必须 fail-closed，不能靠日志提醒。
- **代码落点**：`core/src/pam/store/db.py:_pre_upgrade_backup`（`PreUpgradeBackupError` 强门禁），`core/src/pam/store/agent_sessions.py:_make_pair_backup` / `verify_pair` / `migrate` / `rollback`，`core/src/pam/mem/privacy_scope.py:PrivacyScope` / `load`，`core/src/pam/mem/forget.py:_verify` / `_run`，`core/src/pam/mem/forget_run.py:ForgetReport` / `verify_scope`，`core/src/pam/comm.py`。
- **后果**：没有验证通过的成对副本就不升级；有清理错误时 `verified_clean=False`；跨会话消息进入模型前也过同一隐私边界。
- **替代的旧决定**：备份失败可跳过 / `verified_clean` 忽略清理错误 / 多处各自过滤遗忘词。

### Q8 · 一次性无损迁移 + 精简 Spec 双入口
- **日期**：2026-12-26
- **矛盾**：旧用户库升级可能丢 `run` 或触发清表；旧台账 300+ 行追加历史且多份平行设计文档互相矛盾，重复返工。
- **决定**：① 老用户一次性无损迁移（`pam.db` v2→v3 与 `agent_sessions.db` 拆分、消息迁移保留 `run`、强制成对备份与回滚）；② Spec 只保留**精简「来龙去脉」双入口**：`ARCHITECTURE_FEATURE_LEDGER.md`（现状）+ `docs/design/DECISIONS_AND_BOUNDARIES.md`（决策与边界）；旧设计稿标替代/归档，不新建同义总览。
- **理由**：数据升级必须一次做对并可回退；文档只留两个活入口，减少“旧规格当现状”导致的循环返工。
- **代码落点**：`core/src/pam/turn/turn_queue.py:migrate_single_content`，`core/src/pam/store/db.py:SCHEMA_VERSION` / `_migrate`，`core/src/pam/store/agent_sessions.py:migrate` / `rollback`，`ARCHITECTURE_FEATURE_LEDGER.md`，`docs/design/DECISIONS_AND_BOUNDARIES.md`，`docs/design/archive/memory-legacy.md`，`core/src/pam/prompts/REGISTRY.toml:design.decisions`。
- **后果**：台账不再追加流水；旧文档保留路径时必须有历史/替代横幅；CI 检查双文档存在与年度口径。
- **替代的旧决定**：多份平行架构大部头 / 台账按日期追加历史流。

### L · 继承的仍有效基线与红线（旧台账迁移）
- **日期**：2026-10 至 2026-11 陆续定；2026-12-27 从旧台账迁入，未改原决定。
- **矛盾**：旧台账「仍然有效的决定」在精简台账时被移出，若不再落账，仍生效的产品范围、审批、部署与回滚决定会失去权威入口，旧行号引用也会漂移。
- **决定**：以下旧决定继续有效，直到被新决定明确替代：
  - **单用户 owner 与令牌**：一台 Familiar 一个主人，不引入账号体系；登录沿用单用户 owner 与 access/refresh 令牌（部署侧 `auto_login` 免密仅属实例配置）。
  - **渠道与平台范围**：渠道只用自己的 App，不接飞书/微信；不做 iOS（iOS/TestFlight 已停用）；不复制 Muse 代码或 Meta 提示原文，只照结构自己写并带测试。
  - **审批范围**：审批只保留 Muse 原生两类——对外发送（`message.send`、`sms.send` 等）与付款；`exec`、写文件、节点命令、定时任务、点子执行直接执行；`message.send` 目前只写 outbox，不真发。
  - **部署与网络**：云端部署用 systemd user unit + 可重跑脚本，**不用 docker**，不碰 `172.21.0.0/16`，不占 GPU（只约束 Core 自身部署，不约束分享沙箱路线）；Mac 本地核 launchd `ProcessType=Standard`、数据目录 `~/.pam-core`；网关只监听具体地址、拒绝 `0.0.0.0`，默认端口 `18810`；传输以 Noise_XX + 自建中继为主，明文 `/v1/ws` 只留给未升级旧端。
  - **治理版官方站隔离**：变体开关 `official_endpoints` 为唯一来源（方案 B），不用“不可解析占位地址”做主方案；重新考虑条件：官方站点策略改变。
  - **`3985` 回滚保留**：`3985`（线上 Core、Familiar.app、日常手机包）只暂停、不删除、不卸载，作回滚点；真实数据只在冷快照/副本上操作，原目录只读；各端切 Core 一律“让旧 Core 不可达 → 走换个地址/重置入口”，不新增常驻连接入口。
  - **规矩五页与手机授权**：付款确认、主动提醒、共享额度兑换、审批卡、手机授权按已采纳推荐（通知审批按钮全去掉、按钮字只来自模型、金额只校验不判定、`state_code` 只读错误码、升级保留授权、官方免费算力本期关闭）；手机授权主路径保持“一次无线调试配对 → shell 一次开齐”，不换 Shizuku / Device Owner / Work Profile。
  - **语音范围**：语音本期只设计，不部署、不调用、不做真机联调；无屏语音设备接入已删，记作未来规划。
- **理由**：这些决定仍约束产品边界、审批安全、部署隔离和回滚能力；集中到唯一决策入口，避免旧行号漂移和重复讨论。
- **代码落点**：`core/src/pam/identity/`、`core/src/pam/entry/gateway.py`、`core/src/pam/conf/config.py:auto_login`、`core/src/pam/conf/edition.py:unrestricted`、`ops/variants.json`、`docs/design/cloud-pc-sandbox.md`。
- **后果**：旧台账行号引用改为指向本条目；仍有效决定不再随台账精简丢失；改这些边界必须另立决定写明替代关系。
- **替代的旧决定**：旧台账旧版「仍然有效的决定」中的散点条目（其中默认模型、CI runner 等已过期项不再保留）。

## 2. Wave 1–4 关键实现决定

### Wave 1 · 数据防损、本地模型与安全红线（`30e9a7d8e`）
- **日期**：2026-12-26
- **矛盾**：`migrate_single_content` 缺标记时清空已有 `run`；通用升版清 `observations` 表；设备 `device_secret` 可伪造 `platform=macos` 提权；macOS `FileOpen` 不带鉴权且 Relay `/h/<id>/v1/` 被正则挡；直连 CORS 缺 artifacts/exports/browser-file/selfcheck；`phone.use` 暴露 `user_confirmed`；远端 MCP `readOnlyHint` 被直接信任。
- **决定**：消息迁移优先修并强制备份、保留独立 `run` 字段；删除升版清表逻辑；拆分设备展示平台与宿主机授权凭证（平台只认服务端持久化设备行）；`FileOpen` 走统一鉴权；CORS 统一到 `gateway_edge.py:CORS_RULES` 一套规则；`phone.use` 丢弃模型自报 `user_confirmed`；外部 MCP 一律本地审批 / 常设授权，不盲信 `readOnlyHint`；`MCPError` 纳入统一异常归一化。
- **理由**：这些是数据丢失与跨端提权高危洞，必须先封再谈功能。
- **代码落点**：`core/src/pam/turn/turn_queue.py:migrate_single_content`，`core/src/pam/store/db.py:_pre_upgrade_backup` / `_migrate`，`core/src/pam/identity/auth.py:redeem_device_secret` / `check_access` / `_issue`，`core/src/pam/identity/trust.py`（`platform_verified` / `mac_device`），`core/src/pam/entry/auth_http.py`，`core/src/pam/entry/gateway_edge.py:CORS_RULES`，`macos/Sources/PamMac/FileOpen.swift`，`core/src/pam/phone/phone_use.py`，`core/src/pam/mcp_tools.py`，`core/src/pam/turn/turn_tools.py`。
- **后果**：`device_secret` 不能改平台标签换权限；旧 `run` 字段保留；跨源只逐字回合法 Origin，不开 `*`；MCP / 手机高危工具默认走审批。
- **替代的旧决定**：升版前备份可跳过 / 客户端自报平台作权限依据 / 远端 MCP 只读自述免审批。

### Wave 2 · 动态并发、能力快照与 DSH Worker 权威（`85f621e34`）
- **日期**：2026-12-26
- **矛盾**：并发常量写死 `max(3,N+1)`、slow floor 2、`subagents` / worker 各自写死并发；`model_gate` 存在突破物理硬上限的 `user_now/waiting_room` 绕行；`admission.py` 把 `scheduled` 错映到 `GOAL` 档，`USER` 抢不过 `DELEGATED`；Mac DSH Worker 因只查 `Nodes.commands` 而不可发现；Hybrid / 跨核缺少统一能力视图。
- **决定**：**ModelGate 为唯一模型并发权威**，容量公式统一 `available = max(0, physical_max - active - shared_active - fg_reserve)`；删除越限绕行与固定 K/Q；`origins.py` 为档位唯一真相，统一 `USER = DELEGATED` 抢占下界、解耦 `visible` 与 owner gate；`CapabilityManifest` 聚合 Nodes + AgentWorkers + ModelGate/ResourceLease + 额度窗口 + 当前会话 delegated/steer；`ToolContext` 统一序列化 `origin/audience/depth/allow/unattended/tainted/turn_id` 并共用 `authorize` 与权限天花板；`AgentWorkers.register_node` 为 Worker 能力唯一事实源、`Nodes` 为在线/命令唯一事实源；项目软删除同步取消其排队/在跑远端 Worker 任务。
- **理由**：并发上限必须按物理资源动态算，不能叠固定常量；多个事实源会造成越限、倒挂和假不可用。
- **代码落点**：`core/src/pam/model/model_gate.py:ModelGate` / `capacity_of` / `suggestion`，`core/src/pam/jobs/admission.py:Admission` / `TIER_OF_RANK`，`core/src/pam/jobs/origins.py:holds_owner_gate` / `tier`，`core/src/pam/jobs/pools.py`，`core/src/pam/runtime/capabilities.py:CapabilityManifest` / `for_app`，`core/src/pam/base/tool_api.py:ToolContext`，`core/src/pam/entry/agent_workers.py:AgentWorkers.register_node`，`core/src/pam/mesh/nodes.py:Nodes`，`core/src/pam/conf/edition.py:orchestration_unlimited`，`web/src/lib/quota.ts`、`web/src/components/QuotaPanel.tsx`。
- **后果**：高并发按真实剩余能力放行；后台不再因多个全局 busy 标记互相误挡；额度窗口对主管可见；Mac DSH Worker 可被项目正确发现。
- **替代的旧决定**：固定并发常量 / 突破物理上限的绕行 / 节点命令表兼作 Worker 发现表 / 客户端各自拼能力视图。

### Wave 3 · `pam.db` v3 + `agent_sessions.db`、压缩闭环与 Memory/隐私根治（`2a956601b`）
- **日期**：2026-12-26
- **矛盾**：Agent 观察/正文/来源与 `agent_ingest_files` 混在 `pam.db`；缺 `session_seq` 时压缩用时间戳猜边界，`waiting_ids` 与 history 两快照交错；摘要等待模型期间 forget 可改写区间导致“把已删内容重新摘要”；`PrivacyScope` 与 `Forget` 漏面；旧 `LIKE` 扫描与 `memory_fts.kind` 历史口径；数值常量散落且与 DSH/pi-ai 不一致。
- **决定**：
  - **存储拆分**：`pam.db` 升 `SCHEMA_VERSION=3`；`agent_sessions.db` 独立 `AGENT_SCHEMA_VERSION=1`；迁出 `agent_ingest_files`、`agent.*` observations/bodies/sources，保留 ID/哈希/offset/水位；迁移校验计数与摘要后切读写；成对备份 + journal + 原子恢复；`rollback` 支持反向合并与快照回退。
  - **消息/压缩**：`messages` 加 `session_seq`；`sessions` 加 `next_message_seq` / `settled_turn_seq`；复用 `compactions` 表加 `first_seq` / `last_seq`，**不建重复的 `compaction_boundaries` 表**；`waiting_ids` 与 history 同一 snapshot；按 `session_seq` 排序；摘要提交 CAS 核对区间未被 forget 篡改；只压已完成回合（`<= settled_turn_seq`）。
  - **Memory/隐私/遗忘**：单一 `memory_fts` 五列投影（含 `topic` / `bigrams`）覆盖 claims/items/文件分块；删 `memory_vectors.py`；`PrivacyScope` 为唯一输入边界（含 `comm`）；`Forget` 验证覆盖全部登记面与迁移快照，`ForgetReport.error` 否决 `verified_clean`。
  - **上下文与数值**：`ContextAssembler` 做 DSH 式模块化注入（块清单、canonical manifest SHA-256、固定 system/tools/turn 分组预算、可观测性）；数值校准以本地 **DSH 0.3.0-rc.5 / pi-ai 实测常量**为一手依据（DSH retry 5/500ms/10s/0.1 jitter、stream idle 300s、compaction retain 0.16/threshold 0.8/headroom 65536、tool-result pruner 8192/4096/1024；pi-ai 0.125 safety reserve + 16384）。**ZCode / Cockpit 在本地无透明数值表，只作行为参照、不编造常量**；禁止写死 K/Q。
- **理由**：物理拆库减小主库写放大并隔离 Agent 大表；序列边界与 CAS 消除压缩竞态；单 FTS/单隐私边界/单遗忘引擎消除漏面；数值校准有据可查，避免把未核实的常量当标准。
- **代码落点**：`core/src/pam/store/db.py:SCHEMA_VERSION` / `_pre_upgrade_backup`，`core/src/pam/store/agent_sessions.py:AGENT_SCHEMA_VERSION` / `migrate` / `rollback` / `verify_pair`，`core/src/pam/store/db_salvage.py`，`core/src/pam/datalife/data_controls.py`，`core/src/pam/turn/turn_compaction.py:_compact_rows` / `_compact`，`core/src/pam/chat/session_store.py`，`core/src/pam/turn/turn_registry.py`，`core/src/pam/turn/context_assembler.py:ContextAssembler` / `canonical_manifest_sha256` / `window_budget_plan`，`core/src/pam/model/context_fit.py:fit`，`core/src/pam/model/tokens.py:estimate_budget`，`core/src/pam/model/kind_call.py`，`core/src/pam/model/runtime_health.py`，`core/src/pam/model/recovery.py:RECOVER_BUDGET_S`，`core/src/pam/mem/memory.py:rebuild_index` / `Memory.note` / `Memory.flush`，`core/src/pam/mem/privacy_scope.py:PrivacyScope`，`core/src/pam/mem/forget.py:Forget`，`core/src/pam/mem/forget_run.py:ForgetReport` / `verify_scope`，`core/src/pam/comm.py`。
- **后果**：真实克隆上可验证锁表/回滚/遗忘；旧 `memory_fts.kind` 经重建恢复；压缩按序列和 CAS 可重复；上下文注入有确定性 manifest 与预算；数值校准有回归测试 `core/tests/test_wave3_numeric_calibration.py`。
- **替代的旧决定**：Agent 数据留主库 / 压缩按 `created_at` 猜边界 / `compaction_boundaries` 同义表 / 多处 `LIKE` 与多套隐私过滤 / 拍脑袋常量。
- **签字状态**：2026-12-27 用户签字确认迁移前快照保留 7 天（`policies/retention.toml` `[migration_backups] keep_days = 7`，0 = 不自动清）；`agent_sessions.db` 外置范围、压缩 settle 边界、`forget_block` 与 `comm` 转发仍为 `PENDING SIGN-OFF`，见 §5（当前代码按已落地边界运行，但不得据此扩大范围或宣称已获签字）。

### Wave 4 · 年报插件边界、口径正确性、品牌标复用、自动化迁移与精简 Spec（进行中）
- **日期**：2026-12-26（Wave 4 分工）；T4 文档与门禁 2026-12-27 初稿完成，待合并验收
- **矛盾**：年报 120 处 Core 特判耦合在首屏/派发/卡片/附件/网关；`annual_report/proactive.py` 904 行无调用；`CENSUS_VERSION=19` 与 billing 5 处口径矛盾（未拆分输入公式、零分母比例、缺价 `$0.00`、旧叙事覆盖统计、`coverage_complete=False` 被吞）；直连与中继分享访客渲染不一致；45 枚品牌标只在年报用，全局 UI 仍是自绘近似；自动化（Goal/Loop/Schedule）旧数据字段散落且 `cron.add` 失败可能留孤儿 Goal；Spec 臃肿。
- **决定**：
  - **年报插件边界（T1）**：`annual_report` 登记进模块注册表；用 3 个通用挂点（`first_screen/direct_action`、`delegated_job.view`、`deliverable_card/guest_view_owner`）替换 Core 特判；删除死代码 `annual_report/proactive.py`；`CENSUS_VERSION` 19→**20** 并妥善保留升级前未交付 pending；`_remember()` 统计结果绑定当次输入水位快照，`reangle`/`restyle` 沿用旧水位；直连分享与中继分享共用同一访客渲染，默认隐藏完整长信（原始 HTML 含完整信，`include_full_letter=False` / `render.boot_payload` 隐藏 `#letter-open` 并显示私信提示）；默认自包含 + 仅可选加速；`no_options` 不给选项；只保留竖版六屏（横版路径已删）。
  - **口径正确性（T2）**：修 `billing.py` 五处矛盾；缺价/`coverage_complete=False` 时 `cost.available=False` 且 `cost_usd=None`，保留已知小计不显示 `$0.00`；未拆分输入按已知 `prompt_tokens` 计 `unsplit_input`、不伪称四维完整；零分母比例不显示虚假 `0.00%`；审计/分享/渲染都把同一份 census 作为数字权威。
  - **品牌标复用（T3）**：`annual_report/brand_marks.py:BRAND_MARKS` 共 **45 枚**（agent 30 / model 15；**41 枚官方矢量 + 4 枚自绘**；`source`/`license` 留库内审计）复用到全局模型/Agent UI；生成物由 `ops/ci/gen_brand_marks.py --check` 守护并接入早失败入口（与 T3 同批合并）。
  - **自动化迁移与对齐（T3）**：Goal/Loop/Schedule 保留各自 run 表、共享统一准入；旧字段（Goal ID、`assistant_tracking` 来源、`object_key`、`loop_cfg`/`loop_state` checkpoint、task job ID、`root_run_id`/`continues_run_id`、`approvals.later` 续跑、会话链接）一次性无损迁移；写 `automation.migration.v1` KV 标记，幂等、不删数据、坏 JSON 保留并报告；`cron.add` 建 Goal+Task 原子化，任一步失败回滚不留孤儿 Goal；Web Goals/GoalTracking/GoalLoop 文案/状态对齐、不露内部 loop/trigger 键。
  - **精简 Spec（T4）**：只维护本双入口；`memory.md` 留注册路径但改为短契约；旧背景归档 `docs/design/archive/memory-legacy.md`；`recall-fix.md` 保留 P@5/MRR/延迟原始数据并加历史横幅；陈旧 `docs/design/` 文档加历史/替代横幅；`prompts/REGISTRY.toml` 新增 `design.decisions` doc 条目；`check_annual_docs.py` 常量对齐 45/30、新增双文档存在检查；`check_ratchets.sh` 接入年报文档检查与品牌生成物检查。
- **理由**：年报是独立能力，不应污染 Core 主流程；数字口径必须单一权威且诚实呈现缺失；品牌标复用避免“近似自绘”与许可遗失；自动化迁移必须幂等可审计；文档双入口减少循环返工。
- **代码落点**：`core/src/pam/modules/REGISTRY.toml`（Wave 4 T1 登记 `annual_report`），`core/src/pam/annual_report/census.py:CENSUS_VERSION`（HEAD 基线 19；Wave 4 升级至 20）、`core/src/pam/annual_report/rpc.py:_remember` 与 `_preview`/`_publish`、`core/src/pam/annual_report/billing.py:build_billing` / `ratio_specs` / `bill_flags` / `present`、`core/src/pam/annual_report/render.py:boot_payload` / `_strip_full_letter` / `render_html`、`core/src/pam/annual_report/brand_marks.py:BRAND_MARKS`、`core/src/pam/tasking/tasks.py`、`core/src/pam/tasking/goals.py`、`core/src/pam/tools/cron/__init__.py`、`web/src/pages/Goals.tsx`、`web/src/pages/TaskTracking.tsx`、`web/src/lib/goalLoop.ts`、`core/src/pam/prompts/REGISTRY.toml:design.decisions`、`ops/ci/check_annual_docs.py`、`ops/ci/check_ratchets.sh`、`docs/design/DECISIONS_AND_BOUNDARIES.md`、`ARCHITECTURE_FEATURE_LEDGER.md`。
- **后果**：T1–T3 与 T4 必须同批合并后跑真实克隆年报与门禁；T4 **不得**编辑 `docs/design/annual-report.md`、`core/src/pam/*` 运行时、`FACTS.yaml`、`core/UNITS.toml` 或 `core/src/pam/modules/REGISTRY.toml`；在 T1/T2/T3 合并前，HEAD 基线仍按 `CENSUS_VERSION=19` 与现有年报特判运行；Wave 4 合并后升级至 20，不得把 Wave 4 目标写为已上线事实。
- **替代的旧决定**：年报特判散落 Core / 旧 `proactive.py` / 直连与中继两套访客渲染 / 零件径复用的全局自绘近似标 / 自动化旧数据无标记改装 / 多份平行 Spec。

## 3. 模块所有权与跨 Track 契约

| 所有权面 | 唯一真相 / 边界 | 负责文件（`file:symbol`） |
|---|---|---|
| 现行架构台账 | 只写现状、不追加流水；唯一当前状态入口 | `ARCHITECTURE_FEATURE_LEDGER.md` |
| 决策与边界 | 固定字段、含 PENDING SIGN-OFF；不再新增同义决定页 | `docs/design/DECISIONS_AND_BOUNDARIES.md` |
| 设计领域索引与注册表 | `design.index` / `design.decisions` / `memory.design` doc 条目；`design.check() == []` | `docs/design/README.md`、`core/src/pam/prompts/REGISTRY.toml`、`core/src/pam/base/design.py:check` |
| 过期设计稿 | `docs/design/archive/` 或原路径页头历史横幅；不新增旧品牌白名单 | `docs/design/archive/memory-legacy.md`、`docs/design/README.md` |
| `pam.db` 结构与迁移 | schema、备份门禁、v3 迁移、清表逻辑删除 | `core/src/pam/store/db.py:SCHEMA_VERSION` / `_pre_upgrade_backup` / `_migrate` |
| `agent_sessions.db` | 外库 schema、成对备份、迁移校验、反向/快照回滚 | `core/src/pam/store/agent_sessions.py:migrate` / `rollback` / `verify_pair` |
| 隐私输入边界 | 所有模型/跨会话输入唯一过滤点；fail-closed | `core/src/pam/mem/privacy_scope.py:PrivacyScope` / `load` |
| 隐私遗忘执行 | 表/文件注册清册、补偿队列、全表面核验 | `core/src/pam/mem/forget.py:Forget`、`core/src/pam/mem/forget_run.py:ForgetReport` / `verify_scope` |
| 记忆检索索引 | 单 `memory_fts` 投影；索引可重建；不复建多套候选 | `core/src/pam/mem/memory.py:rebuild_index` / `reindex_batch` |
| 访问记忆写入 | claim 字段规范化、provenance、状态机 | `core/src/pam/mem/memory_source.py:add_claim` / `transition` |
| 上下文注入 | 唯一模块化拼装与预算/可观测清单 | `core/src/pam/turn/context_assembler.py:ContextAssembler` / `window_budget_plan` |
| 模型并发权威 | 唯一模型并发与物理容量；无固定 K/Q 绕行 | `core/src/pam/model/model_gate.py:ModelGate` / `capacity_of` |
| 来源/档位 | 唯一 origin 与 tier 映射 | `core/src/pam/jobs/origins.py:holds_owner_gate` / `tier` |
| 目标/任务/循环 | 各自 run 表、共享统一准入；旧数据迁移标记 | `core/src/pam/tasking/goals.py`、`core/src/pam/tasking/tasks.py`、`core/src/pam/jobs/admission.py:Admission` |
| 年报能力 | 插件边界、`CENSUS_VERSION`、billing 权威、分享隐藏长信、品牌标 | `core/src/pam/modules/REGISTRY.toml`（T1）、`core/src/pam/annual_report/census.py:CENSUS_VERSION`、`core/src/pam/annual_report/billing.py:build_billing`、`core/src/pam/annual_report/render.py:boot_payload`、`core/src/pam/annual_report/brand_marks.py:BRAND_MARKS` |
| 文档/CI 门禁 | 年度口径、双文档存在、图标数字、品牌生成物接入早失败 | `ops/ci/check_annual_docs.py`、`ops/ci/check_ratchets.sh`、`core/tests/test_design.py`、`core/tests/test_wave4_lean_spec_docs.py` |

**跨 track 契约（Wave 4）**
- T1 拥有 `docs/design/annual-report.md` 与年报插件边界；T2 负责年报口径/断言；T3 负责品牌标复用与自动化迁移/UI；T4 只改治理文档与文档/CI 测试，**不碰** T1/T2/T3 源码与 `annual-report.md`；T5 在独立 eval 仓，不改本仓。
- 合并顺序：T4 文档/CI + T1 插件边界 → T2 正确性（与 T1 的 `render.guest_html` / widget 签名互相依赖，同批合）→ T3 品牌/自动化 → T5 eval 套件对合并后产品树；合并前按 allowlist 做文件不交集检查。
- T4 不直接编辑 `FACTS.yaml`（遵守 FactStore 规则）、不编辑 `REGISTRY.toml`（modules）/`UNITS.toml`/运行时 `core/src/pam/*`/`web/src/*`。
- 所有门禁绿灯后再部署与验证；任何脚本/文档不得声称未跑过的真机或生产验收已完成。

## 4. 拒绝的反模式（不许回头）

1. **不做多前台双写流 / 不重开双写 Hybrid 默认**：单前台主管 + 单权威 Core；`desk_hybrid` 保持默认关隐藏并保留数据。
2. **不写死并发 K/Q、不保留越限绕行**：ModelGate 是唯一模型并发权威；容量按物理资源动态算；不按 `kind==OWN` 粗判免费。
3. **不把自主编排与高敏开关混为一谈**：`orchestration.unlimited` 独立；付费防火墙不得被自动扩展绕过。
4. **不做 XML fallback / 不把无原生 tools 模型设为主力**；不在锁内跑耗时应答；不用整套 `quick` 重跑覆盖有效证据。
5. **不新增第二套隐私/遗忘过滤**：所有模型输入面复用同一 `PrivacyScope`；遗忘验证按注册表全表面重扫，不维护手写核对列表。
6. **不保留多套记忆召回入口**：单 `memory_fts` 投影（trigram+bigram）；不复建 `memory_items`/旧 claim 全表 `LIKE`；不恢复死模块 `memory_vectors.py`。
7. **不建 `compaction_boundaries` 等重复表，不维护多套压缩边界规则**：复用 `compactions` + `session_seq` + `settled_turn_seq`；摘要提交必须 CAS。
8. **不静默跳过备份/不删迁移原数据/不把 `verified_clean` 建在吞掉错误之上**：任何备份失败直接中止；迁移先校验再切读写；错误否决 clean。
9. **不再新建同义架构总览 / 平行大部头 / 追加式台账**：只维护 `ARCHITECTURE_FEATURE_LEDGER.md` + `docs/design/DECISIONS_AND_BOUNDARIES.md`；旧稿标历史或归档，不删历史。
10. **不承接旧品牌残留**：新增文档不得出现旧品牌写法；不新增品牌白名单豁免；旧标识符只留在唯一数据表与既有豁免内。
11. **不把 PENDING SIGN-OFF 写成已实现事实**：未签字项必须显式标明并保持现有可回退行为。
12. **不做跨 track 越界编辑**：T4 不改运行时/年报设计文档/`FACTS.yaml`/模块注册表/`UNITS.toml`；T1/T2/T3 不改本双文档。

## 5. PENDING SIGN-OFF 与用户签字记录

未签字项继续标 `PENDING SIGN-OFF`，按现有行为运行，不得在 UI/台账/验收中暗示已切换；已签字项按下面的日期与范围生效。

### 2026-12-27 用户签字（已生效）

1. **单一「无限模式」开关**（已签字）
   - 日期：2026-12-27。
   - 矛盾：`edition.unrestricted` 与 `orchestration.unlimited` 两路并存会裂脑，且浏览器人机验证、高敏手机模块与跨设备 / 跨 Agent 编排是否共用一个开关未定。
   - 决定：用户拍板「一个开关吧」：`edition.unrestricted` ↔ `orchestration.unlimited` 统一为唯一的「无限模式」持久开关，`policies/edition.toml` 是唯一持久来源；付费防火墙（`paid_fallback` / `bg_paid` / `_model_unlimited_eligible`）严格保留。
   - 代码落点：`core/src/pam/conf/edition.py:unrestricted` / `orchestration_unlimited` / `set_orchestration_unlimited` / `routes`，`web/src/pages/Permissions.tsx:UnrestrictedRow`，`web/src/lib/orchestration.ts`。
   - 后果：两类 RPC 写入同一个开关并各发 `edition.updated` / `orchestration.updated` 两个事件；双开关并存状态不再作为产品口径。
2. **迁移前快照 7 天自动清理**（已签字）
   - 日期：2026-12-27。
   - 矛盾：升级 / 迁移前成对快照会长期占用磁盘，回滚保留窗口未定。
   - 决定：用户拍板「7 天吧」：`policies/retention.toml` 新增 `[migration_backups] keep_days = 7`（0 = 不自动清）；超过 7 天的 `migration-v2-v3-*` 与 `pre-upgrade-v*.db*` 由每日清理自动删除，`*.tmp` 进行中项跳过，有 manifest 时按 `created_at` 计龄，否则按 mtime；Forget 立即删除快照的路径保持不变。
   - 代码落点：`core/src/pam/prompts/policies/retention.toml`，`core/src/pam/store/agent_sessions.py:prune_upgrade_copies`，`core/src/pam/store/retention.py:daily`。
   - 后果：回滚保留窗口为 7 天（自动清理）；遗忘 / 删除仍不受保留天数限制，立即清掉快照。
3. **`MEMORY.md` / `USER.md` 保持用户可编辑**（已签字）
   - 日期：2026-12-27。
   - 矛盾：记忆文件既是用户可编辑文件又是 claims 的展示来源；只读投影提案会影响用户直接编辑。
   - 决定：用户确认 `MEMORY.md` / `USER.md` 继续用户可编辑，不改为只读投影；不按只读投影运行。人设文件 `SOUL.md` / `IDENTITY.md` / `AGENTS.md` / `TOOLS.md` 维持原边界。
   - 代码落点：`core/src/pam/mem/memory_files.py`（整份 / 逐行编辑保持）。
   - 后果：Q6 的保留可编辑口径继续生效；只读投影提案关闭。
4. **Plan 1B：单前台主管 + 多后台并行 + `task_steer` + 异步 `/compact`**（已签字）
   - 日期：2026-12-27。
   - 决定：用户锁定 Plan 1B —— 单前台主管、多后台真并行、统一 `task_steer` 补充输入、异步 `/compact` 锁定；不建多前台双写流。
   - 代码落点：`core/src/pam/turn/session_loop.py`、`core/src/pam/jobs/task_steer.py`、`core/src/pam/turn/turn_compaction.py:_compact_rows`、`web/src/lib/chat.ts`。
   - 后果：主聊不被长任务锁死，后台任务可见可补充；异步 `/compact` 行为锁定。
5. **新 Web 在 v0.6.3 Core 上隐藏 `QuotaPanel`**（已签字）
   - 日期：2026-12-27。
   - 矛盾：v0.6.3 Core 的 capability snapshot 形态与当前 Web 的额度展示不完全一致。
   - 决定：用户接受新 Web 在 v0.6.3 Core 上隐藏 `QuotaPanel`（能力不足时不展示、不报错）。
   - 代码落点：`web/src/components/QuotaPanel.tsx`、`web/src/lib/quota.ts`。
   - 后果：混版（新 Web + v0.6.3 Core）不显示额度面板；新 Web + 新 Core 正常显示。

### 仍未签字（PENDING SIGN-OFF）

1. **忘记话题与跨会话通信**（`PENDING SIGN-OFF`）
   - 日期：待用户确认。
   - 矛盾：`comm_deliveries.text` 是跨会话模型输入；`forget_block` 是否也阻断后续转发尚未拍板。
   - 拟议决定：确认 `forget_block` 是否禁止后续 `comm_deliveries.text` 进入接收会话；若是，复用同一 `PrivacyScope` 在单一输入边界检查，不另写过滤。
   - 现状代码：`core/src/pam/comm.py` 已接入 `PrivacyScope.load` 清洗；完整阻断语义**待签字**。
2. **`agent_sessions.db` 外置范围**（`PENDING SIGN-OFF`）
   - 日期：待用户确认。
   - 矛盾：物理拆库跨 40+ observation 消费者、备份恢复与遗忘路径；影响面大。
   - 拟议决定：确认是否接受该物理拆库边界；最少搬 `agent_ingest_files`、Agent observations/bodies 与对应 ingest source 水位。
   - 现状代码：Wave 3 已按最小范围落地（`core/src/pam/store/agent_sessions.py:migrate`，`SCHEMA_VERSION=3`）；扩展搬表范围与产品签收**仍为 PENDING SIGN-OFF**，不得据此继续扩大。
3. **压缩 settle 边界**（`PENDING SIGN-OFF`）
   - 日期：待用户确认。
   - 矛盾：手动 `/compact` 是否也只能压缩 `settled_turn_seq` 之前的已完成回合；不同触发器若各定边界会出现口径分叉。
   - 拟议决定：所有触发器共用 `settled_turn_seq` 安全边界；当前 `core/src/pam/turn/turn_compaction.py:_compact_rows` 按该边界实现，但产品签收**仍为 PENDING SIGN-OFF**。

## 6. 硬件与生产安全红线

- **生产隔离**：不碰 `~/.pam`、`daheng` 生产服务 `18810`、正式站点 / 公网中继 / OTA manifest；不重启生产进程；不写密钥、令牌或用户原文到日志/文档。
- **测试隔离**：优先隔离临时目录 / 临时 Core / 克隆库；真实库先复制再打开，源库只读；不改写共享测试数据。
- **硬件红线**：测试环境不占用 GPU、不修改网卡/路由/防火墙；不使用或创建 `172.21.0.0/16` 网络；不跑重负载压测影响他人。
- **发布红线**：未获用户明确确认不 `git commit` / `push` / 部署 / 发布 / 触达真实用户设备；不在测试分支改 `VERSION`/发布配置；不声称未跑过的真机/生产验收已完成。
- **数据红线**：迁移前强制成对可验证备份且校验通过；备份失败或磁盘不足直接中止；不回退到“先跳过、后补救”；遗忘/删除必须按统一 `PrivacyScope` + `Forget` 全表面核验。
