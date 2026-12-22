# 账号与本地数据：登出、切号、删号、重装各清什么

FAMILIAR 是单用户：一台 Core 就是一个人的全部数据，端上（Web、Android、Mac）只存连接这台 Core 需要的东西和少量界面偏好。已登录的设备一直用令牌续着、不用再输口令（新设备要口令、加入链接或已登录设备确认），所以 参考项目 那套「登出时问要不要留下这个账号的聊天」（其 `docs/sync.md` 的 C12）在 FAMILIAR 里大部分不成立。这页把它对到 FAMILIAR 的四个事件上，写清每样状态归谁、每个事件之后还在不在。

依据：`main` 上的代码（2026-11-09）。改了下面任何一处的存放位置或清理行为，同一个提交里改这张表。

## 四个事件在 FAMILIAR 里是什么

| 参考项目 的事件 | FAMILIAR 对应 | 现在的入口 |
|---|---|---|
| 登出（sign out） | **没有**。最接近的是「这台设备被移除」：另一台设备在设备页点移除（`devices.remove`）。设备不能移除自己（CONTRACT「设备」：界面不给本设备移除入口） | 设备页 |
| 切号（switch） | **换一台 Core**：设置 › 用我自己的机器，配对另一台 Core（自选入口 `custom_entry`），或清掉自选入口回到出厂入口 | 设置 › 用我自己的机器 |
| 删号（delete account） | **没有账号可删**。最接近的是「重置数据」（`data.reset`）：删用户数据，保留登录和设备 | 设置 › 数据控制 |
| 重装 | 同 参考项目：卸载 App / 清浏览器站点数据 | 系统 |

所以端上不需要 参考项目 的「按账号把数据挪进 `accounts/<hash>/`」：聊天、记忆、目标、任务都只在 Core 里；端上唯一的聊天内容是 Web 的冷启动首屏缓存（见下面 Web 表），只按账号存、被移除和退出登录时删掉。

## Core 侧

| 状态 | 在哪 | 归谁 | 设备被移除 | 端换到别的 Core | 重置数据 | 导出 / 导入 |
|---|---|---|---|---|---|---|
| 聊天、消息、记忆、目标、点子、任务、日记、产物、工作区文件 | `pam.db` 的用户表、`diary.db`、`workspace/` | 这台 Core 的用户 | 留着 | 留着（端看不到） | 删（`data_controls.wipe`；工作区版本库重建） | 导出包里有；导入覆盖 |
| 这台设备的令牌 | `auth_tokens` | 设备 | 全部吊销（`auth.remove_device`），之后 login / refresh 回 403 `device_removed` | 留着，过期作废（access 12 小时、refresh 90 天） | 留着 | 不导出、导入不覆盖（`KEEP_TABLES`） |
| 设备行（名字、移除标记） | `devices` | 设备 | 记 `removed_at`、清自定义名字；`rejoin: true` 登录时清掉标记 | 留着 | 留着 | 同上 |
| 节点登记（invoke 能力） | `nodes` | 设备 | 删 | 留着 | 留着 | 同上 |
| 授权记忆（放行 / 拒绝） | `grants` | 用户 | 留着 | 留着 | 留着 | 同上 |
| owner 口令、claim、联网方式、模型来源（封着 key） | kv `owner.*`、`network.*`、`models.*` 等（`KEEP_KV`） | 用户 | 留着 | 留着 | 留着 | 同上 |
| 连接器、技能 | `workspace/connectors`、`workspace/skills` | 用户 | 留着 | 留着 | 留着 | 不导出、导入不覆盖（`SKIP_WS`） |
| 导出包、缓存、上传中的分块 | `exports/`、`cache/`、`upload-sessions/` | 用户 | 留着 | 留着 | 删 | — |
| 原始摄取仓（含截图照片副本）、答应过的事、云浏览器登录态、工作流运行目录、混合模式副本、其他 AI 工具的 hook、运行日志（含引擎安装日志）、App 自学知识、问题报告 | `raw/`、`promises.jsonl`、`browser/`、`wf_runs/`、`replica/`、`agent-hooks/`、`logs/`、`app_knowledge/`、`reports/` | 用户 | 留着 | 留着 | 删（`USER_DIRS` / `USER_FILES`，先挪到 `reset-trash/`，做完才删；日志就地清空；hook 按设置重写或卸掉） | 不导出 |
| 指向已删东西的授权 | `grants` 里 `session_id` / `scope_type` 是 turn、schedule、idea 的 | 用户 | 留着 | 留着 | 删（`_drop_orphan_grants`），恢复后指向包里不存在的也删 | — |
| 自动备份 | `backups/bak_<id>.zip`（最近 2 份；重置时标 30 天过期或一起删） | 用户 | 留着 | 留着 | 留着 | 不导出 |
| 混合模式的同步与远程调用状态（会话写权与 epoch、推送回执、替对端跑的工具调用和私有帧、本机待上送日志与租约、在跑的回合） | `session_owner`、`session_push_receipts`、`remote_*`、`session_log*`、`session_local_owner`、`pending_remote_calls`、`hybrid_turns`（`HOST_TABLES`） | 这台和它配对的 Core | 留着 | 留着 | 留着（epoch 只能往上走、按 id 去重不重做；换数据时不往对端推删除） | 不导出、导入不覆盖（并进 `KEEP_TABLES`，逐张理由在 `tests/test_data_classify.py`） |
| 混合模式隔离下来的迟到写入 | `session_conflicts` | 用户（聊天原文） | 留着 | 留着 | 删 | 不导出、导入不覆盖（`LOGIN_TABLES`） |

每日冷备（`backup_daily.py`）打包整个数据目录（跳过日志、缓存、浏览器 profile），所以上表所有行都在冷备里，令牌也在。冷备文件 0600，放在数据目录之外。

## 恢复与重置

照原则 28（数据只在用户自己的 Core 上、能带走、能删干净）和决定 D30（从备份恢复后哪些自动跑）。
恢复（上传的包 / 「用这份恢复」）和重置的共同流程由**操作对象**（`data_operations.py` 的 `DataOperation`）执行，RPC 只是等待方：

1. **执行归属**：RPC 校验包、量空间（只读，不产生记录）之后把执行交给操作对象——它被服务强引用，持有 `_lock`、`freeze`、导入输入的暂存目录和全部中间件。
   请求超时 / 断开只撤销**等待关系**（detach），不取消活操作：锁、冻结、暂存目录都不跟着请求退出（以前 `finally` 随请求删暂存、放锁、解冻，后台换库就用到已删输入、还会让第二个操作进来）。
2. **关准入再排空**（`store/admission.py`）：先原子地关掉这次真正会替换的资源（db / 日记 / 工作区 / 记忆文件 / raw / 备份，重置另加用户目录与导出）的写提交准入，再等已有的在途提交真的结束。
   写属主在最终提交段里过同一道门：`Workspace.write`、`memory_commit.commit`（用户保存与后台写回同一个入口）。资源正被替换就当场拒绝，不排队；门内的写者先做完，新写者插不进来。
   这条路取代了「freeze 开着 / `_busy()` 为假就等于没有写者」的假设——`freeze` 仍然只是停新回合的产品行为，`db.exclusive` 只覆盖库锁。
3. **冻结**（`freeze.py`，T-088）：`app.freeze.hold(op)` 由操作持有。期间新消息不开回合，记下原参数、回 `queued:true`，换完照原样接着发（原会话没了发到主聊天）；`Scheduler.tick` 不跑；后台任务的 `Background.paused()` 为真，已在 `step_yield` 里等的那一步醒来发现换过库就放弃（`Yielded`），不把旧库的东西写进新库；`run_turn` 开头也等冻结结束。
4. **先备份，再落 prepared**：`make_backup` 在真线程里做完才往下（完成句柄拿的是线程的最终结果，不把「等不下去」当成「已经做完」）；然后写持久记录 `data-op.json`（带 `format`/`version`、阶段、固定参数、备份与暂存引用、资源与代），**首次破坏性改写之前**落盘。
5. **换库**：`apply_archive` / `wipe`（纯数据变换，正式入口只有操作属主），事件循环线程里一次做完；`raw/` 等目录先挪到 `reset-trash/`。之后重建工作区版本库（真线程）、`db.reopen_readers()` 收回旧读连接、`ws.invalidate()` 让旧 revision 的缓存作废、`settle_restored`、`_reinit`。
6. **结论先落盘，再开门**：所有资源到目标态后**先把记录写成 `committed`**，再做前向收尾（重置的 `delete_backups` 选择、删 `reset-trash/`、临时目录、重写 agent hook），然后才放开维护准入、解冻（`freeze.epoch` +1）、放锁，最后按原契约回成功。绝不先开门再落结论。
7. **失败就回退**（T-089）：已经落过 `prepared` 之后任何一步失败（含取消）→ 等还在跑的线程真的结束，用开始时的备份 `apply_archive` 回去、放回 `reset-trash/`、重建、`_reinit`，记录写 `rolled_back`，主聊天发一条说明（哪份备份、在哪能看到），RPC 回 `rolled_back` 带同一句话。回退也失败 → 记录与恢复材料都留着、相关写入口**不放行**、回 `internal` 并指向那份备份，绝不删标记假装正常。
8. **被杀之后**：Core 启动、`App.init` 之前（只有拿到数据目录锁的 Core 才跑，见 `one-core.md`）按记录里的阶段处理：`prepared` / `applying` = 从未放行新写者，回退到前态并写 `rolled_back`；`committed` = 只补收尾，绝不回退。旧版本留下的记录没有 `format`、证明不了方向（可能是「取消之后又收下了新消息」）：**不自动回退、不清理、相关写入口保持关闭**，由 `data.recovery.status` 呈现、`data.recovery.decide` 让操作者在「保留当前数据只做一致性收尾」和「明确用那份备份覆盖」之间选一条。
9. **导出**不是这一类：只要执行归属（不写记录、不冻结、不换代）。`make_export` 先构建新包（`.part` → 改名发布）、成功后才回收之前那份完整导出；空间不够或构建失败时上一份完整导出现在照旧可下载。发布后、清旧前被杀只多留几个完整包，启动 / 下一次收尾按完整已发布清掉旧项。

**下载自动备份**：备份原件只遮配置过的 key（它是第 7 步的回退点，按格式认的规则会误伤聊天原文，回退后就找不回来了）；用户点「下载」时 `data.backups.download` 先在 `exports/` 做一份按导出规则全面遮过的副本再给，备份原件不出这台主机。

**确认是本人**（R3-37）：Mac / Android 壳弹系统验证；网页、Windows 壳设了登录口令就输口令。没设登录口令时（用户 11-12）：这台以外还有已登录的本人设备 → 在那台上点「允许」（`data.confirm.*`，做法同新设备登录确认）；没有 → 手动输入「删除全部数据」，从发起起等满 10 秒才认。恢复、导入、重置同一规则，倒计时在 Core 算。

**已知限制**（用户 11-12 定这一版不加强）：`verify:{device:true}` 只认 `macos` / `android` 连接，但平台是端上 hello 自报的，Core 不另行核实——拿到一枚普通令牌的人自称 Mac 就能跳过系统验证。要堵上得让壳在系统验证后拿设备密钥签名、Core 验签，留到以后。

数据库坏了（打不开、`database disk image is malformed`）：启动时 `db_salvage.py` 把坏文件挪成 `pam.db.corrupt-<时间>`，新建一个空库、按表把还读得出的行拷进去，主聊天说丢了哪些表多少行；一行都抢不出来就空库起来并记 kv `data.salvage`，数据控制页顶上提示去「自动备份」里选一份「用这份恢复」。

## Web（浏览器）

存在 `localStorage`，键都以 `pam.` 开头；Mac 壳内的页面不存会话，交给原生（见下一节）。

| 状态 | 键 | 归谁 | 被移除 | 换 Core | 重置数据 | 清站点数据 / 重装 |
|---|---|---|---|---|---|---|
| 会话（access / refresh token、名册、`core_pub`） | `pam.session` | 设备 | 留着；连接停在「这台设备已从 Familiar 移除」，点「重新连接」带 `rejoin` 重新登录 | 被新登录覆盖 | 留着 | 没了；Core 本机、或这台 Familiar 还没有主人时的首台设备自动登录，其余要口令 / 加入链接 / 他机确认（`identity-system.md` §5） |
| 设备 id | `pam.node_id` | 设备 | 留着（`rejoin` 用同一个 id） | 留着 | 留着 | 没了；下次生成新的 `web-<8 位>`，设备页多一台 |
| 续推位置 | `pam.seq.<core_id>`、`pam.lastcore` | 设备，按 Core 分开 | 留着 | 新 Core 用自己的键 | 留着；Core 那边 events 清了，hello 回的 seq 更小时端上跟着改小 | 没了；从头拉 |
| 自选入口 | `pam.custom_entry` | 设备 | 留着 | 换成新的，或清掉 | 留着 | 没了 |
| 冷启动首屏缓存（主聊天最近 30 条已写完的消息、会话列表前 80 条；`lib/bootCache.ts`） | `pam.boot.v1` | 这台 Core 的用户（缓存，带 owner_id，换账号不读上一个的） | **删掉**（连接进「已移除」或登录回 `device_removed` 时） | 留着旧账号的，但 owner_id 对不上不显示，连上后被新的覆盖 | 留着，连上后被空的覆盖 | 没了 |
| 主聊天 id、名字和头像缓存、账号卡缓存 | `pam.main_session`、`pam.identity`、`pam.account` | 这台 Core 的用户（缓存） | 留着 | **留着旧 Core 的**，连上新 Core 后被覆盖 | 留着 | 没了 |
| 界面偏好（主题、标签顺序、通知、目标列表、搜索记录、开发者选项等） | `pam.theme`、`pam.tab_order`、`pam.notify`、`pam.goals.listopts`、`pam.search_recent`、`pam.dev` … | 设备 | 留着 | 留着 | 留着 | 没了 |
| 剪贴板口令 | `pam.share.pending`、`pam.share.seen` | 设备 | 留着 | 留着 | 留着 | 没了 |

## Android

会话在加密 SharedPreferences `pam_secure`（`data/SecureStore.kt`，MasterKey AES256_GCM；密钥失效时删掉重建）；其余偏好是普通 SharedPreferences。`AndroidManifest.xml` 设了 `allowBackup="false"`：不进系统备份，重装一定从空开始。

| 状态 | 在哪 | 归谁 | 被移除 | 换 Core | 重置数据 | 重装 |
|---|---|---|---|---|---|---|
| 会话（core_url、令牌、owner_id、名册、`core_pub`、`last_seq`） | `pam_secure` | 设备 | 留着；设备页显示「这台设备已从 Familiar 移除」+「重新连接」 | 被新登录覆盖 | 留着 | 没了；Core 本机、或这台 Familiar 还没有主人时的首台设备自动登录，其余要口令 / 加入链接 / 他机确认（`identity-system.md` §5） |
| 设备 id | `pam_plain` `node_device_id`（`android-<ANDROID_ID>`，取不到时随机 UUID） | 设备 | 留着 | 留着 | 留着 | 文件没了，但 `ANDROID_ID` 对同一签名、同一用户不变，重装后**还是同一个 id**，设备页不会多一台；随机 UUID 那种才是新的 |
| 自选入口、首次引导 / 告知已读、剪贴板口令 | `pam_plain` `own_machine_*`、`onboarded`、`disclosure_v1`、`pending_share_code` | 设备 | 留着 | 自选入口换成新的或清掉 | 留着 | 没了 |
| 这台手机给 Core 的权限（invoke） | `pam_node_perm` | 设备 | 留着（Core 那边节点登记已删，重连时重新登记） | 留着 | 留着 | 没了 |
| 渠道、通知状态、界面偏好、搜索记录、灵感运行记录 | `pam_channels`、`pam_notify_state`、`ui`、`nav`、`search`、`bots`、`inspiration_runs` | 设备 | 留着 | 留着 | 留着 | 没了 |

## Mac App

UserDefaults 存 node_id、名册、`last_seq`、`core_pub`、自选入口、本机 Core 地址、`device_removed` 标记；刷新令牌在 Keychain（`Store.swift` 的 `Keychain`，服务名按 bundle id 区分）；服务器 SSH 凭据在另一个 Keychain 服务（`CredentialVault.swift`）。

| 状态 | 在哪 | 归谁 | 被移除 | 换 Core | 重置数据 | 删 App 重装 |
|---|---|---|---|---|---|---|
| 刷新令牌 | Keychain | 设备 | 留着（已作废）；`device_removed` 置 true，界面提示重新登录 | 被新登录覆盖 | 留着 | **还在**：macOS 删 App 不删 Keychain 项和 UserDefaults，重装后按「不是首次」处理（`FirstRun`） |
| node_id、名册、`last_seq`、`core_pub` | UserDefaults | 设备 | 留着 | 名册、`core_pub` 换成新 Core 的 | 留着 | 同上，还在 |
| 自选入口 | UserDefaults `custom_entry` | 设备 | 留着 | 换成新的，或清掉 | 留着 | 还在 |
| 服务器 SSH 凭据 | Keychain（凭据 Vault） | 用户 | 留着 | 留着 | 留着 | 还在；在 App 里删 |
| 本机 Core 的数据目录（「这台 Mac」模式） | `~/.pam-core`（`LocalCore.swift`；更早的 `~/.pam` 保留不动） | 用户 | 留着 | 留着 | 删用户数据（同 Core 侧） | 还在；删 App 不动它 |
