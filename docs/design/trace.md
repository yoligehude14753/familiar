# 思考过程与步骤（trace）

目标：在客户端显示思考过程，并在模型配置里提供思考模式和识图开关。思考模式默认开启。

这一块只做 Core 和接口，界面另做。接口写在 `proto/CONTRACT.md`「思考过程与步骤」与 `models.prefs.set`。

## 三件事

1. **思考流**：模型流式返回的 `reasoning_content` / `reasoning`（以及正文里的 `<think>…</think>`）逐块推给端（`delta.reasoning`），一段结束推 `delta.reasoning_done`，带开始和结束时刻。思考按步存进助手消息的 `meta.reasoning`，`chat.history` 取回，所以重连和回看都还在。
2. **步骤看得见**：工具开始和结束事件早就在回合进行中推了，这次补上 `label`。它是按工具种类和参数由代码生成的一行人话，不调模型。另加一个回合级的 `turn.status`，表示这一轮此刻是在思考、写回复、跑某一步，还是等确认。
3. **两个开关**：设置 › 模型里每个来源有「思考模式」（默认开）和「识图」（手动定，或跟自动判断）。两个开关都存在 `models.sources` 的 `prefs` 里，没有另起一套配置。

## 模块

| 文件 | 做什么 |
|---|---|
| `pam/model/thinking.py` | 开关怎么落到请求体：按 `policies/trace.toml [[thinking.rule]]`（第一条命中的生效）给出 on / off / echo；`patch()` 在 `LLMClient` 每次尝试时算好、深合并进请求体。`ThinkStreamFilter` / `split_think` 将正文里的 `<think>` 分流，改写自 nanoMuse（GPL-3.0-or-later，见 [第三方声明](../../THIRD_PARTY_NOTICES.md)）。 |
| `pam/model/llm.py` | `chat(on_reasoning=)`：每块思考回调一次，一段结束（开始写正文、调工具、请求结束或失败换路）回调一次 `None`。思考块也算「有回应」，会重置首字超时，所以想得久不会被当成连接卡死。思考不算「已经流出正文」，失败照样可以换路，换路后端上会多看到一段思考。`LLMResult.reasoning` 是这次的全部思考。 |
| `pam/model/reasoning.py` | `StepThinking`：每一步一个，推 `delta.reasoning`（和正文同一套 `SecretCoalescer` / `DeltaCoalescer`：同 seq、同会话归属、同遮盖、静音会话不推），结束时遮盖并截长，再存成块。 |
| `pam/base/steplabel.py` | 一行摘要：模板在 `policies/trace.toml [steps]`，先按显示名（`file.read`）找，再按组名，最后用默认模板配人话名。 |
| `pam/turn/agent.py` | 每步建一个 `StepThinking`，交给 `llm.chat`，结果存进这一步第一段助手消息的 `meta.reasoning`。被停下或出错时由 `_close_partial` 存进半截消息，一个字没写也留一条空正文的。`turn_phase()` 只在变化时发 `turn.status`，`agent.status.turn` 带同样内容。 |
| `pam/entry/rpc.py` `chat_history` | 思考和工具一样并到下一条有正文的回复上（`reasoning:[…]`，每块带 `step`），`tools[]` 带 `label`、`step`。回合进行中，正在想的那段也返回（`ended_at:null`，带 `seq`）。 |
| `pam/model/model_sources.py` | `models.prefs.set`；`models.list` 每行带 `thinking:{on, available, always?}`、`vision:{on, auto, manual}`；`sync()` 把开关写进 `cfg.thinking_pref` / `cfg.vision_pref`。 |
| `pam/model/vision_route.py`、`phone_vision.py` | 识图：手动值优先，其次 tools.toml 覆盖、用过一次记住的、测试结果，最后是来源自报。 |

## 取舍

- **开关管哪些调用**：只管用户在等的 chat / subagent / tasks（`thinking.roles`），而且不管带结构化输出的调用。记忆整理、动态这些后台管线照来源原来的设置，比如本地 Qwen 测出的 `enable_thinking=false`，免得后台调用全都变慢、变贵。
- **一步一个动作的调用不跟开关**：手机操作器和浏览器 agent（含登录、结账、过验证三个专家）每一步只出一个动作，用的也是 `subagent` 角色。跟着开关想的话每一步多一段思考，一件事二十来步，等的时间成倍。这些调用带 `llm.chat(think=False)`，照模型原来的设置发。取值在 `policies/trace.toml` 的 `thinking.phone_steps` / `thinking.browser_steps`，默认 false（不跟），改成 true 就跟开关走。浏览器这一处是照手机的机制改的：改之前线上的浏览器任务都发生在开关上线之前，没有开着开关跑的实测。
- **思考不进下一轮**：入库只在 meta 里，`to_openai` 不读它。唯一例外是 DeepSeek 一类的服务商（规则里 `echo=true`）：同一轮的工具往来里，不把上一步的思考交回会报错。所以 agent 只给本轮带工具调用的那几步挂私有的 `_reasoning`，`llm` 对要交回的服务商改名成 `reasoning_content`，对别家直接去掉。
- **默认开的代价**：开着思考时，端上先收到 `delta.reasoning`，正文第一个字要等模型想完才出来。假后端观察到的顺序是：`turn.status(thinking)` → `delta.reasoning` × N → `delta.reasoning_done` → `turn.status(writing)` → `delta.text_append`。
- **供应商目录**：TOML 规则参考 nanoMuse 的 `ThinkingRuleResolver` / `ThinkingWireFormat`（GPL-3.0-or-later，见 [第三方声明](../../THIRD_PARTY_NOTICES.md)）。来源测试时探到的关法（`model_options` 里的 `enable_thinking`）优先于目录。没有 `off` 的规则（o 系列、deepseek-reasoner、kimi thinking）表示关不掉，开关显示为不可用；`off = {}`（OpenRouter）表示关掉时什么都不发。
- **存多少**：每段最多 `reasoning.max_chars`（默认 2 万字），超出的留头尾。推给端时不截。

## 测试

`core/tests/test_trace.py`：用假模型流出思考，验证以下几点：

- 思考先于正文实时推出，结束事件带时刻。
- 推出的和入库的都遮过 key。
- `chat.history` 能取回思考，回合进行中也能取到快照，被停下的照样保留。
- 下一轮发给模型的消息里没有思考。
- 同一轮里只对 DeepSeek 交回思考。
- 开关关掉时请求体带这家的关法（DeepSeek / OpenAI gpt-5 / gpt-5.x / Anthropic / DashScope / Qwen chat template）。
- 识图手动开关盖过自动判断。
- 一行摘要和 `turn.status` 的顺序正确。
