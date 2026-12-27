# 待办总表（还有没有漏的需求）

> **历史基线（2026-11-17，已归档语义）**：本文只保留当时的待办总表与基线，不代表现状；现行决策与边界见 [DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md)，项目现状见 [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md)，过期设计稿归档在 [archive/](archive/)。

**2026-11-17 补注**：下面的基线已过期（线上现为 0.3.9.84，集成线 `claude/next-merge-1113` 已合并 R1～R7、`llm_kinds`、卡按钮文字交给模型、遗忘移出事件循环等；相关现行记录见 [DECISIONS_AND_BOUNDARIES.md](DECISIONS_AND_BOUNDARIES.md) 与 [ARCHITECTURE_FEATURE_LEDGER.md](../../ARCHITECTURE_FEATURE_LEDGER.md)）；当前的未做 / 未合并清单以 `familiar-demo-videos/raw/audit/OPEN-ITEMS-20261117.md` 为准，治理方案见同目录 `PLAN-governance-20261117.md`。

状态：基线 `gitee/release/0.3.9.3-next`（`bb52e6a89`，线上 0.3.9.75）+ 本分支 `claude/backlog-sweep` 的修复。只登记事项和处理建议，不写时间估算；产品取舍只给推荐，不替用户定。

**来源缩写**：`R:` = 合并员 / 测试员 / 调查员 / 运维留在 `pam-wt-next-merge/.xj-cursor/` 的报告（取报告名前几个字，括号里是行号或章节）；`D:` = `docs/design/` 下的文档；`C:` = `CHANGELOG.md` `[Unreleased]` 的行号（本分支改动前）。
**「阻塞发版」**：写「是」的才拦发版；没写「是」的都不拦。目前没有「是」。
**这张表和别的文档的分工**：决定本身在 [decisions-log.md](decisions-log.md)，这里只记「决定之后还剩什么没做」。

---

## 0. 汇总

| 分组 | 条数 | 说明 |
|---|---|---|
| 一、已完成 | 26 | 已在发布线（`C:` 或 commit 可查） |
| 二、进行中 | 15 | 五条在途分支覆盖的 + 用户自己列的「已知没做」 |
| 三、漏掉的 | 16 | 其中 5 条本分支已修（M-01～M-05，各带测试或只改注释 / 文档），其余 11 条只登记并给建议 |
| 四、需要用户定 | 17 | 每条推荐项在前 |
| 五、明确不做 | 11 | 依据是用户原话或决定编号 |

---

## 一、已完成

| ID | 事项 | 来源 | 状态 | 建议处理 | 阻塞发版 |
|---|---|---|---|---|---|
| D-01 | 删「使用官方云」入口和 Mac 官方云账号客户端（决定 1） | R:需求对账（P1-3）；C:49 | 已合并 | 无。核实：`rg "官方云" web/src android/app/src/main/res/values macos/Sources` 无命中 | 否 |
| D-02 | 删数据去向类说明卡与确认（决定 3）：兑换口令、采用通道不再弹确认 | R:需求对账（P1-2）；C:49 | 已合并（iOS 两张告知页是否保留见 U-01） | 无 | 否 |
| D-03 | 随包安装脚本与源头一致（决定 4、7） | R:需求对账（P1-1） | 已合并 | 无。核实：`node cli/scripts/sync-data.mjs --check` 退出码 0（本次已跑） | 否 |
| D-04 | 分享方默认通道、去掉确认框 | R:需求对账（P1-4）；C:18 | 已合并 | 内置通道的显示名已改叫「默认通道」，见 U-06 | 否 |
| D-05 | 搜索默认只用 grok+Bing，grok 脚本位置可配置 | R:需求对账（P1-4）；C:19 | 已合并；duckduckgo 代码下个版本删，见 P-14 | 无 | 否 |
| D-06 | 局域网扫描只扫本机所在子网，不会碰 172.21（决定 11） | R:需求对账（P1-5）；C:21 | 已合并 | 无 | 否 |
| D-07 | 基础搜索能力：按需工具提示先加载、漏填 action 带可选动作并按参数推断、时效性事实先联网、核心集补守卫 | R:基础搜索能力核查（P1-1、P1-2、P2-2、P2-4，行 228-283） | 已合并（`98abc56d4`、`58545e59d`、`045ec463f`） | 其余两条（答复带来源、技能检索下限）是产品取舍，见 U-02 | 否 |
| D-08 | 定时任务失败后重试先看做到哪、对外动作不重复；超时不再自动重试（决定 21 的一部分，R-04） | D:request-lifecycle.md:341；C:22 | 已合并 | 后续项见 P-07 | 否 |
| D-09 | 等算力有统一过期（24 小时）和原因（R-05） | D:request-lifecycle.md:347；D:task-system.md:93 | 已合并 | F-3、F-9 见 U-09 | 否 |
| D-10 | 朋友自报档位在分享方最高按第 3 档排（R-07） | D:request-lifecycle.md:357；`core/src/pam/model/model_gate.py` `friend_tier` | 已合并；头部注释已在本分支改对 | 无 | 否 |
| D-11 | 并发按活跃并发算（决定 22 的基础） | C:45 | 已合并 | 统一任务管理器见 P-01 | 否 |
| D-12 | 三本账对账（R-02 的一部分） | D:request-lifecycle.md:329、D:share-risk-unify.md | 已合并（分享方 / 兑换方 / 中继） | `usage` 表来源维度、挂 run_id 见 P-08 | 否 |
| D-13 | R-08 兑换与登录限流（用户说已修） | D:request-lifecycle.md:363 | 已合并 | 无 | 否 |
| D-14 | 引擎安装失败分类（网络、磁盘、权限、系统太旧、没能启动）；Mac / Windows / Linux 一键装本机引擎；卸载只清 Familiar 自己装的 | R:引擎与Core两体系情况矩阵（S2、S4、S7）；C:12、C:26 | 已合并 | 矩阵里没逐条核对的几项见 M-12 | 否 |
| D-15 | 登录与设备管理加固（一个 Familiar 一个主人、加入链接一次性等） | D:user-device-management.md；D:auth-assessment.md | 已合并 | 剩余取舍见 U-07、U-10 | 否 |
| D-16 | `npx @yoliyoli/familiar install` / `uninstall` 对称，卸载会向中继解除认领 | `cli/lib/uninstall.mjs:360`、`core/src/pam/datalife/uninstall.py:144` | 已合并 | 无 | 否 |
| D-17 | familiar-relay 新版已部署（含 `/unclaim`、`prev_token`、`/report-error`） | R:部署familiar-relay | 已上线 | 无 | 否 |
| D-18 | 阿里云隧道密钥被覆盖、国内入口 11-14 23:00 至 11-15 19:47 起不来 | R:修阿里云隧道密钥；R:仓库外运维同步（行 15） | 已恢复；复发防护另列 M-07 | — | 否 |
| D-19 | daheng 根盘 92% → 79.68% | R:daheng磁盘与远程测试洁净（行 12） | 已清；防反弹的第一步（pytest 临时目录）见 M-03（本分支已修） | — | 否 |
| D-20 | 发版 0.3.9.73 / 0.3.9.74 / 0.3.9.75 上线，bash 3.2 预检、`screen` 启动、锁目录说明已写进报告 | R:发版0.3.9.73（行 180-260） | 已上线 | 发版脚本的小改进见 M-09 | 否 |
| D-21 | 老分支 `claude/voice-gate`、`claude/ui-details` 的内容已在发布线 | R:老分支评估（行 19、85、97） | 已核对：不需要 cherry-pick | 是否删分支见 U-14 | 否 |
| D-22 | 用量按实际花掉的记：流中断、续写、被抢走重做、用户停止的那一段也入账；按来源（自己 / 付费 / 朋友）和用处（对话 / 后台 / 手机 / 流程）分开记；`/usage` 注明其中已中断的次数（R-01、R-02） | D:request-lifecycle.md:323、329；C:34-35 | 已合并 | 挂 run_id（F-8）是否做了没核对，见 P-08 | 否 |
| D-23 | 定时任务没人批准的那一步留成「待你批准」卡，不再过期，晚点批准从停下处接着做（R-03）；批准卡不再有 7 天 / 10 张的年龄上限 | D:request-lifecycle.md:335；R:需求对账（P2-1）；C:48 | 已合并 | 无 | 否 |
| D-24 | 读图不再要先点「允许」：用自己配置的云端模型且模型能看图时直接读；想关在数据源里关读图开关 | R:需求对账（§四 2）；C:50 | 已合并 | 无 | 否 |
| D-25 | 来源顺序（决定 17）：新加的模型来源按「本机引擎、朋友分享、自己付费 key」排默认位置，拖过的顺序不动 | R:需求对账（P2-2、§四 4）；C:20 | 已合并 | 无 | 否 |
| D-26 | 通知里直接回复、手机快捷对话、iPhone「问 Familiar」「记一下」每句话带自己的编号，重发不变两条（R-06） | D:request-lifecycle.md:352；C:51 | 已合并 | 无 | 否 |

---

## 二、进行中

不重复做。每条标明归哪条分支；这些分支改到的文件，本分支一律不碰。

| ID | 事项 | 来源 | 状态 | 建议处理 | 阻塞发版 |
|---|---|---|---|---|---|
| P-01 | LLM 任务管理器：统一登记、占用矩阵、租约与心跳、交办与定时的区分 | D:task-system.md；决定 22、35 | 进行中（`claude/llm-task-manager-p1`，默认关） | 设计文档 §15 的拍板问题已按推荐项执行（决定 35）；合并时对照 D:task-system.md:935 的 X5（kv、不升库版本） | 否 |
| P-02 | 运行环境管理：浏览器、云电脑、沙箱、外部引擎统一管理；「只用公网」第 9 步、删旧私网名单暂不做 | D:runtime-environment.md；决定 25、33、35 | 进行中（`claude/runtime-env-p1`，默认关） | 沙箱路线等它的设计，见 P-05 | 否 |
| P-03 | 选项卡统一（含「只有否定项」的选项卡） | 分支 `claude/option-cards-unify`、`claude/fix-negative-only-options` | 进行中（`claude/option-cards-unify`；`claude/fix-negative-only-options` 还没有提交，同一基线） | 两条分支改同一批文件，建议并成一个 PR | 否 |
| P-04 | 配置总表（决定 31、32）：`/join` 令牌当配置变量、把散在各处的默认值收进一张表 | `docs/config-table.md`（只在 `claude/config-registry` 分支上） | 进行中（`claude/config-registry`） | 合并后再做 P-10（安装脚本输出用词清理），否则两边抢同一个文件 | 否 |
| P-05 | 云电脑隔离路线（路线 A 无 root vs 路线 B 容器）在「朋友可 apt」下要重选 | D:cloud-pc-sandbox.md（路线对比、第 12 节）；决定 25、26 | 等运行环境设计 | 路线定稿前不开工；落地时按 `leases.yaml` 先申请 | 否 |
| P-06 | 任务体系后续项 F-1、F-2、F-4、F-5、F-6、F-7、F-8 | D:task-system.md:174-182 | 后续项（F-5 会碰手机让路，F-6 要升 schema） | F-1、F-4 并进 P-01；F-6 按 X5 存 job 上，不升库版本 | 否 |
| P-07 | 重试遇到「不确定是否已发出」的对外动作（工具超时 180 秒后效果不确定）要交回用户确认，不自动再发（F-2） | D:task-system.md:175 | 后续项 | 一半在 P-01 里；其余按 F-2 做 | 否 |
| P-08 | 用量账本每次调用挂 run_id、重试多烧的算力看得出来（F-8） | D:task-system.md:181 | 没核对是否已做（D-22 只确认了「按实际记」和「按来源分开」）；改 `llm.py` / `agent.py` / `db.py` 会和 P-01 冲突 | 等 P-01 合并后核对再做 | 否 |
| P-09 | Windows 安装包：NSIS 阶段 `System.dll` 0x1581 在部分电脑上崩（未解） | 用户已知；`windows/build/installer.nsh:82-88`；`windows/src/local-core.ts:262-301` | 未解 | 失败详情已带 stderr 末尾和退出码含义；需要一台复现的机器 | 否 |
| P-10 | 删「解释性一句话」；`install_core.sh` 输出用词清理 | 用户已知（另一位修复员在配置表合并后做） | 等 P-04 | 只登记 | 否 |
| P-11 | iPhone 打包失败：苹果后台没开 App Groups / HealthKit | R:iOS打包失败；用户已知 | 用户说现在不弄；`rel-one.sh` 每次仍会推 `ios-*` tag，预期失败 | 见 M-09 | 否 |
| P-12 | npm 包名 `familiar` | 用户已知 | 等用户登录 npm | — | 否 |
| P-13 | `tool_aliases.LEGACY` 下个版本退役 | 用户已知 | 部分（claude/backlog-P-13-14）：线上核对做了、表没删 | 线上近 6 天 0 次旧名调用（查 `pam.db` 的 `messages`，`core.log` 不记工具名）；表没删，因为 `skill_audit.stale_refs`、随包 skill 的 `pam.connector_search` 写法、`core/tests` 52 个文件约 290 处旧名要先清（清单见 `tools.md`）。这版加了「旧工具名被调用」日志、`quiet_moment` 改新名，退役前 `grep 旧工具名 core.log` 就能核对 | 否 |
| P-14 | duckduckgo 代码（`config.py:157-169`、`search_duckduckgo_timeout_s`）下个版本删 | 用户已知；D-05 | 已做（claude/backlog-P-13-14） | 删了 `search_providers/duckduckgo.py` 和 `search_duckduckgo_timeout_s`；`config.toml [search] backends` 里还写着 duckduckgo 的旧配置不报错，启动时去掉并记一行日志（和 tavily 同样处理）。线上 daheng 的 `backends` 是显式配的、不含 duckduckgo | 否 |
| P-15 | 技能检索无相关度下限、答复带来源 | 用户已知；R:基础搜索能力核查（P2-3、P3） | 等用户定 | 见 U-02 | 否 |

---

## 三、漏掉的

「处理」栏写「本分支已修」的都带测试；其余只登记，原因写在建议里。

| ID | 事项 | 来源 | 状态 | 建议处理 | 阻塞发版 |
|---|---|---|---|---|---|
| M-01 | 读旧版 Office 被取消时转换程序不清（R-11） | D:request-lifecycle.md:379 | **本分支已修**（`1ab97de1c`，`test_file_read_text.py` 新增用例） | 其余 `create_subprocess_*` 见 M-06 | 否 |
| M-02 | iOS 界面里还有「中继」「Core」，术语守卫不扫 iOS | R:需求对账（P2-3） | **本分支已修**（`fdaed86de`；`test_user_visible_glossary.py` 的覆盖用例加了 iOS 路径，白名单三条各写了原因） | 无 | 否 |
| M-03 | 远程测试的 pytest 临时目录每次留约 10 GB，并发时「只留 3 份」失效，daheng 根盘一度 92% | R:daheng磁盘与远程测试洁净（行 92、95） | **本分支已修**（`ccdd6f593`：`--basetemp` 按分支固定，全过后删；`test_release_config.py` 新增 2 条） | 每日清理 timer（保留 24 小时）要新增 systemd 单元，运维授权外，见 U-16 | 否 |
| M-04 | `model_gate.py` 头部注释还写「和分享方自己的同档平等」，实际朋友最高第 3 档 | R:需求对账（P3） | **本分支已修**（`3e3af13bc`，只改注释） | 无 | 否 |
| M-05 | 云电脑文档没有决定 26（朋友可 apt）；任务闸门文档状态过期 | R:需求对账（P3） | **本分支已修**（`3e3af13bc`、`ce3f320e5`） | 路线重选见 P-05 | 否 |
| M-06 | 全仓 `create_subprocess_*` 共 17 处、13 个文件，只有 `procs.py` 有进程树清理与孤儿回收，其余没逐个审 | D:request-lifecycle.md:379-381 | 已做（claude/backlog-M-06，审计 + 修 7 处） | 没等 `runtime-env-p1`：审计清单见 `request-lifecycle.md` R-11；6 处缺口收进新模块 `subproc.py`、`Display.start` 失败不清另修，不碰 `procs.py` / `bg_guard.py`，所以不会和那条分支改同一批文件。`procs.py` 自己的清理已齐，不动 | 否 |
| M-07 | 隧道入口 unit 重启计数飙升（11-14 起 4.6 万次）没人知道；`familiar-health-check.service` 当时是 failed | R:升级后加载超时排查（行 86）；R:修阿里云隧道密钥（行 63） | 未做（运维侧） | 健康检查对「入口 unit 重启计数飙升 / 起不来」报警；`authorized_keys` 改成合并写法（R:仓库外运维同步 行 55 有现成片段） | 否 |
| M-08 | `phone_runs.token` 中断的那条不清（R-09 剩余）；导出时已清（`data_controls.py:258`） | D:request-lifecycle.md:369 | 已做（claude/backlog-M-08） | 没按建议的 35 分钟、也没等 P-01：晚接回（`_reclaim_late`）认的是 3 小时（`MAX_RUN_S`）内发起的中断任务、接回时会重新登记凭证，35 分钟置空会让 35 分钟到 3 小时之间晚连回来的手机接不回。改成 `phone_tasks.prune`（Core 启动和派新任务时顺手做）把发起超过 3 小时的中断任务的 token 置空，和接回窗口同一口径；中断路径本身不变 | 否 |
| M-09 | `rel-one.sh` 对 iOS tag 无条件打并推，打包预期失败；发版时本机到 daheng 丢包让 stage 慢到 26 分钟；mirror-check 冷缓存 503 要人工预热 | R:发版0.3.9.73（行 209-236、237-260） | 未做（`ops/release/*` 在 `claude/config-registry` 的改动范围里） | 等 P-04 合并后：iOS 加跳过开关；mirror-check 先预热或对 503 重试 | 否 |
| M-10 | 手机冷启动后「加载超时」的根因没分开：路径问题还是手机端冻结 | R:升级后加载超时排查（行 78、89、104） | 未验证（需要手机端 logcat 或用 0.3.9.73 冷启动一次；规则不许碰那台小米） | 用 Redmi K20 USB 复现一次并看 Core 是否出现对应 node 的请求；Core 对写类 RPC 不记到达与耗时，可加一行日志（`rpc.py` 在 P-02 范围，等合并） | 否 |
| M-11 | 加入链接有效期说法不一：设置里生成的 5 分钟（`auth.py:69` `PAIRING_TTL_S=300`）；终端 / 手机生成的 30 分钟；网页首次打开页和 AI 提示词的报错写「30 分钟内有效」 | `web/src/components/FirstOpen.tsx:39`；`web/src/i18n/en.ts:3863`；`site/public/download/ai-join.md:33,115` | 已做（claude/backlog-M-11） | 没等 U-10：AI 提示词（join 两种语言）、`ai-join.md` / `ai-join.en.md`、mac 的一条孤立字符串里「30 分钟内有效」改成「有效期最长 30 分钟」，按 `auth.py` 的最大值 `PAIRING_TTL_MAX_S=1800` 写，U-10 选①还是②都成立。`FirstOpen.tsx` / `en.ts` 在 B-F4 已改过；终端生成的链接和中继加入码本来就是 30 分钟，那几处没动。有测试 `web/test/joinLinkTtl.test.ts` 防回退 | 否 |
| M-12 | 引擎矩阵里没核对的项：S1（装了没开的引擎）、S3（Apple / AMD 显卡文案）、S5（装引擎入口）、S6（引擎只听 127.0.0.1 时局域网扫不到且无提示）、S8（Windows 没有远端引擎隧道脚本）、S9（`ai-server.md` 只教装 Ollama，`site/public/download/ai-server.md:166`） | R:引擎与Core两体系情况矩阵（行 42-50） | S9 确认未做，S6 未做（`install_engine.sh:522` 仍写死 `--host 127.0.0.1`）；S1、S3、S5、S8 未逐条核对 | 先逐条对照 C:26 的实现核对，再决定哪些要做；S9 要和「无显卡 → 云 API / 口令、有 NVIDIA → Strata」对齐，涉及 AI 安装提示词，等 P-04 | 否 |
| M-13 | 卸载路径：Mac 没有「移除本机服务」入口；Windows 卸载向导没有「同时删除我的数据」；Android 卸载后 `adb wifi` 授权没有撤销；Android 签名密钥备份没有文档以外的落点 | R:安装与删除路径；`docs/design/install-uninstall.md`；`rg` 在 `macos/Sources`、`windows/build`、`windows/src`、Android values 里这几项无命中 | 部分（claude/uninstall-entries，未合并）：Mac 入口已做、Windows 勾选核对已在集成分支、签名密钥文档已写、Android 退出登录时关开关已做；剩 Mac / Windows / Android 的真机验证、签名密钥首次备份、Android 直接卸载的遗留 | 按 U-11 ①、U-12 ①、U-13 ① 的推荐做完，细节和限制见 `install-uninstall.md` §3.4。Mac：菜单里「移除这台 Mac 上的 Familiar…」调 `machine.uninstall`（与 `npx @yoliyoli/familiar uninstall` 同一份清单），只对连着的本机服务发；Windows：`dd6ba4581` 已有，这次只核对；Android：卸载不执行代码，只能在「退出登录」时把 Familiar 自己打开的无线调试关回去，系统里的配对记录删不了；签名密钥：`ops/android-signing-key.md`，备份要账号持有人亲手做 | 否 |
| M-14 | `auth_tokens` 1,330 行从不清理，`has_any_token`（`auth.py:477`）把过期行也算进去 | D:request-lifecycle.md:387-389（R-13） | 已做（claude/backlog-M-14） | 过期 7 天后删（`retention.toml [auth_tokens]`，每天一次）；`has_tokens` 不再数过期行；已吊销但没过期的行保留。登录加固的测试都过 | 否 |
| M-15 | 上下文超限没有压缩重试（R-10）；去重只靠端上编号 + `messages` 表（R-12，R-06 已让三个入口都带编号）；长期授权 + 外部内容的提示注入放大（R-14） | D:request-lifecycle.md:374、383、390 | 部分（R-10 集成线上早已有，核对见 claude/backlog-M-15）；R-12、R-14 未做 | R-10：`2f4f6f944`（T-250）已加 `context` 分类和「裁到这个来源读得下的长度再试一次」，有用例，不用再做。R-12：要先定「已收编号」存在哪、留多久（`messages` 删了行后编号就没了），涉及改 `agent.py` 入口去重，收益小、没人报过，没动。R-14：产品要定 | 否 |
| M-16 | Windows 包内版本串：发版员记「仍显示 0.3.0（run_win.sh 既有行为）」；而 `release_ota.win-remote.sh:21` 会传 `PAM_DISPLAY_VERSION` | R:发版0.3.9.73（行 236） | 未核实（本次没有 Windows 机器；`windows/package.json` 的 `version` 是 1.0.0） | 下次发版后在 Windows 装包看「关于」页 | 否 |
| M-17 | `auth.py:152` 用户可见提示仍写「运行 pam owner set-passphrase」，Windows 没有 `pam`；要改需先给 `npx @yoliyoli/familiar owner` 加 `set-passphrase` | Windows 包修复报告 拍板项 4 | 已做（`claude/flaky-and-owner`，待合并）：`cli/lib/owner.mjs` 加 `set-passphrase`；`auth.py` 提示改成「在运行 Familiar 的这台电脑的终端里运行 npx @yoliyoli/familiar owner set-passphrase」（没有装进 PATH 的 `familiar`，只能写 `npx @yoliyoli/familiar`）；Core 的 `pam owner` 不变 | 无 | 否 |

---

## 四、需要用户定

每条第一个选项是推荐。没有一条被我自己拍板。

| ID | 问题 | 来源 | 选项（推荐在前） | 阻塞发版 |
|---|---|---|---|---|
| U-01 | iOS 的两张告知页（连服务器前、读健康数据前）留不留 | R:需求对账（§四 1）；`ios/FamiliarKit/Sources/FamiliarKit/Node/Consent.swift:68` | ① 只在 iOS 保留（App Store 审核大概率要求）；② 全删 | 否（iPhone 暂不发） |
| U-02 | 答复里用到搜索结果要不要带来源；技能检索加不加相关度下限 | R:基础搜索能力核查（P2-3、P3） | ① 先观察一阵再定（中文短词评估前不加下限）；② 现在加「带来源」一句 | 否 |
| U-03 | 分享成员 c3gf 的一次性查看（方案 A，保留 72 小时）与大用量分享成员的额度调低 | R:分享成员c3gf请求抓取；R:大用量分享成员 | ① 方案 A，不进产品代码（决定 28）；② 不看 | 否 |
| U-04 | Windows 新装时是否默认自动发现其他 AI 工具的会话 | 用户已知的待定项 | **已定 ①，已改**（`claude/defaults-batch`，待合并）：Windows 第一次写 `config.toml` 时写入 `[modules] agent_ingest = false`（`deploy_config.py`，`config.toml` 已存在的老安装、Mac、服务器都不动）；设置里打开「读取其他 AI 助手的会话」后生效（运行时值盖过配置）；`test_deploy_config.py` 新增用例 | 否 |
| U-05 | Mac 公证与 Windows 签名 | R:安装与删除路径 | ① 先 Mac 公证，Windows 之后；② 都先不做 | 否 |
| U-06 | 内置默认通道的显示名叫「官方通道」（`share_relay.py:20`），决定 1 说不做官方云；通道地址任何人都能换 | `core/src/pam/model/share_relay.py:20`；`web/src/components/ShareRelay.tsx` | **已定 ①，已改**（`claude/fix-phone-r2b`）：显示名「默认通道」/ "Default channel"，术语表与禁用词守卫同步 | 否 |
| U-07 | 单机 Familiar 默认向中继自动登记（让手机出门也能连） | R:用户与设备管理体系；R:登录注册体系评估 | ① 默认开、设置里能关；② 默认关 | 否 |
| U-08 | 公开 `/health` 要不要隐藏 roster 和 `config_warnings` | R:线上配置与偶发名单；R:下载502与线上配置警告 | **已定 ①，已改**（`claude/defaults-batch`，待合并）：`/v1/health` 没带有效登录令牌时不再给 `roster`、`config_warnings`、`disk`、`deps`（`gateway.py` `h_health`）；选路和首次打开要用的 `ok / role / draining / host_id / owner_configured / auto_login / claim_pending / new_device / proto / 版本` 照旧。已改成带令牌读名册的使用者：`ops/entry_probe.py`（先刷令牌再读局域网名册）、`ops/smoke_entries.py`、`e2e/public_entry/viewer_probe.py`；`proto/CONTRACT.md` 和 `config-check.md` 已同步；只看状态码 / `ok` / `core_id` / `role` 的监控和探测脚本（`ops/monitor`、`probe_roster.py`、`check_public_entry.py`、各端选路）不受影响；`pam doctor` 走本机进程直读 `config_check`，不经 `/v1/health` | 否 |
| U-09 | 任务体系 F-3（同一次运行内模型重复发同一封）和 F-9（闸门里排队的触发要不要有很长的兜底，如 7 天） | D:task-system.md:176、182 | F-3 ① 在对外动作上加同次运行幂等；F-9 ① 加兜底（7 天，到点写原因作废） | 否 |
| U-10 | 加入链接有效期是否统一 | M-11 | **已定 ①，已改**（`claude/defaults-batch`，待合并）：`PAIRING_TTL_S` 300 → 1800，设置里现生成的与终端 `pam pair`、手机「发到电脑」同为 30 分钟；`too_many` 的 `retry_after_s` 改按最早过期的那条算；文案（M-11 已写「最长 30 分钟」，对三种来源都成立）不动，注释 / `CONTRACT.md` / `onboarding.md` / `request-lifecycle.md` / `joinLinkTtl.test.ts` 同步 | 否 |
| U-11 | Mac 加「移除本机服务」入口 | M-13 | ① 加；② 只靠 `npx @yoliyoli/familiar uninstall`。**已定 ①（用户默认采纳推荐），已做**（`claude/uninstall-entries`）：菜单栏与应用菜单「移除这台 Mac 上的 Familiar…」 | 否 |
| U-12 | Windows 卸载向导的「同时删除我的数据」勾选 | M-13 | ① 加，默认不勾；② 不加。**已定 ①（默认不勾），已在集成分支上**（`dd6ba4581`），`claude/uninstall-entries` 核对了文本与测试，真机待验 | 否 |
| U-13 | Android 签名密钥备份 | M-13；`docs/design/install-uninstall.md` | ① 备份到另一处并写进运维手册；② 现状。**已定 ①，文档已写**（`ops/android-signing-key.md`，`claude/uninstall-entries`）；首次备份待账号持有人做 | 否 |
| U-14 | 删旧分支 `claude/voice-gate`、`claude/ui-details` | D-21 | **已定 ①，未能删**（`claude/defaults-batch`）：gitee 上没有这两个分支（`git ls-remote --heads gitee` 只有 `claude/next-merge-1113` 等），没有可删的；它们在别处：`claude/voice-gate` 在 GitHub `origin`（`092e22ad9`，比集成线多 2 个提交：「语音输入不可用时三端不显示麦克风」和 QA 截图，`git cherry` 判为未入线，但功能已由集成线的 `web/src/lib/voice.ts` 另行实现）；`claude/ui-details` 只在本机（`f6fea58d0`，1 个提交，`git cherry` 判为已入线）。用户只让删 gitee 上的，这两处没动；要删 GitHub / 本机那份请另说 | 否 |
| U-15 | `known_flaky.txt` 里 2026-11-15 加的三条（根因没查清）留在名单还是查根因：`test_config_check::test_live_section_keeps_last_good_when_file_breaks`、`test_gateway::test_ws_over_noise_tunnel`、`test_phone_p2::test_chat_stop_cancels_this_sessions_photo_upload` | `ops/release/tools/known_flaky.txt`；R:发版0.3.9.73（行 209） | **已定 ①，修了 1 条 / 2 条没查到**（`claude/defaults-batch`，待合并）：第一条根因查实——警告收集用的全局 `_sink`，另一线程的 `validate` 进行时把现读段的警告收走了；改成 `contextvars`，新增复现用例，daheng 通过，已从名单去掉。`test_ws_over_noise_tunnel`、`test_chat_stop_cancels_this_sessions_photo_upload` 读过 `tunnel.py` / `tools/phone/__init__.py` / `nodes.py` 没找到确定性竞态，daheng 上也没复现（该次均通过），留在名单，现象和排除项写在 `known_flaky.txt` | 否 |
| U-16 | daheng 每日清理 timer（保留 24 小时）和 `~/.pam/backups` 冷备滚动策略 | R:daheng磁盘与远程测试洁净（行 14、89、95） | ① 装 timer，脚本现成在 `daheng:/tmp/do_del.sh`；② 只靠 M-03 的临时目录修复 | 否 |
| U-17 | Android 12+ 新用户首次必须先过「开启无线调试并配对」页（`PermGuideHost.kt` 的 `OneStepDialog`；触发条件 `PermGuide.oneStep`） | R:手机冒烟第2轮；`docs/design/phone-on-its-own.md` | 用户已按推荐收下方向、**这一项暂不做**，等真机确认前提再动：先在 K20 上确认「没配对时手机任务退回前台执行」。确认后的推荐：① 首次先走逐项系统弹框，配对放到第一次真需要后台手机任务（或要靠 shell 才能开的权限）时再请求，权限页保留常驻入口，「不配对，逐项手动开」改成与主按钮同级；② 只把「不配对」提到同级；③ 只在权限页放入口 | 否 |

---

## 五、明确不做

依据是用户的话或决定编号；不要在没有新指示时重开。

| ID | 事项 | 依据 | 备注 |
|---|---|---|---|
| N-01 | 官方云（账号体系、云端托管） | 决定 1 | 默认通道的名字见 U-06 |
| N-02 | 工期 / 人日估算 | 决定 2 | `docs/design/auth-assessment.md` 里残留的人日估算在 `claude/config-registry` 范围，合并时删（R:需求对账 P2-4） |
| N-03 | 任何数据去向 / 同意 / 说明类文案 | 决定 3 | iOS 例外等 U-01 |
| N-04 | 默认小模型（语音识别、朗读除外） | 决定 6 | — |
| N-05 | 朗读（TTS） | 决定 18 | — |
| N-06 | Strata 镜像（只从 GitHub 取） | 决定 15 | — |
| N-07 | 记录朋友的请求内容进产品代码 | 决定 28 | c3gf 的一次性查看只在运维侧，见 U-03 |
| N-08 | daheng 上 gpustack 的 token | 决定 29 | 忽略 |
| N-09 | 重复测试 | 决定 30 | 每个改动在 daheng 上跑一次 |
| N-10 | 注册 / 账号 / passkey | D:user-device-management.md（§5.3） | 一个 Familiar 一个主人 |
| N-11 | 「只用公网」第 9 步、删旧私网名单 | 决定 35 | 等运行环境管理合并后再看 |
