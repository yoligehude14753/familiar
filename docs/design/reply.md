# reply：回复的写法、格式、分气泡、语言、语音回复

完整规格（来源、现状问题、验收例子、未知项）在 内部规格文档（未随仓库发布），规则编号 `RS-xx` 与它一致。

## 它干什么
- 写作风格：像人在聊天里回消息；深度看内容不看长度；语气和长短跟着用户；压力、难过、健康、感情、自信这类话题先说一句接得住的人话再讲事实；不用破折号；签名 emoji 不当落款；给他看的回复怎么写只在这一块讲一遍：讲结果不讲过程，工具名、文件名、内部 id、清单、任务理解、相处总结不对他提（说“我记住了”），工具返回的原文、搜索结果、子 agent 报告、日志这些后台材料不整段贴，挑结论和最要紧的几条，长的做成卡片或文件；报错用平常话、只引最要紧的那一行（`runtime/loop_stop`、`loop_warn` 同一口径）；他自己要去打开、去用的东西照实给（做在他电脑上的给完整路径，和 `shared/local_device` 一致）。默认长度也在这一块：几句话说完，闲聊和简单的问题一两句；按人调的句数上限是性格旋钮 verbosity（`docs/design/persona.md`）。跟他的语言不在这里重复，由本轮指令 output_language 管。
- 简短：只管最终回复，不限制工具调用和研究；先给答案；短是少讲几件事，不是压成碎片。
- 追问：只问能当场接过来做的事；用户在分享时聊他的事。
- 格式：不用标题，列表、加粗、斜体、代码块各有条件；链接用名字做标签、只发最要紧的、网址照原样；连接链接单独一行。
- 分气泡：一轮回复里用 `<message_break/>` 拆成几个气泡（下面“分条约定”）。
- 输出语言：直接回复跟用户的语言；没得跟时用实例语言版本。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| reply.style | prompt_block | prompts/blocks/shared/writing_style.md | 写作风格（RS-01..06、RS-09..11、RS-13、RS-14） |
| reply.brevity | prompt_block | prompts/blocks/shared/writing_style_brevity.md | 简短、先给答案、不碎片（RS-07、RS-08、RS-16） |
| reply.follow_ups | prompt_block | prompts/blocks/shared/writing_style_follow_ups.md | 追问（RS-17） |
| reply.formatting | prompt_block | prompts/blocks/shared/formatting.md | 格式与链接（RS-18、RS-24..26） |
| reply.message_breaks | prompt_block | prompts/blocks/shared/message_breaks.md | 分气泡时机、快任务不先说“稍等”（RS-12、RS-21） |
| reply.output_language | prompt_block | prompts/blocks/turn_directives/output_language.md | 本轮指令：输出语言（RS-15） |
| reply.output_language_en | prompt_block | prompts/blocks/turn_directives/output_language_en.md | 英文实例 user_chat / side_chat 的语言指令（RS-15） |
| reply.output_language_system | prompt_block | prompts/blocks/turn_directives/output_language_system.md | 输入不是用户的话时（定时任务、主动投递、子 agent、管线步骤、todo 续跑、点子执行）固定用实例语言（RS-15） |
| reply.output_language_en_phrasing | prompt_block | prompts/blocks/turn_directives/output_language_en_phrasing.md | 英文实例：中文示范句的英文说法（RS-15） |
| reply.long_task_ack_react / _text / _detached | prompt_block | prompts/blocks/shared/long_task_ack_*.md | message_breaks 里长任务怎么说收到；没人等回话的回合不说（RS-21） |
| reply.offer_options | prompt_block | prompts/blocks/user_chat/offer_options.md | 一键选项（文本由 B:tools-subagent-prompts 提供） |
| reply.cut_continue | prompt_block | prompts/blocks/turn_directives/cut_continue.md | 回复报 stop 却停在半行时的续写指令（`llm.py`） |
| reply.policy | policy | prompts/policies/reply.toml | 参数，见下 |
| reply.design | doc | docs/design/reply.md | 本文件 |

代码：`reply.py`（拆分、清理）、`agent.py`（`build_system` 的本轮指令、`_loop` 流式拆分与按段入库、`post_agent_message`、`to_openai` 拼回）、`presentations.py`（`bind(always=)`）。

## 块序（prompts/__init__.py LAYOUTS）
- user_chat、side_chat、proactive_delivery：`写作风格 → 简短 → 追问 → 格式 → 分成几条`，前面是安全，后面是 soul 或投递回合的 handoff。
- scheduler_worker：`写作风格 → 简短 → 格式 → 分成几条 → 这次运行怎么结束`。定时任务结果由 `tasks.py` 直接发回建任务的会话（归档 / 删除后发主聊天），所以 worker 也要守格式和分条；追问不加，worker 不该向用户提问（RS-22）。
- subagent、pipeline_step：不加。子 agent 报告给主助理，管线步骤有自己的输出格式。

## 本轮指令触发（agent.build_system）
| 指令 | 条件 |
|---|---|
| output_language | 用户自己写的这一句：块集是 user_chat / side_chat，且回合不是 Core 起的（origin 不在 `QUIET_ORIGINS`，也不是 `idea`） |
| output_language_en | 实例语言是 en，且同上（直接对话）。直接对话不追加 `locale.lang_instruction("en")`（里面那句 “Respond in English” 会和“跟着用户的语言”打架） |
| output_language_en_phrasing | 实例语言是 en，且块集是 user_chat / side_chat / scheduler_worker / proactive_delivery |
| output_language_system | 其余所有回合：scheduler_worker / proactive_delivery / subagent / pipeline_step，以及 user_chat / side_chat 里的 todo 续跑（隐藏输入是中文模板）、点子执行（隐藏输入是 `idea_execute.md`，中文）。输入不是他的话，不跟它的语言，一律用实例语言；英文实例另追加 `locale.lang_instruction("en")`，与本块同向，不冲突 |

## 分条约定（与 A:chat-messages E19 共用）
- 记号：`<message_break/>`，单独一行。照 参考产品 原文，不用自造的 `[[break]]`。`<message_break />`（多一个空格）也认。
- Core 拆分：`_loop` 流式时经 `reply.BreakStream` 识别（疑似前缀先扣住），遇到记号就给当前气泡发 `delta.message_done`、开新的 `message_id` 发 `delta.message_start`（带 `segment` 序号，`reply_to`、`step`、`origin` 相同）。这一步结束后按段入库，每段一条 assistant 消息，`meta.segment` 记序号；`tool_calls` 和情绪标签记在最后一段。
- 边界：fence 代码块里的记号不算；空段丢弃（流式时记号后面真有字才开下一个气泡，以记号收尾不会多一个空气泡）；段数超过 `max_segments` 时多余的并进最后一段；`message_breaks.enabled = false` 时不拆，记号换成空行。
- 不拆：子 agent、斜杠命令、后台管线。定时任务会话里原样保留记号，结果经 `post_agent_message` 进主聊天时用同一个 `split_breaks` 拆。
- 卡片：后面各段先认领自己正文里的卡；本轮自动挂上的文件卡和简报卡挂第一段后面，得到 参考产品 的“结果 → 卡 → 追问”；一键选项挂最后一段。`post_agent_message` 返回第一段的 id，定时任务的文件卡改挂到它后面；它没有本轮起点，只挂正文里写了 token 的卡，不兜底挂一键选项。`post_agent_message` 每段和对话回合一样过 `_enforce`（签名 emoji 冷却 + 破折号）。
- 给模型看的历史：`to_openai` 把同一步的几段用 `\n\n<message_break/>\n\n` 拼回一条。
- 回合返回值 `turn["text"]`、语音、通知预览用拼好的干净正文（段间空行）。
- 客户端：每段本来就是一条消息；第二段起 `delta.message_start` 顶层和 `chat.history` 的消息对象带 `segment`；web `stripTokens` 和 Android `Md` 渲染前把残留记号去掉（两种空格写法都认）。
- 流式时不再扣句（R5：原 `agent.ClaimHold` 和 `outputs.claim_hold` 已删）：BreakStream 切出的每段照常逐段流出，只有签名 emoji 扣留器会扣尾巴；遇到记号时 `seg_end` 先把它没扣的尾巴推进当前气泡再结束这一段。回复写好后若事实核对（chat.vet，见 tools.md）判说法和事实不一致，才用 `message_done.text` 全文替换已流出的正文。测试 `test_reply_style.py::test_break_stream_is_not_held_for_delivery_phrases`。
- 成组显示：两端不读 `segment`，按“同作者、相邻、间隔不超过 10 分钟”成组（web `Chat.tsx` 的 `joins`，Android `ChatLogic.Layout.joinPrev`），同一轮的几段自然落进一组，组内收角、只在组首开新组；每段是独立消息，长按复制、引用只针对本段。例外：`post_agent_message` 拆出的定时任务结果，第一段带 `job_id`（端上是 `task_id`），后面几段不带，端上按 `sameRun` 判不成同一次运行，会断成两组。要不要后面几段也带 `task_id`（同时只让第一段显示任务头）归 A:chat-messages / tasks-tracking 定。参考产品 组内样式细节未取证。
- 记号改名要同时改三处：`core/src/pam/turn/reply.py`（`MARK`、`BREAK_RE`、`_maybe_mark`）、`web/src/lib/format.ts`（`stripTokens`）、`android/.../ui/Markdown.kt`（`Md`）。所以它不进 policy。

## 参数（policies/reply.toml）
| 键 | 默认值 | 含义 | 改了会怎样 |
|---|---|---|---|
| message_breaks.enabled | true | 一轮回复按记号拆成几个气泡 | false：下一轮起一轮一个气泡，记号只删掉 |
| message_breaks.max_segments | 4 | 一步最多几段；提示词「格式」里写给模型的「最多几个气泡」填的也是它 | 小：多出的话并进最后一个气泡；1 等同不拆 |
| cut_continue.enabled | true | chat / subagent 角色的回复报 `finish_reason=stop`、没有工具调用、正文却停在半行（`cutoff.looks_cut`：结尾是 `=`、`:`、逗号、开括号，算式值是正确答案的前缀，代码块没闭合，只有列表序号）时，带上已写的正文续写，续写去掉和已写部分的重叠后接着推给端 | false：半截回复原样交出。续写失败或超时也交原文 |
| cut_continue.max_rounds | 1 | 最多续几次（续完仍停在半行且还有次数就再续） | 小：长列表更可能停在半截；每次多一次请求的首字延迟（备用服务器 Strata 每次约 0.3 s）；0 等同关 |

没放进来的：一轮回复的字数上限；语音句数上限（硬截断会截掉用户要的细节）；签名 emoji 的频率（归 persona 的 `signature_emoji.*`）。

## 与别的领域的分工
- 签名 emoji：写作规则在 `reply.style`（#23 的“不在开头结尾挂固定签名”和 #24 的“克制使用”合成一句）；冷却指令和兜底在 persona。
- SOUL 模板与 `reply.brevity` 都写过“先给答案、不客套”：规则归 reply，口吻归 SOUL（RS-23）。SOUL 模板“说话方式”第一条已收成“直接，不绕弯。”（en 同），先给答案的规则只在 `reply.brevity`；已有实例的 SOUL.md 是用户文件，不改。
- 文件怎么存、怎么挂卡在 `tools.outputs`；`reply.style` 只留“做好的东西同一条里交出去”。
- 长任务的“收到”：`message_breaks.md` 第 4 条用 `{{long_task_ack}}`。直接对话里表情回应开着（reactions.guide 拼入）时填 `long_task_ack_react`（点 {{ack_emoji}}，和 reactions.guide 同一做法），关着时填 `long_task_ack_text`（一句话说清接下了什么、大概多久）。定时任务、主动投递没人在等回话，填 `long_task_ack_detached`（不写开场，只写结果）；参考产品 的 task_acknowledgment 只用于直接对话。
- 语言：直接对话用 `output_language`（英文实例加 `output_language_en`）；定时任务、主动投递、子 agent、管线步骤，以及聊天里的 todo 续跑和点子执行，输入是系统模板或主助理写的任务说明，用 `output_language_system` 固定实例语言。英文实例另加 `output_language_en_phrasing`，给中文示范句的英文说法。
- 气泡渲染、记号残留清理之外的界面归 A:chat-messages。

## 来源
- grok bot：`COMMUNICATION_STYLE_SECTION`（先给答案、不压成碎片、两三个意思才分几次发）、`voice-call-harness`（语音纯文本、无屏幕不说“看屏幕”），闭源，改写。
- OpenClaw（MIT，Copyright 2026 OpenClaw Foundation）：`AGENTS.md` 第 93 行“发一条想清楚的回复，不发好几条碎片”改编进 `message_breaks.md` 的“一个答案不拆碎”。没有整段复用；条目登记在仓库根 `THIRD_PARTY_NOTICES.md`。
- 自定：用户语言与实例语言冲突时的取舍、段数上限、哪些回合不拆、语音的代码兜底。

## 怎么改
- 改措辞：在 `~/.pam/design/blocks/shared/<块>.md` 或 `~/.pam/design/blocks/turn_directives/<块>.md` 放同名文件，下一轮生效。
- 改参数：`~/.pam/design/policies/reply.toml` 只写要改的键，例如 `[message_breaks]\nenabled = false`，下一轮生效，不用重启。
- 加新块：放进 `prompts/blocks/`，在 REGISTRY.toml reply 段末尾追加，`LAYOUTS` 里放好位置，跑 `uv run pytest tests/test_design.py tests/test_reply_style.py`。
