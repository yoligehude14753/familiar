# 统一记账（usage-accounting）

## 要解决什么

之前模型用量有三本账，互相对不上：

1. 分享通道的计数（`share_usage`，分享方按成员 × 天结算朋友额度）；
2. 本地 `usage` 表（只在调用成功、拿到上游 `usage` 时写，取消只记估算输入、输出记 0）；
3. kv `usage.sources:<日期>`（后台付费上限、朋友额度提示读它）。

实测（11-13）kv 18,124 对 `usage` 11,206，差的正好是朋友代跑的 6,383 次；`usage` 表约 77% 的行指向不存在的 `wf:` 会话；`usage` 没有来源、发起类型列，说不清一笔用在哪。

用户拍板的口径：**按实际已经消耗的记（包括中断、取消、重做那一段），统一一本账；用量表加来源列，并与分享通道对账。**

## 口径

- **`usage` 表是唯一权威**。所有写入只经 `ledger.insert`（`Ledger.record` 是它的包装）。
- **一行 = 一次上游尝试**，不是一次 `chat()`。一次 `chat()` 里的重试、续写、被撤下后重做各占一行。
- 数量取值：上游给了 `usage` 用上游的（`estimated=0`）；没给（流中断、被取消、上游省略）用已发出的消息 + 工具定义估算输入、已累计的输出文本估算输出（`estimated=1`）。
- 失败请求：流到一半出错（已经出了字）、非分享来源的超时 / 读错误，记估算输入（加已收到的输出），`status=failed`。**HTTP 4xx/5xx 拒绝、连不上、分享来源没出字就失败的不记**（上游没算过账、也没有消耗；见「需要拍板」）。
- 被前台撤下（`preempted`）和之后的重做各记一行，重做那行 `redo_of` 指向被撤下那行；汇总是两行相加，需要剔除重做的话按 `redo_of IS NULL` 过滤。用户自己点停止是 `cancelled`，不是 `preempted`——靠 `ModelGate.was_preempted(task)` 区分。

## 字段

在原 `usage(id, ts, session_id, role, model, prompt_tokens, completion_tokens)` 上加（全部可空）：

| 列 | 含义 |
|---|---|
| `source` | `platform` / `own` / `paid` / `share_in`（用朋友的算力）/ `share_out`（我替朋友跑，分享方侧） |
| `source_id` | 模型来源 id（用户来源 id、`platform`、分享 id） |
| `origin` | 请求发起类型：`chat` / `pipeline` / `phone` / `browser` / `knowledge` / `workflow` / `share_serve` … |
| `status` | `ok` / `cancelled` / `failed` / `preempted` |
| `estimated` | 1 = 数量是估算 |
| `redo_of` | 重做那一行指向被撤下那一行的 `id` |
| `tier` | 门禁优先级（`model_gate.PRIORITY`，用户 / 后台） |
| `bg` | 1 = 后台调用 |
| `run_ref` | 管线 / 工作流运行号（原来被塞进 `session_id` 的 `wf:<run>`） |
| `peer` | `share_out` 行的朋友成员 id |
| `run_id` | 这次调用属于哪一次运行（运行中心 / 任务运行记录里的运行号）；旧的管线行刚补上这列时由 `run_ref` 一次性回填，其余为 NULL |
| `kind` | 调用类别（`llm_kinds` 里的 kind）；由 `ledger.scope(kind=…)` 设进上下文，M37 设值 |
| `ttft_ms` | 首字用时（毫秒）；`llm._account` 填，M38 接 |
| `dur_ms` | 总用时（毫秒）；同上 |

`run_id` / `kind` / `ttft_ms` / `dur_ms` 一次迁移加齐，可空、不升库版本号；`kind` / `ttft_ms` / `dur_ms` 在 M38 合并前一直是空的。另有索引 `ix_usage_ts`、`ix_usage_run`（`run_id`）、`ix_usage_kind`（`kind, ts`）。

## 记账上下文

`ledger.CTX`（contextvar）带 `origin` / `run_ref` / `session_id` / `settled_elsewhere`。`agent._loop` 进入时设 `origin=ctx.origin`；管线、手机视觉 / 转向 / 支付 / 知识、浏览器 agent、工作流、`llm_proxy` 用 `ledger.scope(...)` 包住自己的 `chat()`。会话缺省取 `agent.CURRENT_SESSION`；`session_id=""` 表示明确没有会话。`wf:` 开头的会话号一律转成 `run_ref`，`origin=pipeline`，`session_id` 为 NULL。

## 入口清单（改之前 → 现在）

| 写入点 | 现在 |
|---|---|
| `llm.py` 成功 / 取消 / 失败 | `LLMClient._account` → `on_source_usage`（= `bg_paid.record`）→ `Ledger.record` |
| `bg_paid.record`（kv `usage.sources`） | 只写 `usage` 表，不再写 kv |
| 调用点补会话归属 | 不再记账：调用点用 `with ledger.scope(session_id=…, origin=…)` 把归属放进上下文，写入只有 `ledger.insert` 一处（`App.record_usage`、`Ledger.from_call_site`、`ledger.Booked` 已删）；不经 `llm.chat` 的路径（测试里的假模型）自己调 `ledger.record` |
| `compute_share/store.add_usage`（`share_usage`） | 同事务多写一行 `source=share_out`，数和 `share_usage` 同一份 |
| `compute_share/forward.py` 代跑 | 在 `ledger.scope(origin="share_serve", settled_elsewhere=True)` 里调 `chat()`，避免 `chat()` 再记一遍；结算只走 `add_usage` |
| `pipeline.py` | `run_ref=wf:<run>` + `origin=pipeline`，不再造假会话 |

读图 / 转写 / 摘要 / 提取、主动判断、投递回合、子 agent、定时任务、目标循环都走 `llm.chat`，所以天然在 `_account` 这一个入口里。

## 迁移与兼容

- `db.py` 的 `MIGRATIONS["usage"]` 加可空列，`_migrate()` 用 `ALTER TABLE ADD COLUMN`，**不升 `SCHEMA_VERSION`**（按 `chat-clear.md` 的同一约定：旧代码不读的可空列，旧 Core 打开新库不受影响）。旧行新列为 NULL，不回填。
- 读侧对 NULL 友好：`stats` 的 origin 分组对旧 `wf:` 行读时归 `pipeline`，其余归 `unknown:<role>`；`day_usage` 对旧行按 `own` 之外的字段缺省处理。
- kv `usage.sources:<日期>` 不再读写；库打开时一次性清掉（不兼容旧版本）。
- 混合会话同步（`hybrid/sessions.py COLUMNS["usage"]`）列表不变，新列不同步（见「需要拍板」）。
- 端侧：`models.bg_paid.get` / `models.list` / `background.budget` 的形状不变；新增 RPC `usage.reconcile`、`usage.stats` 只增不改。web / Android 没改，旧 Core 缺新 RPC 时它们本来就没调用。

## 对账（`usage.reconcile`，只读）

`{since?, until?}`（秒级时间戳；缺省近 7 天，`until` 缺省现在；非数字或 `since>=until` → `bad_request`）→
`{since, until, by_source:{<source>:{calls, prompt, completion, estimated_calls, by_status}}, total, no_source_rows, share_out, share_in, diffs, ok}`：

- **share_out**：按 Asia/Shanghai 自然日（窗口展开到整天），`usage` 里 `source=share_out` 的次数 / 输入 / 输出 对 `share_usage` 同一天的合计，逐天给 `{day, ledger, channel, diff}`。统一记账上线之前和上线当天（账本里还没有或只有后半天的 `share_out` 行）标 `legacy:true`，只列出、不算差异。
- **share_in**：我这边 `source=share_in` 的账本合计，和每个朋友来源由分享方回报的额度用量（`today` / `total`）并列，给出 `diff_today`；两边估算口径不同，只比较、不算差异。
- `diffs` = `share_out` 里非 legacy 的差异天；`ok = (diffs 为空)`。`no_source_rows` = 窗口内还没带来源列的老行数。

`usage.stats {since?, until?, by?: origin|source|role|session|status|day, limit?}`：按维度汇总（次数、输入、输出、估算次数），`by` 不认识 → `bad_request`。

## 与上限联动

`bg_paid.bg_tokens()`（`bg_paid_cap`）= 今天 `bg=1 AND source=paid` 的 `prompt+completion` 求和（含 cancelled / failed / preempted），所以中断和取消也占上限。朋友额度提示读 `share_usage`（权威仍在分享方），同事务写入保证两边一致。

## 边界情况

- **取消发生在首字之前**：只有估算输入，输出 0，`estimated=1`。
- **用户停止 vs 被撤下**：撤下是门禁 `_mark` 过的任务；其余 `CancelledError` 都记 `cancelled`。
- **连续被撤下多次**：每次 `redo_of` 指向上一次被撤下的那行（链）。
- **share_in 来源出字前失败**：不记（对方没算过）；出字后失败记 `failed`。
- **老 `wf:` 行**：不回填；统计时读时归 `pipeline`。
- **代跑的取消 / 失败**：`add_usage(status=cancelled|failed, estimated=…)`，和 `share_usage` 同口径。

## 给用户看的说法

- 用户可见处不出现 token 一词和 token 数，统一叫「额度」（英文 credits）；分享出去的整体叫「算力」。内部字段、日志、开发文档保留 token。术语以 `docs/design/glossary.md` 为准。
- **已中断** = `status` 为 `cancelled` / `preempted` / `failed` 的行（用户停止、被前台撤下、流到一半出错）。它们照实记账、**计入总量**，不另加也不剔除；给用户看时只在总量旁注明有几次已中断。
- `/usage` 斜杠命令：`Ledger.summary(session_id=None)` 给出 `calls / prompt / completion / total / interrupted_calls / interrupted_total`，文案「共 N 额度（输入 x、输出 y），其中 k 次已中断（实际用掉的已计入）」。
- `usage.stats` 每行带 `interrupted_calls` / `interrupted_total`，`by=status` 另带 `label`（已完成 / 已中断（你停止了）/ 已中断（被你的新消息撤下，之后重做）/ 已中断（中途出错），语言随实例）；`usage.reconcile` 的 `by_source.*` 和 `total` 带 `interrupted_calls`。这些数都已包含在原来的 `calls` / `prompt` / `completion` 里。
- 目标循环每一圈的状态「已中断」（`cancelled`）和上面同名；这一圈的用量照实累计。

## 需要用户拍板的问题

见执行报告。


## 查询方式（M38）

- 写入只有 `ledger.insert` 一处（`Ledger.record`、分享方结算 `compute_share.store.add_usage` 都经它；`hybrid/sessions.py` 的镜像写入是唯一例外）。每一行带 `kind`（LLM 任务类别，取自记账上下文；朋友代跑那一行固定 `share.forward`）、`ttft_ms`（这一次上游尝试到第一块数据的用时，没收到首字为空）、`dur_ms`（这一次尝试从发出请求到结束的用时）。用时的两个时刻来自模型门的钟（`model_gate.first_token()` 记的首字时刻），不另起一套计时。
- `usage.stats`：`by` 取 `kind` 按类别汇总（调用数、输入 / 输出、`failed_calls`、`interrupted_calls`、平均 / 最大 `dur_ms`、平均 `ttft_ms`，只统计非空的行），`by=run` 按运行；`kind` 为空的老行归 `""`。
- `llm.kinds.list`：每项带 `usage_7d {calls, failed, cut}`，从 `usage` 表近 7 天算（走 `ix_usage_kind`），重启不清零；原来的内存命中计数 `hits` / `last_hit_ms` 已删。
- 两个接口都是内部（运维 / 调试）接口，端上不读。
