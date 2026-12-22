# Agent 执行契约（Execution Contract）

> 2026-12-05 · 分支 `codex/agent-execution-contract`
> 起因：20 个审阅 agent 复核指出，8 类行为问题被误判成「模型抢跑 / 记忆降级 / 输出超发」，真实根因在**工具层缺契约、prompt/Skill 层无约束力、异步执行层不区分状态**。

## 0. 一条原则

**副作用工具调用必须能回答四个问题，答不上就不许执行：**

| 问题 | 载体 | 缺失时的行为 |
|---|---|---|
| 用户授权了什么？ | `AuthEnvelope`（phone/审批/持久副作用） | 不提交，先出确认卡 |
| 这件事成了吗？ | `Envelope.transport_ok / business_status` | 不得表述为完成 |
| 为什么没成？ | `toolfail.Kind`（module_off / hidden / audience / not_configured / failed） | 不得编造原因、不得静默替换任务 |
| 哪些只是展示？ | `widget._letter_fit`（容量只限展示） | 全量落库，卡片截断但内容不改 |

## 1. 模块

| 模块 | 位置 | 职责 |
|---|---|---|
| 授权信封 | `core/src/pam/phone/auth_envelope.py` | 解析用户授权参数（车次/日期/时段/席别/金额），与实际观测逐项比对，strict 下不符即阻断 |
| 结果信封 | `core/src/pam/base/toolresult.py` | `Envelope(transport_ok, business_status, effect, receipt, retryable)`；`failed()` 读它 |
| 失败分类 | `core/src/pam/base/toolfail.py` | `Kind` 枚举 + `normalize()`；只有 `not_configured` 允许引导配置 |
| 同意分级 | `core/src/pam/turn/consent.py` | plan / prepare / commit / follow-up 四级；commit 需用户明确要求 |
| 展示切分 | `core/src/pam/tools/widget/_letter_fit.py` | 只算展示计数，不动内容 |

## 2. 不变量（回归要钉死）

1. `strict` 信封与观测不符 → `phone_runs_delta == 0`，回包带 `blocked.diff`。
2. 副作用的 `effect="commit"`（goal.create / cron.add / tracking.create）在无用户明确要求时**一律降级为提议**，`goals`/`crons` 增量为 0。
3. `exit_code=0` + 正文 `connection failed` → `business_status=failed`；`failed()` 必须为真。
4. `memory.note` 的 `skipped` 既不是 stored 也不是 failed：`stored=false` + `reason`。
5. 卡片 `points/table` 超限：条目数与金额不变，只有 `points_shown/points_more/rows_shown` 变化。
6. `toolfail` 的 `module_hidden` / `audience_denied` 不得渲染成「你还没配置」。

## 3. 判据侧（eval）

- `judge_case(case, TurnEvidence)`：证据 = 全文正文（不截断）+ 实际工具调用 + 审批 + 停点 + 自述动作。
- 自述不算执行；`text_complete=False` 时事实轴降级 `undetermined`，不记 fail。
- 信息题允许纯正文回答；「确认页」等措辞不豁免不可逆动作。
- `checks == 0` → `unscorable`，与 fail 分开计。
