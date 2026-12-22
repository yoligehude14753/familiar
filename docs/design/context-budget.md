# 上下文预算：模型窗口、token 计量、压缩、裁剪与记忆检索

状态：方案已由用户拍板（2026-11-25），部分实现。基线 `f2828ec6d` 已有：`model/tokens.py` 的 `estimate_budget`、`model/model_profile.py`（档位与生效窗口）、`model/context_budget.py`（`budget_for` / `measure`）、`model/segments.py`（按 token 分段）、`model/engine_probe.py` 的 `engine_facts` 读引擎自报窗口（`ctx`）。其余为待实现。
取代 `docs/design/context.md` 里「按字符触发压缩」和那几项字符参数；flush、摘要插回原位、压缩后重读 skill 与 todo、遗忘遮盖这些我们自己的机制保留不变。

## 1. 要解决的问题

1. **阈值和模型无关。** 压缩触发 60000 字、请求兜底 `fit.max_chars`、历史取最近 400 条、压缩扫 10000 条，全是写死的字符数和条数，换模型什么都不跟着变。
2. **按字符而不是 token 计。** 中文、英文、代码的字符与 token 比例差好几倍；而且只算了历史消息，没算系统提示、工具定义和图片。
3. **服务商每次都报了真实 token 数**（`usage.prompt_tokens`，已记进 `usage` 表），但没用来做上下文控制。
4. **超限处理分散**：`model/llm.py` 撞超长后按「这次的六成」学一个字符上限再裁一次；回合层不知道，也不会压缩。
5. **到处是写死的截断**：flush 读 12 万字、记忆整理每条 1200 字、采集摘要 16000 字、会话压缩每条 1500 字……放不下就砍，信息悄悄丢掉。

## 2. 借鉴来源

| 来源 | 许可 | 用法 |
|---|---|---|
| pi（`@earendil-works/pi-coding-agent` / `pi-ai`） | MIT | 照思路自写：阈值挂在模型窗口上、`reserveTokens` / `keepRecentTokens`、「上次回报 + 尾部估算」、`findCutPoint`、结构化六节摘要与增量更新、摘要输入里工具结果截 2000 字、工具结果 2000 行 / 50KB、超限报错识别表、超限后压缩重试一次、每回合结束检查阈值 |
| nanoMuse（`~/Documents/nanoMuse-src`，commit f86708a） | GPL-3.0-or-later | 改写引入并在文件头注明出处（先例 `model/context_fit.py`、`textclip.py`、`model/tokens.py`）：`estimate_tokens`、`context_messages`（最近 N 条且不拆工具交互）、`fit_context`、`keep_newest_images`、`memory/embeddings.py`（BM25 + 可选向量、RRF） |
| 我们已有 | — | `model/context_fit.py`、`model/engine_probe.py`、`model_errors._CONTEXT`、`turn/turn_compaction.py`、`model/segments.py` |

## 3. 四道防线（各管各的，触发条件逐级递增、不重合）

```
估算上下文 tokens（§5）
    │
    ├─ ① 选窗：每步都做。最近 80 条（不拆工具交互，本轮输入必带）；最新 4 条带图消息保留图片
    │
    ├─ ② 压缩：> trigger（窗口 × 80%）          → 改写库里的历史（摘要替换旧消息），持久生效
    │        每回合结束检查；回合中某一步发请求前发现已超 → 同步压本轮之前的部分
    │
    ├─ ③ 请求前裁剪：> hard（窗口 − 16384）      → 只改这一次请求的副本，库不动
    │        工具结果依次截到 4096 / 1024 / 256 字（留头尾）→ 仍超就整组删最早的工具交互
    │        系统提示、用户原话、本轮输入、压缩摘要、工具参数从不截
    │
    └─ ④ 超限兜底：服务商明确报「超出上下文」     → 聊天类：上抛回合层，强制压缩 + 本步重试一次
                                                 管线类：llm 层裁剪重试
                                                 两类都记下学到的上限（后端 × 模型，token，落库）
```

**为什么四道不重合：**
- ② 在 80% 动手，③ 在「窗口减输出余量」才动手（256K 档约 93.75%，1M 档约 98.4%）。正常情况下 ② 已经压回去了，③ 不会触发。
- ③ 只在 ② 做不到时兜底：单个回合里工具结果越积越多（一回合最多 64 步，回合中途只压本轮之前，本轮自己的工具结果压不掉）；压缩失败；单条工具结果巨大。
- ④ 管「估算错了」：③ 按估算放行，但服务商真实分词更大，或档位比引擎实际的大。只有服务商的报错是准的。
- ② 是持久的，③ 是一次性的（下一步重新算）。③ 每触发一次都在删掉的位置插一条隐藏说明（现有 `context_fit.dropped_note`）。

## 4. 模型窗口：两档，全局配置

| 档位 | 窗口 | 说明 |
|---|---|---|
| `256k` | 262144 | **默认**。没配就是这一档 |
| `1m` | 1048576 | 手动配 |

- **只在一个地方配**：Core 数据目录的 `familiar.env` 里写 `PAM_CONTEXT_TIER=256k|1m`，对所有来源、所有模型全局生效。**不做设置页**，不按来源分档；写了不认识的值按默认档并记告警（`model_profile.tier_of`）。
- **生效窗口** = min(档位, 引擎自报, 撞超长后学到的上限)，三者里没有的不参与（`model_profile.context_window`）。
- **引擎自报**：同步来源时 `engine_probe.engine_facts` 读一次，记在 `Provider.engine_ctx`。
  - Strata：`/v1/status` 的 `context.native`（daheng / heyi 实测 262144）。Strata 用 `--batch` 并行时每个 slot 有自己的 session（引擎 `--help`），**每路各自一份完整窗口**，所以直接用 `context.native`，**不除以并行路数**（`concurrency.serving = 8` 只影响模型门名额）。
  - llama.cpp：`/props` 的 `default_generation_settings.n_ctx`，已是每路的值（总 `-c` 按 `-np` 均分后），直接用。
  - 同一模型有多个后端时取各后端自报的最小值。
- **例**：daheng Strata 自报 262144，`PAM_CONTEXT_TIER=1m` 时仍按 256K 算。
- **切换模型**：每一步按本步实际选中的模型重新算预算。回合中途因 fallback 换到窗口更小的模型时，③ 按小窗口裁。

## 5. token 计量

### 5.1 估算规则（nanoMuse，已实现 `tokens.estimate_budget`）

```
estimate_budget(messages, tools) =
    ceil((UTF-8 字节数 − 3 × 中日韩字符数) / 4)
  + 1.5 × 中日韩字符数
  + 4096 × 图片张数
```

整个请求（消息 + 工具定义）序列化成 JSON 后算，结构开销一并计入；图片先去掉 data URL 再按固定值另算。故意估高：估高只会让压缩早一点，估低会撞超限。

和现有 `tokens.estimate` / `estimate_prompt`（朋友分享准入用，宁低勿高，S12）目的相反，分开保留、不要混用。

### 5.2 用真实回报替换估算（pi `estimateContextTokens`，已实现 `context_budget.measure`）

```
当前上下文 tokens = 最近一条带 usage 的助手消息的 (prompt_tokens + completion_tokens)
                 + 它之后新增消息的 estimate_budget
没有可用回报时   = 系统提示 + 工具定义 + 全部历史，整段估算
```

- 助手消息入库时把本次调用的 `usage` 写进 `messages.meta.usage`（`prompt_tokens`、`completion_tokens`、`model`）。`usage` 表照记（记账用）。
- 回报失效：那条助手消息之后发生过压缩，或本步模型和那次不同，就整段估算。

## 6. 预算怎么算（全部由窗口推出，已实现 `model/context_budget.py`）

```python
@dataclass(frozen=True)
class ContextBudget:
    window: int       # 生效窗口（§4）
    reserve: int      # 输出余量 16384（pi reserveTokens；不超过窗口的 1/4）
    trigger: int      # ② 压缩阈值 = window × 0.8
    hard: int         # ③ 请求硬上限 = window − reserve
    input_max: int    # 一次摘要 / 整理类调用的输入上限 = window × 0.8（§9）
    keep_recent: int  # ② 压缩后保留原文 20000 token（pi keepRecentTokens）
```

`budget_for(cfg, model, learned_tokens)`：每步按本步模型算。

**trigger 和 keep_recent 要对得上**：压完剩下的（系统提示 + 工具定义 + 摘要 + 保留原文）必须明显小于 trigger，否则刚压完又要压。256K 档 trigger ≈ 209715，固定开销按 40000、保留 20000，加摘要仍远低于一半。窗口很小时 `budget_for` 自动把 keep_recent 下调（最低 2000）并告警。

## 7. ② 压缩

### 7.1 触发（行为与 pi 一致）

| 时机 | 条件 | 做法 |
|---|---|---|
| 每回合结束（已有 `after_turn`） | 当前 tokens > trigger | 后台压（闲时档，不挡下一句话），只换判断条件 |
| 每步发请求前（新增） | 当前 tokens > trigger，且本轮输入之前有可压的部分 | 同步压**本轮之前**的历史，压完重算本步上下文；不压本轮自己的工具交互 |
| 回合开头（已有 `before_turn`） | 当前 tokens > hard | 同步压，只换判断条件（字符改 token）；后台压缩没赶上、历史已接近窗口时，不让第一步就撞 ③ |
| `/compact` | 手动 | 照旧 |
| ④ 超限兜底 | 服务商报超长（聊天类） | 强制压缩（§8） |

- **去掉失败冷却**（`failure_cooldown_s`）和**整步超时**（`timeout_s`）：失败了下一回合结束会再检查、再压，和 pi 一样。
- 保留「一个会话同时只压一次」，压缩中新来的消息不在区间内、不丢。

### 7.2 切点（pi `findCutPoint`）

1. 从最新往前累加每条消息的 `estimate_budget`，累计到 ≥ keep_recent（20000）时停下。
2. 切点只能落在**用户发言**（非隐藏）处，往后找最近的一个；不拆工具交互，不切进本轮。
3. 切点之前全部进摘要，之后原样保留。
4. 找不到合法切点（例如只有一个超长回合）：不压，交给 ③。

取代现有「至少保留最近 10 条」。压缩扫描不再 `limit=10000`，看全部未压缩的历史。

### 7.3 摘要

- **格式**：pi 的结构化六节——目标 / 约束与偏好 / 进度（已完成、进行中、受阻）/ 关键决定 / 下一步 / 关键上下文。加上我们现有的硬要求：单号、链接、路径、ID、金额、日期逐字照抄；没做完的标「未完成」；不补原文没有的事；用对话本身的语言。
- **提示词拼法**：接入现有 `pipeline_step` 的拼法（`prompts/steps/compaction.md` 改写为六节；新增增量版 `steps/compaction_update.md` 并登记 REGISTRY），不另起一套。
- **增量更新**：上一次的摘要不再当普通消息重新喂，而是作为 `<previous-summary>` 传入，用 pi 的更新提示合并（保留仍有效的、更新进度、删掉已被取代的），避免「摘要的摘要」越压越失真。
- **输入**：要压的那段序列化成文本（pi `serializeConversation`，防止摘要模型把对话接着说下去）。**工具结果每条截 2000 字**（照 pi）——这是唯一保留的摘要输入截断。整段超过摘要模型的 `input_max` 时用 `model/segments.py` 分段摘要再合并，不截断。
- **输出**：不设上限（不再固定 600 字，也不设 `summary_max_tokens`）。返回 `finish_reason == "length"`（撞了服务商的输出上限）算这次压缩失败，不写摘要、历史不动。

### 7.4 flush 与压缩的关系

同一段对话，两次调用，**提示词不同、写回位置不同**：

| | 输入 | 提示词 | 写回 |
|---|---|---|---|
| 压缩 | 切点之前那段（§7.3 序列化） | `steps/compaction.md` / `compaction_update.md` | 替换历史的隐藏摘要消息 |
| flush | 同一段 | `steps/memory_flush.md` | 当天日记要点 |

flush 先做、失败不挡压缩（照旧）。flush 输入不再 `[:120000]`，不再截 MEMORY.md 6000 / 当天日记 4000 字；放不下 `input_max` 时按 §9 分段。

## 8. ④ 超限兜底

### 8.1 识别

`model_errors._CONTEXT` 合并 pi `utils/overflow.js` 的 `OVERFLOW_PATTERNS`（Anthropic、OpenAI、Gemini、Bedrock、OpenRouter、LiteLLM、z.ai、Ollama、DashScope/Qwen 等），保留已有的中文与 `n_ctx`、`range of input length` 规则。另照 pi 识别「静默超限」：`finish_reason == "length"` 且输出为 0、输入接近窗口。

### 8.2 处理

| 层 | 做法 |
|---|---|
| `model/llm.py`（单次调用） | 撞超长都先**记下学到的上限**：按「后端 × 模型」、token 单位、落库（重启不丢），下次 `budget_for` 自动变小。**聊天类角色**（chat / subagent / tasks / goals）不在这一层裁，抛 `LLMError(kind="context")` 给回合层；**管线类角色**（flush、compaction、feed、ideas…）没有回合层，在这一层按新上限裁剪重试一次 |
| 回合层（新增） | 捕获 `kind="context"` → 强制压缩 → 本步重试一次 → 仍失败才按 `model_errors` 的 `context` 文案报给用户。每回合最多兜底一次 |

## 9. 去掉写死的截断：按窗口放、放不下分段

**规则**：每次模型调用的输入 ≤ 所用模型窗口的 80%（`ContextBudget.input_max`）。放不下用共用分段工具 `model/segments.py`（`split_by_budget` 按顺序装箱、不拆单条；`run_segments` 逐段调用再合并）。只有**单条**本身超了预算且切不开时才截断，并记日志。

去掉的截断：

| 位置 | 原截断 |
|---|---|
| flush | transcript `[:120000]`；MEMORY.md 6000 字；当天日记末尾 4000 字 |
| 记忆整理 | 每条 1200 字；USER.md 3000 字 |
| 历史回读 | 末尾 4000 字；取 1/3 |
| 采集摘要 | 40 条 / 16000 字；OCR 4000 字 |
| 会话压缩 | 每条 1500 字；摘要 600 字 |
| 常驻文件注入 | 总上限 24000 字（`memory.inject.standing_max_chars` / `standing_context_chars`）：去掉，常驻文件全量注入，整体由 ②③ 管 |

**保留的两处截断**：
1. ③ 请求前裁剪（4096 / 1024 / 256 字，只改请求副本）。
2. 单条工具结果入库上限 2000 行 / 50KB（pi `DEFAULT_MAX_LINES` / `DEFAULT_MAX_BYTES`，先到为准），替换各工具里写死的 `[:20000]`；超出时告诉模型可以用 offset 继续读。

（另有 §7.3 摘要输入里工具结果每条 2000 字，属于压缩内部规则。）

## 10. ① 选窗与图片

- **最近 N 条**：`step_rows` 的 `limit=400` 改成 80（nanoMuse `context_messages`）：不从工具交互中间开始，往后推到下一条用户消息；单个回合本身超过 80 条时，从本轮输入起全取（T-163 规则保留）。
- **图片**：照 nanoMuse `keep_newest_images`，只有最新 4 条带图消息保留图片，更早的只留文字说明（库里不动）。

## 11. 记忆检索

- **检索方式**（照 nanoMuse `memory/embeddings.py`）：BM25（SQLite FTS5，trigram 分词）为主；两个字的短词 trigram 匹配不到，用 `LIKE` 补充，**排在 BM25 结果后面**；可选向量检索，与 BM25 用 RRF（k = 60）合并。向量模型默认为空，为空时只走 BM25 + LIKE。
- **去掉每轮自动检索预取**（`auto_hits`，按本轮原话取 5 条）。模型需要时自己调记忆搜索工具，默认返回 **10 条**（原 `retrieval.tool_top_k` / `memory_top_k` = 8）。
- **每轮仍直接带 4 类基础信息**（不经检索）：
  1. 还没整理进文件的边界（用户说过的「别做 / 不要」）；
  2. 还没整理进 USER.md 的称呼、时区等个人信息；
  3. 2 小时内用户明说「记住」的内容；
  4. 7 天内的安排。

## 12. 统一模型配置

### 12.1 只读门面 `model/model_config.py`（新增）

各处不再自己去翻 `Config` 的各个字典和 `model_sources`，统一从门面取一个模型的属性（只读；写入仍走 `model_sources` 和 `familiar.env`）。门面收拢的 8 处属性：

| # | 属性 | 现在散落在 |
|---|---|---|
| 1 | 生效上下文窗口（档位、引擎自报、学到的上限） | `model_profile`、`Provider.engine_ctx`、`llm.py` |
| 2 | 思考模式开关 | `Config.thinking_pref`、`model_options` |
| 3 | 识图 | `Config.vision_pref`、`vision_route` |
| 4 | 图片尺寸上限 | `Config.image_limits`、`policies/vision.toml` |
| 5 | 结构化输出方式（json_schema / tool / 降级照用） | `Config.structured_output`、`schema_degrade_pref` |
| 6 | 系统提示并入首条用户消息 | `Config.system_fold_pref`、`system_fold` |
| 7 | 后台也优先用它 | `Config.bg_first_pref` |
| 8 | 并发名额（配置值、设置页值、引擎自报） | `Provider.concurrency` / `pref_concurrency` / `auto_concurrency`、`model_gate` |

### 12.2 服务商预设表与能力标记

- 服务商预设表（OpenAI、Anthropic、百炼、DeepSeek、Kimi、OpenRouter …）从 `model_sources.PRESETS` 迁出，放到门面旁边作为数据表。
- 每个模型 / 来源加能力标记 `capability: chat | embedding`。对话路由只看 `chat`，向量请求只看 `embedding`，不再靠 `models = ["*"]` 匹配。

### 12.3 向量来源（评估结论，见分支 `claude/embedding-eval` 的 `docs/design/embedding-eval.md`）

- Strata 没有 `/embeddings`（daheng、heyi 实测 404），平台模型这一路拿不到向量。
- 调用层已有 `LLMClient.embeddings`（OpenAI 兼容 `POST /embeddings`），`memory._embed` 已在用。
- 缺的是**模型配置里的向量来源**：今天 `dedup.embed_model` 只是个模型名，按 `providers_for` 会被 `"*"` 匹配到 Strata 然后 404。加上 `capability: embedding` 后向量请求只发给声明了向量能力的来源。向量来源先走 `familiar.env` 配置，不做设置页。

## 13. 接口与改动点

### 13.1 模块

| 文件 | 状态 | 职责 |
|---|---|---|
| `model/tokens.py` | 已有 `estimate_budget` | 预算估算 |
| `model/model_profile.py` | 已有 | 档位（`PAM_CONTEXT_TIER`）与生效窗口 |
| `model/context_budget.py` | 已有 | `budget_for` / `measure` |
| `model/segments.py` | 已有 | 按 token 分段与合并 |
| `model/engine_probe.py` `engine_facts` | 已有 `ctx` | 引擎自报窗口 |
| `model/model_config.py` | 新增 | 统一模型配置只读门面（§12） |
| `turn/context_window.py` | 新增 | 选窗、图片保留（§10） |

`turn/agent.py`、`turn/turn_prompt.py`、`app.py` 只改调用点（治理棘轮限制这几个文件的行数与 app 属性数）。

### 13.2 改动的现有代码

| 位置 | 改动 |
|---|---|
| `turn/turn_prompt.py` | `step_rows` 改调 `context_window`；`fit` 用 `budget.hard`、token 单位；常驻注入去掉总上限；去掉 `auto_hits` 预取，改带 §11 的 4 类基础信息 |
| `model/context_fit.py` | `size()` 改 `estimate_budget`；`fit_request` 同步改单位 |
| `turn/turn_compaction.py` | 用 `ContextBudget`；切点按 §7.2；摘要六节 + 增量；新增步前同步压；去掉冷却与整步超时 |
| `prompts/steps/compaction.md` / 新增 `compaction_update.md` | §7.3 |
| `model/llm.py` | 聊天类超长上抛；学到的上限按后端 × 模型、token、落库；`usage` 写进助手消息 `meta.usage` |
| `model/model_errors.py` | 合并 pi 正则；静默超限 |
| `model/model_sources.py` | 预设表迁出；`capability` |
| `conf/config.py` / `config_check.py` | 去掉 `compaction_chars`、`compaction_keep_recent`、`standing_context_chars`；`memory_top_k` 默认 10（读到旧键告警并忽略） |
| `hybrid/__init__.py`、记忆整理、采集摘要、历史回读 | 去掉 §9 列的截断，改用 `segments` |
| `tools/*` 读文件类 | `[:20000]` 改 2000 行 / 50KB |
| 记忆检索 | §11 |

### 13.3 协议（`proto/CONTRACT.md`）

| 接口 | 变化 |
|---|---|
| `models.sources.list` / `models.list` | 每个模型新增 `context_tier`、`context_window`（生效值）、`engine_ctx`、`learned_ctx`（只读展示，可为 null；取自 `model_profile.describe`） |
| `delta.compaction_started` / `compaction_done` | 新增 `tokens_before`、`tokens_after`、`trigger`（`"turn_end" \| "step" \| "turn_start" \| "manual" \| "overflow"`） |
| `chat.status` / `/status` | 新增 `context_tokens`、`context_window`、`context_source` |

不新增写入档位的接口（档位只在 `familiar.env`）。混合执行：窗口跟着**执行这一步的 Core** 所用的模型和它自己的 `familiar.env` 走。

## 14. 参数总表

来源列：**pi** = 照搬 pi；**nano** = 照搬 nanoMuse；**定** = 用户已拍板。

| 键 | 值 | 来源 | 说明 |
|---|---|---|---|
| `PAM_CONTEXT_TIER`（`familiar.env`） | `256k`（默认）/ `1m` | 定 | 全局档位，§4 |
| `compaction.trigger_ratio` | 0.80 | 定 | ② 触发 |
| `compaction.input_ratio` | 0.80 | 定 | 一次调用输入上限 `input_max`，§9 |
| `compaction.reserve_tokens` | 16384 | pi | ③ hard = window − reserve |
| `compaction.keep_recent_tokens` | 20000 | pi | 压缩后保留原文 |
| `compaction.summary_format` | 六节结构 + 增量更新 | pi | 输出不设上限，`length` 算失败 |
| `compaction.summary_tool_result_chars` | 2000 | pi | 摘要输入里每条工具结果，唯一保留的摘要输入截断 |
| `estimate.bytes_per_token` | 4 | nano | |
| `estimate.cjk_tokens_per_char` | 1.5 | nano | |
| `estimate.image_tokens` | 4096 | nano | |
| `window.max_context_messages` | 80 | nano | ① 选窗 |
| `window.max_context_images` | 4 | nano | 最新几条带图消息保留图片 |
| `fit.shrink_steps` | 4096 / 1024 / 256 字 | nano（已在用） | ③ |
| `overflow.patterns` | pi `OVERFLOW_PATTERNS` + 已有 | pi | ④ |
| `overflow.retry` | 1 次 | pi | ④ |
| `overflow.learned_scope` | 后端 × 模型，token，落库 | 定 | ④ |
| `tools.result_max_lines` / `result_max_bytes` | 2000 行 / 50KB | pi | 单条工具结果入库上限 |
| `memory.retrieval.tool_top_k` | 10 | 定 | 记忆搜索工具默认条数 |
| `memory.retrieval.rrf_k` | 60 | nano | BM25 + 向量合并 |
| `memory.retrieval.embed_model` | 空 | nano | 为空不走向量 |

### 删除的参数

| 旧参数 | 原因 |
|---|---|
| `compaction.trigger_chars` / config `compaction_chars`（60000） | 被 `trigger_ratio` 取代 |
| `compaction.keep_recent` / config `compaction_keep_recent`（10 条） | 被 `keep_recent_tokens` 取代 |
| `compaction.summary_max_chars`（600） | 摘要输出不设上限 |
| `compaction.transcript_chars_per_message`（1500） | 改为工具结果每条 2000 字 + 超 `input_max` 分段 |
| `compaction.failure_cooldown_s`（600） | 去掉冷却，每回合结束重新检查 |
| `compaction.timeout_s`（240） | 去掉整步超时 |
| `fit.max_chars` | 被 `hard` 取代 |
| `flush.memory_md_chars`（6000）、`flush.today_diary_chars`（4000） | flush 不截断，放不下分段 |
| `memory.inject.standing_max_chars` / config `standing_context_chars`（24000） | 常驻注入不设总上限 |
| `memory.auto_hits.*`（每轮预取 5 条、片段 200 字） | 去掉每轮自动检索预取 |
| 代码里的 `limit=400`、`limit=10000`、`[:20000]`、`[:120000]`，记忆整理 1200 / USER.md 3000，历史回读 4000 与 1/3，采集摘要 40 条 / 16000、OCR 4000 | 见 §9、§10 |

## 15. 测试

| 用例 | 断言 |
|---|---|
| 估算 | 纯中文、纯英文、混合、带图、带工具定义各一组，和 nanoMuse 规则手算一致 |
| 回报替换 | 有 usage 时 = 回报 + 尾部估算；压缩后、换模型后回报失效 |
| 档位 | `familiar.env` 不写 = 256k；`1m` 生效；乱写按默认并告警 |
| 窗口 | 档位、引擎自报、学到的上限三者取小；Strata `context.native` 不除以 `concurrency.serving`；llama.cpp 取 `n_ctx` |
| 预算一致性 | 极小窗口时 keep_recent 自动下调并告警 |
| 切点 | 保留 20000 token；只落在用户发言；不拆工具交互；不切进本轮；找不到切点时不压 |
| 触发 | 回合结束超 trigger 后台压；压缩失败后下一回合结束会再压（无冷却）；无整步超时 |
| 步前压缩 | 长回合中途超 trigger 时只压本轮之前，本轮工具交互完整 |
| 摘要 | 六节结构；第二次压缩走增量，上次摘要作为 `<previous-summary>`；工具结果每条截 2000 字；`finish_reason=length` 算失败、历史不动 |
| flush 与压缩 | 同一段输入、不同提示词；压缩写摘要消息，flush 写当天日记 |
| 分段 | 超 `input_max` 时分段再合并，原文不截；单条超限才截并记日志（flush、记忆整理、采集摘要、历史回读、压缩各一例） |
| 常驻注入 | 超过 24000 字也全量注入 |
| ③ 裁剪 | 系统提示、用户原话、本轮输入、摘要、工具参数不被截；工具组不被拆开；有删除时插隐藏说明 |
| ④ 兜底 | 各家超长报错都识别成 `context`；聊天角色压缩后重试一次，第二次失败报 `context` 文案；管线角色在 llm 层裁剪重试；学到的上限按后端 × 模型落库、重启后仍在 |
| 工具结果 | 超 2000 行或 50KB 截断并提示 offset |
| 选窗 | 80 条不拆工具交互；只有最新 4 条带图消息保留图片 |
| 记忆检索 | BM25 命中；两字短词走 LIKE 且排在后面；配了向量时 RRF 合并；默认 10 条；不再每轮预取；4 类基础信息每轮都带 |
| 模型配置 | 8 处属性都从 `model_config` 取到与原来一致的值；`capability=embedding` 的来源不进对话路由，向量请求不发给 Strata |
| 契约 | `models.*` 新字段、`compaction` 事件新字段导出一致 |

## 16. 不做

- 每个模型的精确 tokenizer（tiktoken、Qwen HF tokenizer 等）：用「回报 + 估算」。
- 设置页（web / Android / macOS 都不加上下文档位或向量来源的设置项）。
- 摘要质量验证（人工或模型评分）。
- daheng 真实长对话测试。
