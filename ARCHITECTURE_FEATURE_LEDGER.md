# Familiar 项目现状

> 唯一现行架构台账（AGENTS.md 指定）；只写当前事实，不追加历史流水。完整决策、模块边界、跨 track 契约与 `PENDING SIGN-OFF` 细项见 [docs/design/DECISIONS_AND_BOUNDARIES.md](docs/design/DECISIONS_AND_BOUNDARIES.md)。

## 目标与现状

- **主轴**：个人助理（对话、记忆、目标/自动化、主动交付、年报）；Team/Enterprise 后置，`diaries` 保持关（不删代码/数据）。
- **Wave 1–5 架构升级已落地**：Wave 1 `30e9a7d8e`（数据防损/本地模型 `reply`→`tools` 秒级失败/安全红线）、Wave 2 `85f621e34`（Plan 1B 主管+后台并行、`task_steer`、动态并发、付费防火墙、DSH Worker）、Wave 3 `2a956601b`（`pam.db` v3 + `agent_sessions.db` 拆库、成对备份/回滚、bigram `memory_fts`、唯一 `PrivacyScope`+`Forget`）、Wave 4 `a5b94563e`（年报插件边界、`CENSUS_VERSION=20`、45 枚品牌标、精简双文档）、Wave 5 `53bcde9c4`（Contract v1 四端传输桥接、Android 方案 A、Mac React UI+SSH 桥、Win/Linux 一等节点）。
- **已拍板决策与全维实机/压测验收（2026-12-27，分支 `feat/next-arch-v1`）**：
  - **5 项用户决策落地**：统一唯一「无限模式」开关（`edition.unrestricted` 与 `orchestration.unlimited` 双向联动，保留 `paid_fallback`/`bg_paid` 防火墙）、迁移备份 7 天自动清理（`Forget` 立即删）、`MEMORY.md`/`USER.md` 保持可编辑、锁定 Plan 1B、未升级 `v0.6.3` Core 隐藏 `QuotaPanel`。
  - **五机物理网 + Redmi K20 Pro Android 11 实机（22/22 PASS）**：`daheng-cf`（Strata `:18099`）+ Mac arm64（12/12 Swift / 13/13 `WKWebView`）+ `heyi-141`（vLLM `:8000`，只读零扰动）+ `ll` Win11（实连 Ollama `:11434` + `dsh`）+ `sunny` Win11（`Noise_XX` 无码重连）+ 物理 K20 Pro（2,615 Android 单测通过、根修输入框卡执行态与横屏系统栏遮挡、4 张真机截图肉眼通过）。
  - **引擎矩阵 / 大规模 / 兼容 / 多画像年报**：12 场景本地引擎与故障矩阵 12/12 PASS（根修 `runtime_health` 独苗 30s 误锁死）；12k 主聊 + 25 旁聊 + 100k Agent 观察 + 10k 记忆压测 9/9 PASS（`history p95=78ms`、`search p95=26ms`、`Forget` 双库磁盘零字节）；`v0.6.3` + pre-rename 升级兼容 72/72 与 94/94 PASS；6 类用户画像（`U1–U6`）实连 Strata 年报 6/6 PASS 且 31 张截图视觉复核通过（根修 Qwen3.8 `nothink` 首字 `{` 截断、收据条码重叠、英文屏混中文）。
  - **多环境 600s 修复后长稳 Soak + Codex 终审（`APPROVE: ZERO P0/P1 FINDINGS`）**：Soak 首跑即抓出并根治 `kind_call.py` 付费备用越界（含 `AUTO_EXPANDED` `ContextVar` 贯通）与 `tokens.py`/`context_assembler.py`/`segments.py` 事件循环卡顿；最终 614s 长稳跑（5,017 调用 `paid_calls=0`、三环境 `tb/locked/500/stalls=0`、RSS≤1.38×、FDΔ≤1）+ 90s 四类故障注入全绿（20/20 门禁、6/6 UI 截图通过）。
  - **Iteration 3 & 3b 零 Mock 全产品真引擎/五机+物理红米 K20 Pro 无线 ADB E2E + 修复后终态 300s 真引擎多库 Soak（2026-12-28，`feat/next-arch-v1`）**：
    - 11 套零 Mock 真引擎/真多机全功能 E2E 全绿（`S1–S4, S6–S12` 共 `114/114`，含新增物理红米 K20 Pro Android 11 无线 ADB `S12` `6/6`：实机 `Noise_XX` 配对、真 DeepSeek 对话与 `2340×1080` 横竖屏渲染、真实 `PamAccessibilityService` + `phone.use` 前台占屏问询、强杀 `device_secret` 单行自动重连、`crashes=0`/`wv_errs=0`/`tb=0` 且生产包 `dev.yoli.pam 0.6.3+514361` 零扰动，`dsh` 视觉终审 5/5 PASS）。
    - 累计根治 18 项生产缺陷（Iter 3 11 项含 `data_controls._JSON_SECRET` ReDoS、`gateway`/`feed_stream`/`tasks` 关停竞态、`phone_use._recover_bg`、`wrapped.html` `<synthetic>` 进榜等；Iter 3b 补修 7 项：`sidechat._MD` 保留标识符下划线、`styles.css` `BackgroundPanel` 弹性换行与底部留白、`turn_recovery.handoff_ready/run_handoff` 关停/忙态守卫消除过期「要你批」抢跑与关库后写库、`jobs/bg.stop_all` 多轮排空关停新起任务、`phone_use` 四处原生任务改 `bg.spawn` + 关停重抛 `CancelledError` 不误停手机、`sentinel` 关停不误标 `via=stopped`、`llm_json` 严格 `json.loads` 恢复 Qwen3.8 吞左花括号 + `tasks` 将预期 `StepError` 降级 WARNING 保留 `failed` 状态）；全部受影响套件（`S6` 16/16、`S7` 8/8、`S11` 6/6、`S12` 6/6）均在修复后实跑补测全绿。
    - Codex `gpt-6.3-astra` 多轮对抗终审 `0 P0/P1`、34/34 CI 棘轮与回归单测全绿（`93 + 52 + 9 + 1` passed）；**全部修复落地后终态 300s 三真库多引擎 Soak (`S5`) 全绿**（`chats 45/45`、`searches 45/45`、`vllm 7/7`、`ui 98` 零报错、`restarts 1/1`、`paid=0`、`tb=0`、`locked=0`、RSS `1.01×–1.30×`、FDΔ `+2..+8`）。

## 能力与结构

| 能力 | 当前状态与主要缺口 | 详情 |
|---|---|---|
| 首次使用导览 | Web 与 Android 三步各保留一个标题和一句说明。聊天高亮整轮问答，三张只读进展卡沿用目标页顺序，退出后不留下消息或文件。Web 已做无头浏览器实测，Android 已核对双语资源，原生界面待真机复验。 | [三步导览与验收标准](docs/design/first-run-guide.md) |
| 对话与并行执行 | Plan 1B 主管和多后台并行、`task_steer`、异步 `/compact` 已通过全端实测。Web 消息菜单可换行显示完整型号，已在无头 Chromium 验证，待新包在 K20 复验。 | `core/src/pam/turn/session_loop.py`、`core/src/pam/jobs/task_steer.py`、`core/src/pam/turn/turn_queue.py`、`web/src/components/MessageActions.tsx` |
| 模型接入与额度 | 五大引擎与通用 OAI 统一走 recovery、`reply`→`tools` 快失败；唯一「无限模式」开关与付费防火墙（含 `kind_call`/`AUTO_EXPANDED`）全绿 | `core/src/pam/model/recovery.py`、`core/src/pam/model/kind_call.py`、`core/src/pam/model/llm.py`、`core/src/pam/conf/edition.py` |
| 单核与多端执行 | 单权威 Core，五机物理网与 Redmi K20 Pro 的 `Noise_XX` 已联调。已修复断线后工作线程无法复用、会话删除后上下文滞留。Linux 网关限制 glibc 分配区。daheng-cf 隔离核 25 轮重连通过，第 10–25 轮 RSS 增速降至 0.34 MiB/轮，长时真库复验未完成。 | `core/src/pam/jobs/bg.py`、`core/src/pam/turn/turn_compaction.py`、`core/tests/test_session_memory_lifetime.py` |
| 上下文与记忆 | DSH 式 `ContextAssembler` 行级 O(1) 裁剪、`segments` O(N) 分段，统一使用 bigram `memory_fts`。`MEMORY.md` 和 `USER.md` 可编辑，`PrivacyScope` 与 `Forget` 双库磁盘零残留。Web 首次同时显示画像和「关于你」，无头 Chromium 模拟画像晚到时「编辑」位置稳定，待新包在 K20 复验。 | `core/src/pam/turn/context_assembler.py`、`core/src/pam/model/segments.py`、`core/src/pam/mem/memory.py`、`core/src/pam/mem/forget_run.py`、`web/src/pages/Memory.tsx` |
| 数据与存储 | `SCHEMA_VERSION=3` + `AGENT_SCHEMA_VERSION=1`。保留成对备份、原子回滚、7 天快照清理与 pre-rename 双库保护。v2 升级按会话回填消息序号，避免更新触发器导致反复扫描。达恒 9.66 GB 内存副本中仅回填耗时 0.57 秒。 | `core/src/pam/store/db.py`、`core/src/pam/store/agent_sessions.py`、`core/src/pam/conf/pre_rename_migration.py` |
| 年报与交付 | 竖版六屏（横版已删）；默认自包含，外置渲染仅可选加速；`no_options` 不给选项；45 枚图标=41 枚官方矢量+4 枚自绘（`source`/`license` 留库内）；fixture 注入 `12 + 3`；6 画像实连 Strata 全绿。Web 年报轮播热区至少 44×44px，动态详情头图完整显示，高度 175–280px。已在 Chromium 桌面和触屏视口验证，待统一打包。 | `core/src/pam/annual_report/render.py`、`core/src/pam/annual_report/billing.py`、`core/src/pam/annual_report/brand_marks.py`、`web/src/components/annual-reader.css`、`web/src/pages/feed.css` |
| 自动化与外壳 | Goals/Tasks/Loop 共享准入与迁移；四端 Contract v1（Web/Mac/Win11/Linux/Android K20）全绿 | `core/src/pam/tasking/goals.py`、`core/src/pam/tasking/tasks.py`、`docs/design/DECISIONS_AND_BOUNDARIES.md` |

## 当前阻塞与下一步

1. **发布前确认**：`git push`、正式部署、OTA 与中继变更均待用户显式确认；当前仅在 `feat/next-arch-v1` 本地提交。
2. **待产品决策的轻微体验项（不阻断发布）**：`rc6` 年报测试记录进原话池及硬件卡契约文案（`BackgroundPanel` 换行/底部留白与旁聊标题保留下划线已于 Iteration 3b 关闭）。
3. **公网入口**：第二条公网入口状态：旧 edge1 已下线，公网只留 CF Tunnel；TLS 由 Cloudflare 终端终止，owner 为部署负责人，当前无待处理状态。
4. **临时本地产物**：全量测试完成后清理 `/tmp/familiar_iter2*` 等临时本地产物并复核六端宿主机状态（保留本机对话交付截图/HTML）。

## 仍然有效的决定

- **主轴与裁剪**：个人助理为主轴；Team/Enterprise 后置；`diaries` 保持关，不删代码/数据；单核心 Core，`desk_hybrid` 默认关隐藏。
- **用户已拍板五项**：① 统一唯一「无限模式」开关（联动 `edition.unrestricted` 与 `orchestration.unlimited`，严守 `paid_fallback`/`bg_paid` 付费防火墙）；② 迁移备份保留 7 天自动清理（`Forget` 立即清）；③ `MEMORY.md`/`USER.md` 保持可编辑；④ 锁定 Plan 1B（单前台主管+多后台+`task_steer`）；⑤ 未升级 `v0.6.3` Core 隐藏 `QuotaPanel`。
- **本地模型与上下文**：复用异步 recovery，`reply`→`tools` 秒级失败；无原生 tools 不设主力；DSH 式模块化注入与以本地 DSH/pi-ai 实测常量为准（ZCode/Cockpit 无本地数值表不编造），并发上限按物理资源动态计算。
- **继承基线、精简 Spec 与红线**：单用户 owner、只维护本台账 + `DECISIONS_AND_BOUNDARIES.md` 双入口；不碰 `~/.pam`、daheng 生产 18810、GPU 1、宿主机网卡、`heyi-141` 在线 vLLM、正式站/OTA，未获确认不 `git push`/发版。
