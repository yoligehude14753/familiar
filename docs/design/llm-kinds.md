# LLM 任务配置层（kind → 配置）

> 状态：**接口已落地**（`core/src/pam/model/llm_kinds.py`、`core/src/pam/prompts/policies/llm_kinds.toml`）。调用点接入分批做：**通用批（非主动、非手机）已接入，见 §7**；**主动 / 卡片 / 任务批已接入，见 §8**；**手机 / 云浏览器 / 看屏批已接入，见 §9**；agent 里的调用点由别的任务接入。没接入的调用点行为与之前完全一致。
> 来源：UNIFY-SPEC §3（用户 11-16 晚）：「每种 LLM 任务用哪个模型、什么参数、能用哪些工具、输出格式、失败怎么重试，没有配置，散在各调用点。换模型、调参数只改配置。」
> 关联：[task-system.md](task-system.md)（job 的 kind 清单——管「谁在想、想几件、谁先想」）、[run-center.md](run-center.md)（模型门与六档）。本文管的是另一件事：**每一种事该怎么调模型**。两者不重叠，见 §1。
> 证据约定：`文件:行号` 是在本分支（基于 `私有仓库/claude/next-merge-1113` `370fba315`）里打开核过的位置；**推断**＝从代码读出来、没有运行验证的结论。

---

## 0. 一页纸

- 一种事＝一个 **kind**，名字「域.用途」（`proactive.judge`、`phone.verify`、`option.supply`…），共登记 69 个，覆盖现在所有会调模型的地方。<!-- kinds: 69 -->（这一行标记由 `tests/test_kind_retry.py` 与 `len(BUILTIN)` 比对；任何增删类别的包都要同步改它。）
- 每个 kind 的配置有八样：`model`、`params`（温度 / 最大输出 / 超时）、`allowed_tools`、`output`（free / json / schema + schema 名）、`retry`（形状重问：`max` / `backoff_s` / `feedback` / `switch_model`）、`call_retry`（整次调用重试：`max` / `on` / `backoff_s`）、`fallback`（本类别的回退模型）、`require`（必须具备的能力）。
- **默认值 ＝ 现状**。所有字段「空」都表示「沿用调用点现在的做法」：`model` 空 = 照旧按 role 走 `cfg.model_for(role)` 和来源顺序；数是 `None` = 调用点自己的值；`allowed_tools` 是 `None` = 不另加限制。只有代码里本来就写死的常量（`option_agent` 的 8 秒 / 300 字、`phone_pay` 的 30 秒 / 900 字…）才写进默认值。
- **改 `llm_kinds.toml` 即生效，不用重启**（按 mtime 复查，下一次 `kind_cfg` 就是新值）。没登记的 kind 回退到「全空」并记一次日志。
- 内部接口 `llm.kinds.list`（owner 的设备可调）列出全部 kind 的默认 / 生效值 / 被配置改过的字段 / 被取了几次，接入的人拿它核对。

## 1. 它和已有的东西怎么分工（不改变现有行为）

| 已有件 | 管什么 | 和本层的关系 |
|---|---|---|
| `jobs/registry.py` 的 `KINDS`（`card_gen` / `delegated` / `loop_round` …，`jobs/registry.py:63-77`） | **job 的类型**：谁在想、占几个名额、排哪一档、等多久 | **不是同一份清单**。job kind 是「一次执行」的类型，粒度粗；本层 kind 是「一次模型调用的用途」，粒度细（一个 `card_gen` job 里有 `proactive.judge`、`proactive.research`、`proactive.offer`、`proactive.card_gen` 四种调用）。本层不碰名额、档位、队列 |
| `model_gate`（`model_gate.py`） | 每个后端同时在途几个、六档排队、撤后台、退避 | 不动。本层的 `retry.backoff_s` 只管「这一种事失败后自己再试前等多久」，不替代模型门对 429 / 5xx 的整后端退避 |
| `Config.model_for(role)` / `chain_for(role)` / `model_sources`（`config.py:467-485`） | 选**哪个模型 / 哪个来源** | 本层的 `model` 为空时原样走它；非空时只是把别名当作 `llm.chat(model=…)` 传进去（同 `wf.model` 的显式模型，§2） |
| 人设、prompt、各领域 policy | 写什么给模型 | 无关 |

一句话：**job 管「谁先想」，kind 管「怎么想」。**

### 1.1 重试三层各管什么

| 层 | 管什么 | 谁实现 | 配置 |
|---|---|---|---|
| 传输层 | 单次请求内遇到 429 / 5xx 的等待与重发；整后端的退避 | `llm.chat` 内部、`model_gate.RetryPolicy` | 不在本层配置 |
| 整次调用 | 调用抛错（超时、限流、上游错、网络断…）后整个再来一次 | `kind_call.attempts` | `call_retry`：`max`（默认 0）、`on`（空 = `timeout` / `rate` / `upstream` / `network` / `connect`）、`backoff_s`；`auth` / `quota` / `context` / `paid_fallback_needs_ok` 无论怎么配都不重试 |
| 形状重问 | 调用成功了，但解析 / 校验没过：带着错误再问同一个模型，必要时换回退模型从头来 | `llm_json.parse_with_retry`、管线 `Workflow._model` | `retry`：`max`（同一个模型再问几次）、`feedback`、`switch_model`、`backoff_s`（每次重问前，之后翻倍；换回退模型前不睡） |

两组字段互不影响：`llm_json` 不吞调用抛出的错，调用抛错一律往外抛，由外层 `kind_call.attempts` 按 `call_retry` 决定重不重试；`llm.chat_json` 只做形状重问，不做整次重试。`phone.operator` 两个数各管一条路：`llm.proxy` 走 `kind_call` 读 `call_retry`，退回重问读 `retry`。旧的 `retry.on` 已取消（不兼容旧版本，覆盖文件里写了不识别）。

## 2. 现状：「选模型」的所有入口与优先级（接入前必读）

本层要在**不改变现状**的前提下加一层，所以先把现有入口都列出来。`role` 是目前唯一的「按用途选模型」的键。

| # | 入口 | 做什么 | 位置 |
|---|---|---|---|
| S1 | `config.toml [models]` 的角色 → 模型（`chat` / `subagent` / `tasks` / `goals` / `compaction` / `flush` / `*_writer` / `*_judge` / `heartbeat` / `diary_writer`，共 24 个角色），旧配置缺的角色走 `LEGACY` 映射 | `Config.base_model_for(role)` | `config.py:19-27,467-469` |
| S2 | 角色回退 `[models.role_fallback]` 与全局 `fallback`；平台组的候选 = 本角色模型 + role_fallback + fallback | `Config.chain_for(role)` | `config.py:471-477` |
| S3 | 用户来源（设置 › 模型，`src:<id>`）与来源顺序 `Config.sources`；有来源时 `model_for` 取链的第一个 | `Config.model_for` / `model_sources.py` | `config.py:479-485` |
| S4 | **per-session / per-对象的模型**：Bot 自己的模型（`bot["model"]`）；工作流步骤指定的模型（`opts["model"]`）——后者优先 | `agent.py` 的 `run_turn` 里 `kw = {"role": role, …, **opts.model | bot_model}` | `agent.py:2338,2478` |
| S5 | 管线步骤：`wf.model(step, role=…)` → `app.cfg.model_for(role)`；失败后换 `kind_call.switch_target` 选的回退模型（kind 的 `fallback` ＞ 角色链）+ `retry_temperature` 从头重做；默认模型**不显式传 `model=`**（传了会把它钉在候选第一位，绕过后台的来源排序） | `pipeline.py` `_model` / `_attempt` | `pipeline.py:235-250,310` |
| S6 | 手机截图 / 读图：自己挑能看图的来源逐个试，显式 `model=m, fallback=False` | `phone_vision.status(app)["models"]`、`vision_route.py:195`、`ingest/images.vision_model` | `phone_vision.py:167,232,707`、`ingest/images.py:254` |
| S7 | `llm.chat` 自己的兜底：`candidates(role, model, bg, no_share)`——显式 `model` 钉第一位，其后是 role 的链；`share_allowed(role)` 决定朋友分享的来源能不能用（只有 `SHARE_ROLES`） | `llm.py` | `llm.py:56,526-570,727` |
| S8 | 思考模式按**模型**（`thinking.patch`）；结构化输出方式由 `kind_call.plan` 按 kind 的 `require` 判断（`cfg.structured_mode` 只许 `config.py` / `kind_call.py` / `llm.py` 调） | `llm.py:791-793` | – |

**所以 `role` 不能丢**：它同时决定默认模型（S1–S3）、朋友算力能不能用（`share_allowed`，S7）、档位猜法（`model_gate.guess(role)`）、`CUT_CONTINUE_ROLES` 等。本层因此给每个 kind 回填**现状的 role**（`KindCfg.role`，只读，不开放给配置文件改），接入时调用点原样 `role=cfg.role`，行为不变。

**接入后模型的优先级（建议，由接入的人落实）**：工作流步骤指定的模型（S4）＞ Bot 自己的模型（S4）＞ **`kind_cfg.model`（本层，非空才算）**＞ role 默认（S1–S3）。理由：前两者是用户在界面上的明确选择，比配置文件更具体；本层是「这一种事」的默认。`model` 为空时三者之后就是现状。

> 朋友经中继借用本机（`role="share"`，`compute_share/forward.py`，模型由对方指定）只登记成 `share.forward` 用于记账，不开放参数（`locked`）。`role="test"` 的「设置 › 模型 › 测试」原先也不登记，通用批接入时登记成 `source.test` / `engine.probe`（见 §7；被测的模型由调用方指定，kind 的 `model` 对它们不起作用）。

## 3. 数据结构与接口（已定，别改签名）

```python
from pam.model.llm_kinds import kind_cfg, register, list_kinds, KindCfg, KindConflict

cfg = kind_cfg(app, "proactive.judge")          # → KindCfg，永远不抛错
await llm.chat(msgs, role=cfg.role, **cfg.chat_kwargs())   # chat_kwargs：只带非空的 model / temperature / max_tokens
register("my.kind", {"role": "subagent", "params": {"temperature": 0.1}, "note": "一句话用途"})
```

| 字段 | 类型 | 空值的意思（= 沿用现状） |
|---|---|---|
| `model` | `str` | `""`：照旧按 `role` 走 `cfg.model_for(role)` 与来源顺序。非空：模型别名（同 `llm.chat(model=…)`，可以是 `src:<id>`） |
| `params.temperature` | `float \| None`（0–2） | `None`：调用点自己的值（再没有就是模型默认） |
| `params.max_tokens` | `int \| None`（≥1） | `None`：同上 |
| `params.timeout_s` | `float \| None`（>0） | `None`：调用点自己的超时（如 `asyncio.wait_for`）。这一项 `chat_kwargs()` **不带**（`llm.chat` 没有这个参数），由调用点包超时时取 |
| `allowed_tools` | `tuple[str,…] \| None` | `None`：不另加限制；`()`：一个工具都不给；其余：白名单（工具显示名，同 `wf.model(tools=…)`） |
| `output.mode` | `free \| json \| schema` | `free`：自由文本；`json`：要 JSON 但不带 schema；`schema`：带 schema 的结构化输出 |
| `output.schema_name` | `str` | `""`：调用点逐步骤自己定。本层**不存 schema 本身**，只存调用点找自己 schema 用的名字 |
| `retry.max` | `int \| None`（0–10） | 形状重问：`None`：沿用调用点现在的重问（管线步骤是「形状不对重问一次 + 换回退模型」）；`0`：不重问 |
| `retry.backoff_s` | `float \| None` | `None`：沿用调用点；否则每次重问前等这么久，之后翻倍 |
| `retry.feedback` | `bool \| None` | `None`：沿用调用点（取 JSON 的重问默认带上）；`true`：重问时带上上一次的输出和错误让模型改；`false`：原样再问一遍 |
| `retry.switch_model` | `bool \| None` | `None`：沿用调用点（管线默认开，其余默认关）；`true`：同一个模型修完还不行，换回退模型从头再来一遍；只在 `max ≥ 1` 时有意义 |
| `call_retry.max` | `int`（0–10） | 整次调用重试：默认 `0` = 不重试 |
| `call_retry.on` | `tuple[str,…]` | `()`：默认白名单 `timeout` / `rate` / `upstream` / `network` / `connect`；否则只对这些错误类型重试（必须在 `pam.model_errors.KINDS` 里，不在的丢掉并记一次警告）；`auth` / `quota` / `context` / `paid_fallback_needs_ok` 写了也不重试 |
| `call_retry.backoff_s` | `float \| None` | `None`：不等；否则第一次重试前等这么久，之后翻倍 |
| `fallback` | `tuple[str,…]` | `()`：按角色链；否则管线「同一个模型修不好就换模型」用这里第一个有可用来源（`cfg.providers_for(m)` 非空）的模型，都没有来源再按角色链，再没有就不换模型只重问（`kind_call.switch_target`） |
| `require` | `tuple[str,…]` | 取值只有 `json_schema` / `vision` / `tools`，其他值丢掉并记一次警告；`kind_call.plan` 据此在候选（显式模型 / `model` 排第一 + 角色链）里选第一个全部满足的模型，并决定带 schema 还是改用提示词方式；都不满足时用第一个候选、记日志、不抛。`tools` 读设置 › 模型「测试」存下的「工具调用」一项，没测过按支持。带 schema 的结构化输出类别默认 `require = ["json_schema"]` |
| `thinking` | `str` | `""`：跟着设置里的思考模式开关（现状）；`"off"`：这一种事不思考，发这家模型自己的关闭字段（`thinking.forced_off`）；认不出怎么关、或这家没有关闭字段的模型，请求体原样不变。现在只有 `llm.chat_json` 读它（`goal.history` / `goal.grouping`；`tasks` 角色里的 `goal.round` / `task.schedule` 不动） |
| `apply_params` | `bool` | `false`：`chat_json` 不带 `params`（走 `chat_json` 的 kind 里写了参数的很多，从来没生效过，一次全开会改一批调用）；`true`：带覆盖文件里写了的 `max_tokens` / `temperature`，并带单次请求时限（`params.timeout_s`，没写读配置表 `PAM_BG_JSON_TIMEOUT_S`，只会比总时限更紧）。内置的 `goal.history` / `goal.grouping` 不设输出上限（用户要求这个场景不限）；上游自己截断（`finish_reason=length`）且半截 JSON 解析不了时抛 `llm_json.JsonTruncated`、不重问，调用点跳过这一件（`history_loop` 跳过这一组、游标照走）并记日志。`history_loop` 同一组连续超时到 `PAM_BG_JSON_TIMEOUT_SKIP` 次（默认 3）也跳过 |
| `kind`、`role` | `str` | 回填：这份配置是哪个 kind 的、现状 role（只读） |

- **`kind_cfg(app, kind)`**：登记的默认值按**字段**叠上配置文件里写的（文件没写的字段沿用默认）。没登记且配置里也没有的 kind → `KindCfg(kind=kind)`（全空）并记一次警告；只在配置里有、没登记的 → 用配置里写的，也记一次警告。内部任何错误都回退默认，不挡模型调用。`app` 现在不用（配置是进程级的），留着让以后「按 app 覆盖」时调用点不用改。
- **`register(kind, defaults)`**：`defaults` 是和 toml 里一个 kind 同形状的表，另可带 `role`、`note`，也可以直接传 `KindCfg`。**同名同值再登记是空操作；同名不同值抛 `KindConflict`**（默认值只能有一份，调用点和内置表不会悄悄互相覆盖）。kind 名必须是「域.用途」（`^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$`），否则抛 `ValueError`。内置的已经登记好了（见 §0 的标记行），**调用点只需要 `kind_cfg`，不用再 `register`**；新增 kind 才登记。
- **`list_kinds(app)`** ＝ rpc `llm.kinds.list`（`proto/CONTRACT.md`）：`{kinds:[{kind, role, note, defaults, effective, overridden, in_file, usage_7d}], unregistered_in_file, unknown_asked, sources, file_error}`，时间 epoch 毫秒。`usage_7d` 是近 7 天从 `usage` 表算的 `{calls, failed, cut}`——**接入后 `calls` 为 0 就说明那个调用点没接上或这周没触发**；`unknown_asked` 抓调用点把名字写错；`unregistered_in_file` 抓配置里把名字写错。

## 4. 配置文件与热更新

- 文件：`core/src/pam/prompts/policies/llm_kinds.toml`（包内默认，每个 kind 一节、写出现状默认，`model = ""`）；运行时覆盖 `<data_dir>/design/policies/llm_kinds.toml`（主服务器 上 `~/.pam/design/policies/`），**只写要改的键**，按键深合并。读法走已有的 `design.policy("llm_kinds")`（`design.py:199`），按 `(mtime_ns, size)` 复查，所以**改文件下一次 `kind_cfg` 就是新值，不用重启**；`kind_cfg` 的结果按 policy 对象缓存，文件不变就不重算。
- 写法（节名带引号，因为 kind 名里有点）：

```toml
[kinds."proactive.judge"]
model = "claude-opus-5.5"
params = { temperature = 0.2, max_tokens = 800, timeout_s = 90 }
allowed_tools = []
output = { mode = "schema", schema_name = "JUDGE" }
retry = { max = 1, backoff_s = 2 }                      # 形状重问
call_retry = { max = 1, backoff_s = 2, on = ["timeout", "rate"] }   # 整次调用重试
```

- 坏文件怎么办：覆盖文件语法错 → 整份忽略（`design` 的既有规矩），用包内默认；**单个字段**值不合法（温度 9、`mode = "xml"`、`allowed_tools = "x"`）→ 只忽略那个字段并记一次警告，同一 kind 的别的字段照常生效；包内文件读不了 → 回退到代码里登记的默认。
- `role`、`note` 在配置文件里写了也忽略：role 决定档位和朋友算力能不能用，不开放给配置改。
- 一致性：`tests/test_llm_kinds.py::test_packaged_toml_matches_registered_defaults` 守着「包内 toml 解析出来的值 == 代码登记的默认」，谁改了一边没改另一边测试会红。
- 配置表登记：`prompts/REGISTRY.toml` 登记了 `llm_kinds.policy`（policy）与 `llm_kinds.design`（本文）；`docs/design/README.md` 的领域表加了 `llm_kinds` 一行。**没有新增环境变量**，所以 `config_table.json` 不动。

## 5. kind 清单（名字、现状 role、来源）

grep 方法（可重跑）：`rg -n 'wf\.model\(|\.chat\(|chat_json\(|run_turn\(' core/src/pam --glob '*.py'`，按用途归并。`role` 列是现状调用点传的值；「默认值」列只写代码里本来就有的常量，其余都是「沿用调用点」。

| kind | 现状 role | 来源（调用点） | 默认值（非空的） |
|---|---|---|---|
| `chat.main` | `chat` | 用户当面一轮（打字 / 语音 / 排队消息 / 重启续跑 / 点卡片按钮 / 旁聊 / 动态讨论 / 灵感里的当面一轮）：`agent.run_turn`；没带类别的回合按来源落类别（`llm_kinds.ORIGIN_KIND`，取不到用这一个） | – |
| `chat.handoff` | `chat` | 交回回合（派出去的事做完交回主聊天）：`agent.py` 交回（`origin=handoff`） | – |
| `chat.todo` | `chat` | 清单续跑：`agent.py`（`origin=todo`） | – |
| `chat.vet` | `subagent` | 回复核对：`vet.py` `check`（`kind_call.chat`） | T=0、max_tokens=1800、timeout=25、工具=无、output=json、`retry.max`=0 |
| `chat.subagent` | `subagent` | 子任务 / 工作流里 agent 回合：`subagents.py:315,349,354` | – |
| `chat.compaction` | `compaction` | 会话压成摘要：`agent.py:985` | – |
| `proactive.judge` | `proactive_writer` | 触发进来后判断要不要打扰他：`proactive_triggers.py:1325` | output=schema/JUDGE |
| `proactive.research` | `tasks` | 动手前只读核实（worker 会话）：`proactive_work.py:747-768` | – |
| `proactive.offer` | `proactive_writer` | 写提议文字与按钮文字：`proactive_work.py:718` | output=schema/offer |
| `proactive.card_gen` | `proactive_writer` | 生成要给他看的内容 / 卡片：`proactive_work.py:814` | output=schema/MAKE |
| `proactive.act` | `tasks` | 系统自己做的那份工作（worker 会话）：`proactive_work.py:913-922,885` | – |
| `proactive.exit` | `proactive_judge` | 出卡之后的收口：他说的话指哪张卡：`proactive_exits.py:806` | output=schema/side_card |
| `proactive.delivery` | `chat` | 主动投递回合：主 agent 用自己的口吻写进主聊天，或判断没什么可说：`proactive_deliver.py:408`（缓冲回合） | – |
| `option.supply` | `subagent` | 回复没带选项时补选项：`option_agent.py` `propose`（`kind_call.chat`） | T=0.1、max_tokens=300、timeout=20、工具=无、output=json（整次不重试 = `call_retry.max` 默认 0） |
| `approval.options` | `subagent` | 审批卡选项文字：选项由代码按结构定，文字与普通选项卡走同一个出选项入口：`option_agent.py` `ask_model` / `label_approval`（`kind_call.chat`） | T=0.1、max_tokens=1200（关得掉思考的来源出文字只要几十 token，关不掉的要给思考留余量）、timeout=12、工具=无、output=json（不重试；失败 / 超时不下发 label） |
| `phone.operator` | `subagent` | 手机端规划循环经 Core 调模型（`llm_proxy.py:143`）；操作器回复不合规退回重问（`phone_knowledge.py:294`） | – |
| `phone.vision` | `subagent` | 截图模式看整屏决定下一步：`phone_vision.py:707` | T=0.1、max_tokens=2048 |
| `phone.vision_look` | `subagent` | 描述一张图 / 一屏：`phone_vision.py:232`、`vision_route.py:195` | T=0.1、max_tokens=1500 |
| `phone.pay_facts` | `subagent` | 读这一屏的页面类型 / 金额 / 商家：`phone_pay.py:280` | T=0.1、max_tokens=900、timeout=30、工具=无、output=json |
| `phone.tap_effect` | `subagent` | 操作器报 outbound 的点按，Core 再核一次点下去会发生什么（纯选择才免卡）：`phone_risk.py recheck_outbound` | T=0、max_tokens=512、timeout=12、工具=无、output=json |
| `phone.verify` | `subagent` | 手机任务做完核实结果：`phone_knowledge.py:441` | 工具=无、output=json |
| `phone.app_notes` | `subagent` | 把学到的 App 用法起草成笔记：`app_knowledge.py:798` | max_tokens=1200 |
| `browser.agent` | `subagent` | 浏览器任务里一步一调：`browser/agent.py` | – |
| `annual_report.semantics` | `subagent` | 年度报告的项目命名 / 最忙日 / 凌晨那句（v4.2 §4）：`annual_report/rpc.py`（宿主内 `kind_call`，独立模式落 `annual_report/llm.py`） | T=0.2、max_tokens=2048、timeout=45、`thinking=off`、`apply_params` |
| `annual_report.themes` | `subagent` | 年度报告的年度主题与高频 Prompt（v4.2 §4）：`annual_report/rpc.py` | T=0.4、max_tokens=2048、timeout=45、`thinking=off`、`apply_params` |
| `annual_report.angles` | `subagent` | 年度报告第 5 屏的皮肤 / 专属称号 / 三条洞察（v4.2 §4）：`annual_report/rpc.py` | T=0.7、max_tokens=2048、timeout=45、`thinking=off`、`apply_params` |
| `browser.wrapup` | `subagent` | 浏览器步数用完后的收尾（只给 `browser.report`）：`browser/agent.py` | – |
| `memory.digest` | `memory_writer` | 整理记忆：提取、对账、修复、画像、冷启动提取、任务做完摘要：`memory.py:1417,1430,1759,1771`、`memory_portrait.py:262`、`coldstart.py:180`、`task_done.py:88` | output=schema |
| `memory.judge` | `memory_judge` | 记忆核对与复核：`memory.py:1493,1784,1791`、`memory_review.py:323` | output=schema |
| `memory.flush` | `flush` | 压缩前把没记下的写进记忆：`memory.py:907` | output=schema |
| `memory.forget_judge` | `memory_judge` | 删消息时判断连带忘掉什么：`cascade.py:189` | T=0.1、max_tokens=800、工具=无、output=json |
| `ingest.summarize` / `ingest.image` | `memory_writer` | 摄入摘要 / 读图：`ingest/summarize.py:376`、`ingest/images.py:440` | output=schema |
| `feed.write` / `feed.judge` | `feed_writer` / `feed_judge` | 动态：`feed.py`、`feed_gen.py`、`feed_stream.py` | output=schema |
| `ideas.write` / `ideas.judge` | `ideas_writer` / `ideas_judge` | 点子：`ideas.py:671-796` | output=schema |
| `relationships.write` / `.judge` | `relationships_writer` / `relationships_judge` | 人物关系：`relationships.py` | output=schema |
| `alignment.write` / `.judge` | `alignment_writer` / `alignment_judge` | 夜间复盘、安静时刻：`alignment.py`、`quiet_moment.py:149` | output=schema |
| `studying.write` / `.judge` | `studying_writer` / `studying_judge` | 夜间学习：`studying.py` | output=schema |
| `skills.write` / `.judge` | `skills_writer` / `skills_judge` | Skill 审计：`skill_audit.py` | output=schema |
| `diary.write` | `diary_writer` | 日记：`diary.py:90` | T=0.7 |
| `goal.bookkeeping` | `goals` | 目标记账：`goals_bookkeeping.py:143,182,259` | output=schema |
| `goal.round` | `tasks` | 目标 loop 一圈：`loops.py:1056` | – |
| `goal.history` / `goal.last_step` / `goal.grouping` | `tasks` | `chat_json`：`history_loop.py:309`、`last_step.py:396`、`work_graph.py:654` | output=json |
| `idea.execute` | `chat` | 点「就这么办」执行点子：`ideas.py` `do` → `user_input.run`，来源 `idea` 经 `ORIGIN_KIND` 落到这里 | – |
| `task.schedule` | `tasks` | 定时任务一次运行、事件钩子：`tasks.py:902,974,1071`、`tools/hooks/__init__.py`（原 `hooks.py:237`） | – |
| `proactive.exit_turn` | `chat` | 他点了「好，去办」后排的那一轮：`proactive_exits.py` `_run_do` | – |
| `comm.reply` | `chat` | 会话之间互发消息后对方会话的那一轮：`comm.py` pump（暂缓单元不改文件，来源 `comm` 经 `ORIGIN_KIND` 落到这里） | – |
| `hybrid.turn` | `chat` | 桌面混合执行：桌面中断恢复 / 桌面交回：`hybrid/__init__.py` | – |
| `workflow.done` | `chat` | 工作流做完交回主聊天：`workflows/__init__.py` | – |
| `workflow.agent_step` | `subagent` | 工作流 agent 步骤的回合：`workflows/__init__.py` `run_step` | – |
| `workflow.structure` | `subagent` | 工作流 agent 交回的文字整理成结构化结果：`workflows/__init__.py` `_structured`（`kind_call.chat`） | output=schema |
| `source.test` | `test` | 设置 › 模型「测试」的普通回复 / 工具 / json_schema / 看图四项，分享来源的测试也用它：`model_sources.py` | max_tokens=400 |
| `source.probe` | `chat` | 模型来源探活（17+25）：`llm.py` `probe`（`kind_call.chat`） | max_tokens=400 |
| `engine.probe` | `test` | 引擎自检直连引擎的流式请求：`engine_probe.py` | – |
| `share.forward` | `share` | 替朋友转发的一次模型调用：`compute_share/forward.py`。**只读（`locked`）**：只登记用于记账，覆盖文件里写了参数也不生效；`llm.kinds.list` 带 `locked` 标记 | – |

**全仓守卫**：`tests/test_llm_kinds_wire.py`——回合（`run_turn` / `run_step`）、管线（`wf.model`）、`chat_json`、直接调用都必须带类别（回合允许靠来源落类别的名单写在测试里）；每个字面量类别都登记过、每个登记的类别至少有一个引用（`ORIGIN_KIND` 的值也算）；删调用点的包必须同时删类别的登记、toml、本表和测试名单。

**归并的取舍**：管线类（feed / ideas / relationships / alignment / studying / skills / memory）按**角色的写手 / 核对两种**归并，而不是一步一个 kind——它们现在的区别只有 role，步骤之间的差别在 prompt 和 schema 里，不在模型配置里；真有某一步要单独调（比如 `memory.digest` 里的 `portrait`），**新增一个 kind**（如 `memory.portrait`）并让那一处改取它即可，不用改接口。

## 6. 接入步骤（给调用点的任务员）

1. 在调用点取一次：`cfg = kind_cfg(app, "<域.用途>")`（用到的地方现取，**别在 `__init__` 里存下来**，否则热更新不生效）。
2. 把现状的 `role=` 换成 `role=cfg.role or "<原来的>"`；`model` / `temperature` / `max_tokens` 用 `**cfg.chat_kwargs()` 展开（空的不传，原值照旧）。注意：调用点本来自己传了 `temperature=0.1` 的，**去掉自己的写死值**，由默认值提供（默认值已和现状一致），否则配置改了也不生效。
3. `params.timeout_s` 非空时用它包 `asyncio.wait_for`；`allowed_tools` 不是 `None` 时用它收窄工具；`output.mode` 决定是否带 `response_format` / schema（`schema_name` 用来选调用点自己的 schema）；整次调用重试按 `call_retry`（`kind_call.attempts`）、形状重问按 `retry`（`llm_json` / 管线），没配置就保留调用点原来的做法。
4. 接完后调 `llm.kinds.list`，确认这个 kind 的 `usage_7d.calls > 0`、`unknown_asked` 里没有拼错的名字。
5. 管线步骤（`wf.model`）有一个特殊点：默认模型**不要**显式传 `model=`（见 S5：传了会绕过后台的来源排序）——`cfg.model` 为空时就不传，非空才传。`Workflow._model` 里的 `primary = cfg.model_for(role)` 是接入的地方，建议在那里统一取 `kind_cfg`，而不是改每个 `wf.model` 调用。

### 6.1 「从模型文字里取 JSON、解析失败重问」收成一套（`core/src/pam/model/llm_json.py`，W4）

- 取 JSON：`llm_json.extract(text, want="any"|"object", repair=False)`，取不到返回 `None`（不抛错）。原来 5 套（`llm.extract_json`、`pipeline.parse_result`、`phone_vision.first_object` / `parse_action`、`phone_knowledge._first_object`）的容忍度取并集：代码围栏、前后带话、`<think>`、第一个配平的对象 / 数组、字符串里的 `}` 与转义、尾逗号、单引号、`True/False/None`、字符串里直接换行、第一个括号到最后一个括号、`repair=True` 补被截断的回复。
- 重问：`llm_json.parse_with_retry(call, schema, retry, default=…)`（回调形式）和 `llm_json.Retrier`（循环里一步一步问的形式，pipeline 研究轮用）。规则读 `KindCfg.retry`：`max` = 带着错误再问几次、`feedback` = 带不带上一次的输出和错误、`switch_model` = 修完还不行换不换回退模型从头来一遍、`backoff_s` = 每次重问前的退避。调用本身抛错不在这里处理（一律往外抛，整次重试归 `kind_call.attempts` / `call_retry`）。没配置的字段用调用点传的 `default`（= 各处现状：`chat_json` 重问 1 次；pipeline 修 1 次 + 换回退模型 1 次；`workflows._structured` 修 1 次；`phone_knowledge._reask` 退回 1 次）。
- 接入点：`LLMClient.chat_json(..., kind=None)`（给了 kind 就读它的 retry；只做形状重问，不做整次重试）、`Workflow._model(..., retry=None)`、`workflows._structured`、`phone_knowledge._reask`（读 kind `phone.operator`）。
- 旧入口 `llm.extract_json`、`phone_vision.first_object` / `_loads`、`phone_knowledge._first_object` 是转调这里的薄封装，标了【待删】，调用点逐步迁。`pipeline.parse_result` / `phone_vision.parse_action` 还做 schema 信封 / 手机动作字段的整理，保留，只是「抠 JSON」这一步改成调 `extract`。

## 7. 通用批接入（W3：非主动、非手机）

分支 `claude/wire-kinds-general`。**行为不变**：每个 kind 的默认值 = 原来写死的常量，旧常量搬进了 `llm_kinds.py` 的登记（和包内 toml）；全空 = 沿用调用点。

**怎么接的**
- `pam/model/kind_call.py`（新）：`kind_call.chat(llm, cfg, messages, role=…, **其余)` = 按 kind 配置调一次 `llm.chat`——role 用登记的，`model / temperature / max_tokens` 非空才传，`params.timeout_s` 非空才包超时（超时抛 `LLMError(kind="timeout")`），`call_retry.max / on / backoff_s` 管整次调用重试（默认 0 = 不重试；`auth` / `quota` / `context` / `paid_fallback_needs_ok` 永不重试）。调用点显式指定的 `model`（自己按能力挑的）比 kind 的 `model` 优先（§2 的优先级）。
- `wf.model(..., llm_kind="域.用途")`（`pipeline.py`）：58 个管线调用点共用这一处。`_model` 里现取一次配置：`model` 非空 = 这一步固定用它；`params.temperature` 管首次、`max_tokens` 进每次请求、`timeout_s` 给每次模型请求包超时；`retry`（`max` = 同一个模型带错误重问几次，`switch_model` = 重问用完还不行是否换回退模型再来一遍，`backoff_s` = 同一个模型带错误重问前等多久，换回退模型前不睡；空 = 现状，`max=0` = 都不做）；`allowed_tools` 只收窄本步研究工具（取交集）。管线的重做因「形状不对」而起，只读 `retry`，不读 `call_retry`。不给 `llm_kind` = 原样。
- 守卫：`tests/test_llm_kinds_wire.py` 用 AST 扫全包，除 `proactive*.py` / `phone_*.py` 外不许有不带 `llm_kind` 的 `wf.model`，且调用点的 `role` 必须等于 kind 登记的 `role`。

**新登记的 kind（5 个，当时共 55 个，现数见 §0 标记行）**：`memory.consolidate`（对账 / 修复）、`memory.portrait`、`memory.embed`、`source.test`（`max_tokens=400`）、`engine.probe`。`memory.digest` 的说明收窄为「提取 / 冷启动 / 任务做完」。

**接入清单**

| kind | 调用点 | 旧常量去了哪 |
|---|---|---|
| `memory.digest` / `.consolidate` / `.judge` / `.flush` / `.portrait` | `memory.py` extract、extract_import、reconcile、repair、verify_claims、review、preservation_review、flush；`memory_review.py`；`memory_portrait.py`；`coldstart.py`；`task_done.py` | 本来就没写死参数，`llm_kind` 只是把它们挂进配置层 |
| `memory.forget_judge` | `cascade.py` | `temperature=0.1, max_tokens=800` → 登记默认值 |
| `memory.embed` | `memory.py _embed` | 直连 `/embeddings` 改过模型门；`model` 空 = 原 `dedup.embed_model` |
| `chat.compaction` | `agent.py` 会话压缩（唯一碰 agent.py 的一处） | timeout_s 120（整步另有 context.toml compaction.timeout_s 240） |
| `ingest.summarize` / `ingest.image` | `ingest/summarize.py`、`ingest/images.py`（ingest 里没有别的调模型处：没有转写调用） | 无 |
| `feed.write` / `feed.judge`、`ideas.*`、`relationships.*`、`alignment.*`、`studying.*`、`skills.*`、`goal.bookkeeping` | 各自文件的 `wf.model` | 无 |
| `diary.write` | `diary.py` | `temperature=0.7` → 登记默认值 |
| `phone.app_notes` | `app_knowledge.py` 草稿 | `max_tokens=1200` → 登记默认值 |
| `phone.vision_look` | `vision_route.py` 转述图片 | `temperature=0.1` / `max_tokens`（原借 `phone_vision.LOOK_MAX_TOKENS`）→ 登记默认值；`model` 非空 = 只用它转述（仍要它看得了图） |
| `source.test` | `model_sources.py test` | `max_tokens=400` → 登记默认值；`timeout_s` 非空代替测试总超时 |
| `engine.probe` | `engine_probe.py` 直连流 | 流的超时 `等 tool call 的时间 + 15 s` 仍是默认；`timeout_s` 非空代替它。探测请求的 token 数是测试设计，不开放 |

**三处绕过模型门，改走模型门**
- `memory.py` embeddings：`app.llm.gate.run(prov, post, role=memory_writer)`——占后端名额、后台档让用户当面的话；请求本身不变，失败仍退回字符相似度。
- `model_sources.py` 自建 `LLMClient`：`client.gate = app.llm.gate`（共用主门），请求包在 `model_gate.level(DELEGATED)` 里（用户在设置里点的，不当后台）。临时后端名仍叫 `test`，测完把它的 lane 摘掉，退避 / 降档记录不留给下一次。
- `engine_probe.py` 直连：`Probe.gate_run` 把那条流式请求包进 `gate.run(prov, …, prio=DELEGATED)`；请求内容、断开时机一字不改（它测的就是「客户端断开后引擎停不停」，不能换成 `llm.chat`）。

**没接的**：`model_sources.py:1266` 的单模型快测（`max_tokens=200`，不在本批范围，已经过主门）；`llm.py` 的 `probe`（`max_tokens=400`，同样不在范围）。

## 8. 主动 / 卡片 / 任务批接入（W5）

分支 `claude/wire-kinds-proactive`。**行为不变**：空配置时每个调用点传给模型的 role / 参数与接入前一致；这一批没有写死的参数常量，所以默认值都是「沿用调用点」。

**回合也能按 kind 配置了**：`Agent.run_turn(..., llm_kind="域.用途")`（新参数，没给 = 原样）。给了就在回合的每一步调模型前现取 `kind_cfg`（热更新）：`model`（优先级：工作流步骤 / Bot 指定的模型 ＞ kind 的 model ＞ role 默认）、`temperature` / `max_tokens` 随请求传、`timeout_s` 包每一次模型请求（到点这一轮按出错收尾）、`allowed_tools` 按工具（组）收窄这一步下发的工具（写 `file.read` 就留下 `file`；`groups` / `tool_search` 是加载入口，总留着）、`call_retry.max / backoff_s / on` 整次调用重试——**流式回合已经往外吐了字就不重试**（`kind_call.attempts(..., can_retry=)`，不重放）；后台回合（`background`）先攒后放，可以重试。`subagents.run_step` 加了同名透传参数。

**新登记的 kind（3 个，当时共 58 个，现数见 §0 标记行）**：`proactive.work_research`（role `subagent`：工作单的 researcher 子 agent 研究步骤）、`proactive.research_batch`（role `proactive_writer`：旧批量管线的研究步骤——原先的说明把它并进 `proactive.research`，但 role 不同，并进去会改变现状 role）、`proactive.delivery`（role `chat`：主动投递回合）。`proactive.research` 收窄为「offer 前的只读核实」（`proactive_work._check`）。

| kind | 调用点 |
|---|---|
| `proactive.judge` | `proactive_triggers.py` 触发判断 `wf.model("judge")` |
| `proactive.exit` | `proactive_exits.py` 旁聊说的话指哪张卡 `wf.model("side_card")` |
| `proactive.offer` / `proactive.card_gen` | `proactive_work.py` offer / make |
| `proactive.work_research` | `proactive_work.py _research` → `subagents.run_step` → `run_turn` |
| `proactive.research` / `proactive.act` | `proactive_work.py _worker_turn`（`_check` 传 `proactive.research`，`_act` 默认 `proactive.act`） |
| `proactive.delivery` | `proactive_deliver.py` 的 `run_turn` |
| `task.schedule` | `tasks.py` 三处 `run_turn`（定时任务一轮 / 手机交回后接着做 / 批准后接着做）、`tools/hooks/__init__.py` 事件钩子 |

**没接的**：`proactive_exits.py` 点卡片按钮发起的那一轮是用户当面的话（`chat.main`，归聊天那一批，不是主动这条线）；`sentinel.py`等没有直接调模型的地方。守卫：`tests/test_llm_kinds_wire.py`（AST 扫 `proactive*.py` 的 10 个 `wf.model` 与 6 个 `run_turn`，role 必须等于登记的）。

## 9. 手机 / 云浏览器 / 看屏批接入（W4）

分支 `claude/wire-kinds-phone`。**行为不变**：旧写死值都在登记默认值里（`phone.vision` T0.1/2048、`phone.vision_look` T0.1/1500、`phone.pay_facts` T0.1/900/30s），空配置时请求和之前一字不差。

**怎么接的**：共用 `phone_vision.py` 里的三个小函数，不另起机制——`kind_models`（逐个试的调用点：kind 的 `model` 非空就排第一、原来的看图链排后面当回落）、`pinned_model`（只调一次的调用点）、`kind_chat`（= `kind_call.chat`，模型由调用点已挑好，kind 的 `model` 不再往里塞）。

**读图步骤的模型选择**：保留原来的「能收图」判断（`phone_vision.status` / `capable`）。kind 配的 `model` 在带图的步骤里必须 `capable`（设置里的识图开关、tools.toml 标注、来源 `/models` 报的）；看不了图就**不用它、回落到原来的选法、记一条 warning**。没带图（只有文字）的步骤，配的模型照用。

| kind | 调用点 | 说明 |
|---|---|---|
| `phone.vision` | `phone_vision.py` `phone.vision.step` | model / T / max_tokens / 超时 / 重试；配的模型排在免费看图链之前 |
| `phone.vision_look` | `phone_vision.py look`（`vision_route.py` 转述在 W3 已接） | 同上 |
| `phone.pay_facts` | `phone_pay.py _model_read` | kind 没改过超时（=30 秒默认）时，旧的 `approvals.toml phone_pay.read_timeout_s` 仍管用；kind 改了就以 kind 为准 |
| `phone.verify` | `phone_knowledge.py verify` | 登记里没写温度 / 长度，沿用调用点的 0.1 和 `phone_vision.MAX_TOKENS`，kind 配了才覆盖 |
| `phone.operator` | `llm_proxy.py`（手机经 `llm.proxy`）、`phone_knowledge.py _reask`（退回重问） | 手机给的 `max_tokens` 默认照用，kind 配了才覆盖；`call_retry.max` 在 `llm.proxy` 走 `kind_call`，退回重问处读 `retry.max` 由 `llm_json` 管（两个数互不影响，不叠两层） |
| `browser.agent` | `browser/agent.py Loop.run`（规划者和各专家共用） | `allowed_tools` 收窄这一步给模型的工具，`browser.report` 始终保留（去掉就结束不了） |
| `browser.wrapup`（新登记） | `browser/agent.py` 步数用完的收尾 | 工具固定只有 `browser.report`，不受 `allowed_tools` 影响 |

**没接的**：`phone_use.py` / `phone_card.py` / `phone_risk.py` / `first_screen.py` / `browser/runtime.py` 等没有直接调模型的代码（只是读写结果）；手机端自己发的规划请求没有单独 kind，走 `phone.operator`。守卫：`tests/test_llm_kinds_wire.py` 用 AST 扫这条线，除 `phone_vision.kind_chat` 外不许有直调 `app.llm.chat`。

**旧主动管线下线（M34）**：`proactive.py` 整个删除，同时删 6 个类别：`proactive.sweep` / `.classify` / `.compose` / `.commitment_scan` / `.heartbeat` / `.research_batch`（登记、`llm_kinds.toml`、本文清单一起删），当时共 64 个（现数见 §0 标记行）。`proactive.delivery` 的调用点搬到 `proactive_deliver.py`，保留。
