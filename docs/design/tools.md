# tools：工具通用规则、审批、一键选项、浏览器任务、文件产出、卡片创建器

完整规格（来源核查、现状问题 Q1–Q19、拟稿逐条来源）在 内部规格文档（未随仓库发布）。对应反馈 F24（说“在你眼前”其实拿不到）、F25（卡片化）、F30、F31（关键设计单独拎出、随时能改）。

## 它干什么
- 审批：只有代表用户对外发送和付款会弹审批卡，读、搜、整理、起草直接做。卡就是确认，聊天里不再问一遍；付款逐笔，永远不吃常设授权。
- 一键选项：`pam.create_options` 每条消息最多一组，token 放在回复最后；选项写成用户的口吻，不加“算了”类选项。
- 浏览器：主 agent 只读网页用 `browser.search/open`，要操作网站用 `browser.browse` 派给浏览器 agent；浏览器 agent 以用户名义发帖、评论、报名、提交表单时用 `browser.submit`，先弹审批卡。
- 文件产出：给用户的文件进 `outputs/`，回复结束自动挂文件卡；子 agent 写的随交回自动挂卡；旧文件用 `artifact.publish` 挂卡；没卡就不能说“在你眼前”——这一条不再用正则拦句子，由回复发出前的事实核对（chat.vet，见下）对着“挂了哪些卡”的事实表判。
- 富卡片：agent 不直接输出卡片 JSON，调用创建器工具拿 `embed_token` 写进回复。

## 组成单元
| id | kind | 文件 | 作用 |
|---|---|---|---|
| tools.usage | prompt_block | prompts/blocks/shared/tools.md | 工具命名、事实只来自工具结果、工作区在云端、不用 exec 绕过审批（Q1、Q18） |
| tools.workspace | prompt_block | prompts/blocks/shared/workspace.md | 工作区路径约定（outputs/、artifacts/） |
| tools.outputs | prompt_block | prompts/blocks/shared/outputs.md | 文件产出规则（从 reply.formatting 末条拆出，Q2），五种会话都有 |
| tools.presentations | prompt_block | prompts/blocks/shared/presentations.md | 创建器清单与用法（从 offer_options 第二段拆出并补 browser.browse，Q4） |
| tools.approvals | prompt_block | prompts/blocks/shared/approvals.md | 审批（从 safety.rules 第 1–3 条迁出，Q11），主聊天、旁聊 |
| tools.approvals_detached | prompt_block | prompts/blocks/shared/approvals_detached.md | 没人在场时的审批（从 tasks.detached_rules 第 1 条迁出，Q12），定时 worker |
| tools.stop_report | prompt_block | prompts/blocks/shared/stop_report.md | 停止与被拒之后（MVP E13）：以停止汇报为准、草稿 / 待批 / 作废不说成办成、在途的说已发出无法撤回、拒绝或过期的本轮不换工具再试；主聊天、旁聊，紧跟 approvals |
| tools.browser_routing | prompt_block | prompts/blocks/shared/browser_routing.md | 主 agent 怎么派浏览器任务，主聊天、旁聊 |
| tools.browser_routing_detached | prompt_block | prompts/blocks/shared/browser_routing_detached.md | 定时 worker 的无人值守版：没人能接管、不问用户、登录和拍板写进结果 |
| tools.browser_worker / login / checkout | prompt_block | prompts/browser/{worker,login,checkout}.md | 浏览器 agent 与两个专家的系统提示（从代码迁出，Q9） |
| tools.browser_tool_descs | prompt_block | prompts/browser/tool_descs.md | 浏览器工具描述，`## <工具名>` 一节，代码按标题切分 |
| chat.vet | prompt_block | prompts/steps/chat_vet.md | 回复发出前的事实核对（kind=chat.vet）的提示，原 claim_guard / outcome_guard / local_verify 等隐藏提醒已删 |
| tools.policy | policy | prompts/policies/tools.toml | 参数，见下 |
| reply.offer_options | prompt_block | prompts/blocks/user_chat/offer_options.md | 归 reply 领域，文本由本模块提供（§5.2） |

块序：主聊天 `shared/tools → shared/outputs → … → shared/subagents → shared/browser_routing → … → user_chat/offer_options → shared/presentations → … → shared/approvals → shared/stop_report → shared/safety`；旁聊同；子 agent 在 `shared/tools` 后加 `shared/outputs`；定时 worker 加 `shared/outputs`、`shared/browser_routing_detached`（在 skills_connectors 后）、`shared/approvals_detached`（在 detached_rules 前）；投递回合加 `shared/outputs`、`shared/presentations`，不加审批块（投递回合拿不到会弹卡的工具）。`shared/presentations` 只列三种受众都拿得到的创建器；浏览器任务卡写在 `shared/browser_routing`。复用第三方文本的块文件头有 `<!-- 出处：… -->`，`design.text` 读取时剥掉。测试 `tests/test_tools_prompts.py` 校验这些顺序。

## 审批分类（代码不变量，不做成 policy）
| 类 | 工具 | 运行时 |
|---|---|---|
| 直接做 | mail 的读、整理、draft；calendar.*、contacts.*、date.*（只读换算）；message 的 draft；pam.*、todo.*、chat.read_messages、browser.search/open/browse/windows、cron.*、user_goal.*、feed.*、idea.*、artifact.*（含 publish；删除是软删）、widget.*、subagent.*；浏览器 agent 的 observe/act/tabs/download/cooldown、browser.login；device.invoke 非对外命令 | 不弹卡，留审计 |
| 对外发送 ask | message 的 send（email、sms）；mail 的 send / reply / forward；旧名 message.send（别名，不下发）；device.invoke 的 nodes.OUTWARD；browser.files upload；browser.submit | 弹卡；可在卡上改写正文；allow_session / allow_always 按 recipient / domain 收窄 |
| 付款 payment | checkout.submit；device.invoke 的 payment.pay / purchase | 逐笔弹卡；不看 grant、不吃 acceptance_rules、不生成常设授权 |

1. 付款逐笔（`sentinel.gate` / `decide`）。
2. policy 只能加严：`sentinel.effective_approval()` 取内置类型与 `extra_*_tools` 中更严的一个。
3. 审批结果只由用户在卡上给出；工具结果写 denied / timed_out，模型照实说。
4. 子 agent 拿不到任何会弹卡的工具（message、mail、device.invoke、browser.browse 的受众都不含 subagent）。
5. 同一工具里读写动作和发送动作并存时（mail、message），用 `Tool.approval_fn` 按 `action` 现算审批类型；`outbox` 是发送记录（草稿、已发、失败都留一行，`outward.record`），不再是待发队列。
6. 同一回合被拒绝或过期后不再送审同一对象（MVP E13）：`sentinel` 按 turn_id 记下 `(卡类别 send/payment, 对象)`（`targets_of`：收件人逐个、付款按商户和站点、都没有时按工具名），本回合再对其中任一对象送审——换工具、换渠道也一样——直接拒，`decision=deny_repeat`，留一条审计、不弹卡，工具结果的 hint 告诉模型不要再试。回合结束 `end_turn` 清掉，用户下一句再让做时照常送审。
7. 停止（`/stop`、停止键、`chat.cancel`）：`agent._expire_turn_approvals` 先把本回合还在等决定的卡收掉（记 `timed_out`，发 `approval.decided`；之后再决定回 `not_pending`；混合执行开着时不收），`agent._stop_report` 再由 `stop_report.build` 按本轮实际情况写一条助手消息（`meta.stop_report=true`，不经模型）：exec_tool 记下的有后果动作（对外发送、付款、删除类动作、device.invoke 非读命令）各一行，已完成的写“已发送 / 已付款，无法撤回”，停止时正在执行或工具超时的写“已发出、可能已经完成，无法撤回”，等审批时停下的写“审批卡已作废，没有执行”，被拒 / 过期 / 被拦的照实写；本轮新增的 outbox 行（草稿、消息频道送审）补在后面，草稿写“只起草了，没有发送”。这一轮没有这些动作、也没有做完的步骤时不写。只在用户按停止时写；投递 / 后台回合不写汇报。0.3.9.1 起（bugs-0.3.9 A3、bugs-0.3.8 A2）：这条消息先由 `stop_report.progress` 写「做到哪了」——本轮已完成的工具调用逐条一句话（`step_label`，最多 8 条）、停下时在途的一步（`ctx.turn.running_tool`）、清单未完成项，没有对外动作也写，一步都没做完且在途的只是读取时不写；`agent._mark_stopped` 把这条输入记 `meta.stopped`、在会话里留一条隐藏运行时说明（`runtime:"stopped"`，文案 `stop_report.note`），并把清单未完成项记成已提醒过（不起隐藏续跑）；`proactive.scan_commitments` 的对话摘录和新信号判断跳过被停止的整轮（`recent_transcript(skip_stopped=True)`）

`browser.submit` 的卡：`{domain, url, intent, fields:[{label,value}], submission}`，`intent` 是“在小红书这篇笔记下发表评论”这类一句话，`fields` 是要提交的每一项，`submission` 是按语言拼好的文本（中文“标签：值”、英文“label: value”，给只认 body 的端）。卡上域名一行标“网站 / Site”，intent 与每个字段分行显示。批准后才点提交按钮（`submit_key:"Enter"` 时在 `submit_ref` 那个输入框按回车）；拒绝或超时不点。更多选项里有“对这个站点总是允许 / 拒绝”（参考产品 `Always allow this site`，授权按站点域名）；决定后的状态行说“没有提交 / 没有上传”。

`browser.act` 里以用户名义提交的那一步会让整串被拒（`needs_approval`），让模型改用 `browser.submit`（结账专家改用 `checkout.submit`）。执行前逐步看页面（运行时 `submit_probe`：目标元素、按键时的焦点、mouse_up 时鼠标下的元素）：
- 后果由模型标：每个 click / hold / mouse_down / mouse_up、press（Enter / 空格）动作必带 `effect`（`pay` 订单成立或钱出去 / `submit` 以用户名义对外提交 / `send` 发出评论回复消息 / `register` 注册账号 / `none`）。`pay` / `submit` / `send` 整串被拒；一串里有一步是 `pay` 就整串按 `pay` 拒；缺 `effect` 或取值不认识按 `submit` 拒；`register` 照做并记下注册（见下）；`none` 照做，但下面的页面结构保护仍然生效；
- 页面结构保护（`submit_probe`，只看元素类型和位置，不读按钮文字）：填了字的评论框 / 表单里的无文字按钮（纯图标）；表单里的 type=submit 按钮（`browser.submit_form_buttons`）；在填了字、不是搜索框的输入框里按回车（含组合键）。看不到页面结构时只看 `effect`。
登录专家不拦；结账专家不看表单提交的结构保护（中间步骤的“继续”不拦），最终一步由 `effect=pay` 和 `checkout.submit` 管。空评论框旁单独的“评论 / 回复”只是展开输入框，不拦。

审批类型：`sentinel.approval_of(name)` 读本 app 的工具注册表；浏览器 agent 现建送审的工具在 `sentinel.GATED`（browser.submit / browser.files = ask，checkout.submit = payment），policy 只能加严。

审批卡等多久记为过期在 `policies/approvals.toml`（`timeout_s` 发送、`payment_timeout_s` 付款，归 cards-approval），不在本文件。

## 文件产出的统一契约（tools.outputs、文件传输 #27、A1:artifact-builders 共用）
1. 生成工具把文件写到 `outputs/<可读文件名>`。
2. 调 `app.artifacts.publish(rel, session_id, title=None, **extra)`，拿到 `{artifact_id, presentation_id, embed_token, file}`，把 `embed_token` 放进工具结果。同一路径只登记一次。
3. 本轮回复结束时，本会话本轮建的文件卡、简报卡、浏览器任务卡都会挂到回复上，模型没写 token 也挂（`presentations.TURN_BIND`）。
4. 模型工具 `artifact.publish{path, title?}` 用于不是本轮写的文件。子 agent 调用时卡建在它上面那个用户看得到的会话里；token 随子 agent 的报告交回，父会话这一轮回复结束时挂上。
5. 子 agent 会话也收卡：卡建在 `agent.visible_session` 里，token 记进 `turn.published` 随交回结果带给父会话；子 agent 的消息不绑卡。
6. 回复发出前的事实核对（chat.vet，`core/src/pam/turn/vet.py`，R5 取代原来的 claim_guard / outcome_guard / action_guard / prepared_guard / local_verify 和流式扣句 ClaimHold）：代码只整理确定的那半——这一轮实际调了哪些有后果的工具（成功 / 失败 / 结果未知 / 被代码拦下没执行，只读调用只记个数）、挂了哪些卡（格式、张数）、有没有结果未知的设备命令、在用户的 Mac 上动过手后有没有读屏核实、是不是替后台任务报结果，做成一张结构化事实表；最终回复写好后，把事实表、回复原文和用户那句话交给一次轻量非流式调用（JSON `{consistent, issues, reply}`），由模型自己核对“说了做了 / 成了 / 发给你了”和事实表对不对；一致就不动，不一致就用它给的修正全文整条替换（`message_done.text`，库里同步改，回复里的 `[[widget:…]]` 记号保留），并记 `vet_corrected` 让记忆整理跳过这一轮。代码不在回复里找词、不按句删、不流式扣句，条件句、教程里的示例句、转述都不会被误判；问不到模型、超时、答非所问一律当一致、原样发出（不对外说谎靠事实表 + 模型，不靠正则）。只在动过手 / 挂过卡 / 有结果未知命令 / 替后台报结果 / 主动消息的回合核对，纯聊天回合不多一次调用；子 agent 会话不做；一轮只核对一次，等 quote_guard 之类补完步骤的最终回复再核。常量默认集中在 `vet.DEFAULTS`（enabled、when=acted|always、role、params、allowed_tools、output、retry、事实表长度上限），LLM kind 配置层接入后改 `vet.cfg()` 即可。测试 `core/tests/test_chat_vet.py`。

## 日期工具 date（确定性、只读，常驻、所有受众都有）
模型自己推算相对日期会错（V2 彩排：11-16 周一说「下周末」被判断阶段算成了别的日期，后面几步照抄）。所以换算只由代码做：`core/src/pam/tools/date/__init__.py`，两个动作。
- `date.now`：现在的日期、星期、钟点、时区（用户所在地，`app.tasks.tz`，和时间标签、定时任务同一个）。
- `date.resolve{text, base?}`：`text` 里每一处日期说法 → `{text, date, weekday, days_from_now, time?, range?, note?}`；`base` 是「从哪天算」（YYYY-MM-DD 或带钟点的 ISO 时间，连「2026-11-16 17:17 周一」整行抄来也行），不给就是现在；一条旧消息里说的「下周末」传那条消息的时间。认不出的说法 `results` 为空并带 `error`，不猜。
- 约定：一周从周一算起；星期名按实例语言（中文「周五」、英文 Fri）；输入中英文都认；单说「周五」按往后最近的那天（今天也算），单说「周末」按本周，`note` 里写明；没写年份按 base 的年份。
- 覆盖的说法：今天 明天 后天 大后天 昨天 前天、今晚 明早；本周X 这周X 下周X 下下周X 上周X、单说「周X」；这周末 下周末 上周末 周末；本周 下周 上周（整周）；下个月5号 本月20日 下月初 月底 下个月（整月）、单说「5号」；N 天 / 周 / 个月 / 年 / 小时 / 分钟 后 / 前（阿拉伯数字或中文数字）；2026-11-21、2026年11月21日、11月21日、11/21、Nov 21、21 November 2026（补星期）；英文 today / tomorrow / yesterday / next Friday / this weekend / next weekend / next week / next month / in 3 days / 2 weeks ago / 3 days from now；后面紧跟「下午3点」「15:30」「8pm」的带 `time`。「每周五」这类重复说法不换算。
- 主动链路的用法（`proactive_work.py`）：`RESEARCH_ALLOW` / `CHECK_ALLOW` / `ACT_ALLOW` 和 researcher / explorer 子 agent 白名单都含 `date`。判断阶段（`steps/proactive_judge`，`wf.model` 没有工具通道）的 say / plan / do / research / button 对相对日期照抄原话、不推算；核实（`proactive_offer_research`）、做成品（`proactive_work`、`proactive_work_act`）用 `date` 换算后再写，base 取「消息时间」；写提议（`proactive_offer`）、`proactive_work_make` 没有工具，只抄上一步已换算的日期。
- 主动链路各阶段的「现在」只有一个写法：`proactive_settings.clock_text(app, when=None)`（用户所在地时区、星期按实例语言，「2026-11-16 20:53 周一」）；「消息时间」也走它，来自触发 `payload.at`（观察的 `observed_at`，重放 `replay_source` / `event_fields` 也带）。
- 测试：`core/tests/test_date_tool.py`。

## 写入时检查是不是基于最新版（T-028）

- 工作区文件：`file.read` 记下这个会话读到的内容指纹（`agent.mark_read(sid, rel, digest)`），自己写完也更新成写下的版本。`file.write` 整份覆盖前比一次：读过之后文件被别处改了（别的会话、子任务、用户直接改了文件）就不写，返回错误和现在的内容（最多 20000 字），这份内容算重读过，照它改再写即可。`file.edit` 在同一步里读当前内容、找 old_string、写回，中间不让出，多个子任务改同一文件不同处都留得住；找不到 old_string 就报错要求重读。追加（append）按当前内容拼。
- 产物（`artifact.edit` / `revert` / `invoke_action` 重建）：Familiar 自己改同一份产物按 `Artifacts.edit_lock` 排队，排到了再读最新的产物行和 spec。每份产物有一个改动版本号（`Artifacts.generation`），用户恢复某一版、删除、移进回收站、从回收站拿回，以及每次改完都 +1。生成（docx、pptx 等要一阵子）开头记下版本号，写回前再比：变了或已删除就丢掉这次生成的结果、返回说明（「按最新的为准，这次的改动没有保存」/「用户把这份产物删了…不要另做一份」），不会以新 id 再冒出来。用户的操作不等这把锁、总是立刻生效、不被冲掉。生成用的临时文件名每次不同（`.<名>.<随机>.part`），两处同时生成不会写进同一个临时文件。
- 目标记账：见 goals.md「记账写回」。
- 依据：直接定表 C2「写入时检查是不是基于最新版」、决定表 C2「同一份产物 Familiar 在改时用户也动了」。缺口 G-D31-05、G-D21-30、G-D18-06、G-D18-07、G-D18-18、G-D10-26。测试 `core/tests/test_write_base_version.py`。

## 参数（policies/tools.toml）
| 键 | 默认值 | 含义 | 改大 / 改小会怎样 |
|---|---|---|---|
| approval.extra_outward_tools | [] | 追加为对外发送的工具名 | 只能加严 |
| approval.extra_payment_tools | [] | 追加为付款的工具名 | 只能加严，加进去后不再生成常设授权 |
| options.max_per_message | 1 | 一条消息最多挂几张选项卡。同一轮第二次 `muse.create_options` 直接报错，挂上的是第一组；回复结束兜底时也只留本轮最早建的，多出来的不挂、不删 | 0：选项卡都不显示 |
| options.min_options_chat | 1 | 主聊天、旁聊一张卡最少几个选项 | 2：回到旧行为，单个提议要凑选项 |
| options.min_options_delivery | 2 | 投递回合最少几个选项 | |
| options.max_option_chars_en | 40 | 英文渠道单个选项最多几个字符 | |
| browser.submit_form_buttons | true | 填了字的表单里 type=submit 按钮也拦（页面结构保护） | false：只看模型标的 effect |
| options.max_options | 4 | 最多几个选项 | |
| options.max_option_chars | 20 | 单个选项最长字数；0 = 不限 | 小：移动端不折行，但模型更常被打回 |
| options.agent | true | 回复没带选项卡时，单独一次轻量模型调用，由模型判断要不要出选项、出什么（选项补全，docs/design/options.md；不按词预筛） | false：只靠主模型自己放 |
| options.agent_reply_chars | 1500 | 交给选项模型的回复最多多少字（取结尾） | |
| browser.max_steps | 30 | 浏览器 agent 每轮步数上限（原环境变量 PAM_BROWSER_MAX_STEPS，仍可用环境变量覆盖） | |
| browser.specialist_steps | 20 | 登录、结账专家步数上限 | |
| browser.result_max_chars | 9000 | 单个浏览器工具结果给模型的最大字数 | |
| browser.cooldown_max_s | 600 | browser.cooldown 最长等多久 | |

## 来源
- 其他产品（闭源）：grok bot（草稿卡等决议、无人值守审批约 10 分钟、文件显式交付）；千问Go（通用确认与付款确认分两类卡）；Karpo、Instinct（确认细节后才提交）。
- 开源（改写复用，见仓库根 `THIRD_PARTY_NOTICES.md`）：grok-build@2bdd1d6a `<dangerous_actions>` 第 3、4 条、`<work_policy>`、`<communication>`（Apache-2.0）；OpenClaw@6ee2a38 AGENTS 模板 Red Lines 第 1、4 条（MIT）。
- 自定：卡即确认；交付说法交给模型对事实表核对（chat.vet）；网页卡的“对这个站点总是允许”文案（参考产品 只取证到英文 `Always allow this site`）；选项写成用户口吻；`artifact.publish`；chat.vet；`browser.submit`；min_options_chat=1。

## 注册方式（第一期 S1）

一个领域一个工具，动作放 `action` 参数（enum）。用 `action_tool(name, desc, {动作: Action(handler, params, required, desc)})` 建工具，`reg.register(...)` 注册。工具名不带点（`file`、`goal`）。

**显示名** = 工具.动作（`file.read`、`message.send`）：事件、审批卡、常设授权、活动显示都用它；`reg.get(name, args)` 返回绑定到动作的 Tool。

**别名**：旧名（`pam.read`、`user_goal.create`）经 `tool_aliases.LEGACY` 指到新工具和动作，调用旧名照常执行，不下发 schema。`app.tools.install_aliases(LEGACY)` 在所有工具注册完后调一次。

**常驻与懒加载**（D5）：`resident=True` 的组每步带完整 schema；其余组只在 `tool_search` 的说明里露组名和一句话 `summary`，模型调 `tool_search{action:load}` 加载整组，加载后本会话带着（聊天会话到下次压缩为止，见下）。只有 agent 循环传 `lazy=True` 时生效。

**核心层：短说明常驻，完整用法用到时取**（2026-11-12）：artifact、widget、goal、cron、phone.use 常用、要在手边，但说明合计一万多字。`policies/tools.toml` 的 `loading.brief_audiences`（默认主聊天和旁聊）里的受众，每步只带 `prompts/tools/brief.md` 里那个工具的短说明加原参数表；完整说明留在各工具注册处不动，模型调 `tool_search{action:"load", groups:["工具名"]}` 时放在这次调用的结果里返回（`ToolRegistry.guide`），不记成已加载、不改工具定义，所以前缀缓存不断。后台交回结果的回合、定时任务、子 agent 照旧带完整说明。短说明里必须留调用之前就要知道的规矩（phone.use 的付款和授权、派出去不轮询），改完整说明里这类规矩时同步短说明。

**聊天里怎么用跟着工具给**（2026-11-12，用户定）：系统提示里只留认出是哪类事、用哪个工具、跨两个工具的做法（出行目标要同时建目标和提醒）和事后怎么说的口径（下单只认订单确认）。用到这个工具时才要看的写法和接法放在 `prompts/tools/chat_howto.md`，`## 工具名` 一节一个，现在有 goal、subagent、todo、brief、browser。`loading.howto_audiences`（主聊天、旁聊、投递回合）里的受众：带完整说明下发的工具把这一节接在说明后面，按需加载的组加载了才带；只带短说明的核心层工具（goal）放在 `tool_search{action:"load", groups:["工具名"]}` 返回的细则里。定时任务、子 agent 不带。一条规矩只放一处，往这里搬之前先看它是不是模型不取细则也必须知道的，是就留在系统提示或短说明里。

**聊天里按需的组**（2026-11-12，用户定）：`loading.deferred_chat` 里的组（subagent、brief、avatar、todo、skill_install、connector_search）只在聊天受众（`brief_audiences`）里从常驻改成按需，组里标了常驻的动作也一起按需；线上四天里它们各自只有 0.2%–2.5% 的轮次用到。子 agent、定时任务、后台回合照旧常驻。`deferred_extra` 仍是对所有受众生效的那一个键。

**调了没加载的按需组**（2026-11-15）：模型没先 `tool_search` 加载、直接调了按需组里的工具（没看到它的 schema）时，`Agent._unseen_call` 先替他把组加载上（下一步起带完整 schema）；必填参数齐的照常执行，缺的把这个工具的完整用法放进报错交回。提示词里「没看到就先加载」仍保留，但不再是唯一的保证。管线（`origin=workflow`）和不按懒加载下发的受众不受影响。

**漏填 action 的兜底**（2026-11-15）：线上近 14 天 file / exec / memory 约 250 次「缺少 action」，几乎都是只写了参数（`exec{command}`、`file{path}`）或把动作名当参数名（`file{read:{path}}`、`memory{search:"…"}`）。`ToolRegistry.resolve / fill_action`（`infer_action`）从参数认动作：恰好一个键是动作名就是它；否则所有给出的参数都在某一个动作里、必填齐、且只有这一个动作满足才认；有歧义、只有 `device_id` / `step` 这类通用参数时不认，仍回「缺少 action，可选：…」。推断在审批之前，认出来的动作照走同一道闸。只有一个动作的工具（`tool_search`、`todo`、`brief`、`feedback`）的 schema 不再把 action 标成必填。

**压缩时卸组**：聊天会话（main、side）每次压缩落库后，`PromptBuilder.unload_idle_groups` 把加载过的组收成「压缩后还留着的那几轮里用过的」，其余之后用到再加载。放在压缩这一下是因为前缀缓存这时本来就要重建。后台会话的组是开跑时按白名单预加载的，不卸。

**没配对安卓手机**：`phone.use` 不下发（`available=phone_paired`），系统提示也不拼「他的手机」块（`prompts.REQUIRES`）；配对过就一直带，上下线不变。每轮 `venue.decide` 现查设备事实（只有事实，不判去哪做），手机从没配对（`Facts.phone_state=unpaired`）时本轮指令用 `blocks/venue/phone_unpaired.md`：让模型看到他的话要在手机 App 里做时，一两句话说这件事要在他的安卓手机上做、入口在电脑的 设置 › 设备 ›「添加手机」、连上以后再说一遍，不主动拿云浏览器替代（去哪做由模型定）；配对过但此刻离线的仍是 `phone_offline.md`。

**工具级开关**：`app.modules.tool_ok(name)` 关着的不下发、调用时当未知工具。

## 待办与现状（提示词与工具清理遗留，2026-11-15）
- **待办：退役 `tool_aliases.LEGACY`**（70 行旧工具名别名；其中 31 行本来就等于「工具.动作」的写法，如 `device.list`、`cron.add`，退不退都按原样认得，真正只靠别名的旧名是 39 个，如 `pam.read`、`pam.exec`、`artifact.create`）。
  - **线上核对（2026-11-16，备用服务器）**：`~/.pam/logs/core.log` 不记工具名，核对不了；改查 `pam.db` 的 `messages`（只读）：2026-11-10 至 11-16 共 16,519 条带工具调用的消息，135 个不同的工具名，**39 个只靠别名的旧名调用次数为 0**；模型调用的 `skill_search`、`connector_search`、`file.read` 等都是新名。`cron_jobs` / 工作流 / skill / Bot 白名单等配置表里也没有旧名（`observations`、`memory_*` 里的命中是聊天里提到这些词的文字）。这版起 agent 每次遇到旧名会在 `core.log` 记一行「旧工具名 … 被调用，按 … 执行」，之后直接 `grep 旧工具名 core.log` 就能核对。
  - **没退役的原因（要先做完才能删表）**：① `skill_audit.stale_refs` 把「学到的 skill 里反引号写的工具名现在认不出」报成过期引用，别名一删，用户自己存的、写着 `pam.skill_search` / `pam.connector_search` 的 skill 都会被报；② 随包灵感库约 50 份 `SKILL.md` 的「Available connectors」段写着 `pam.connector_search`，要改成 `connector_search` 并重生成灵感种子（`catalog_version` 变）；③ `core/tests` 有 52 个文件、约 290 处用旧名（假模型调工具、`app.tools.get`、`wf.model(tools=…)`），要逐处换成新名并核对参数（如 `artifact.create` → `artifact.create_file` 的参数不同）；④ `honest.py`、`safety.py`、`agent.py` 的只读集、`hybrid/options.py`、客户端的历史工具标签（web `Cards.tsx`、Android `ChatMessage.kt`、Mac `AppState.swift`）里还有旧名，这些要留到旧会话不再显示为止。
  - **这版已做**：`quiet_moment` 里最后一处内部调用 `tools=["pam.read","pam.context_fetch"]` 改成新名；加上面说的旧名日志（`ToolRegistry.legacy_alias`）。退役时 `app.tools.install_aliases` 的调用随之去掉。
- **现状，未改行为：聊天回答没有统一的“要标来源”规则。** 现在只有这几处写了来源：`browser_routing`（没读到的来源不能当读过、结果里写明哪些没读到）、定时任务收尾（用到的来源附链接）、主动投递（保留来源链接）、人物记录（来源冲突怎么比较）。普通聊天里 web_search / web_fetch 查来的事实，要不要附来源由模型自己定。建议：只对“用 web_search / web_fetch 取到的事实性结论”加一句“附上来源链接”，放进 `shared/tools.md`，不另起块；是产品体验决定（回答会变长），等用户拍板再加，加时提示词预算测试不放宽。
- **现状，未改行为：`skill_search` 没有相关度下限。** 已装 skill（`Skills.find`）和灵感库 catalog（`Inspiration.search`）都用同一个 `seeding.score`：查询词在名称、简介、分类里命中记 3，只在正文里命中记 1，总分大于 0 就进结果，没有最低分；所以只在正文里碰到一个常见词的 skill 也会排进前 5（catalog 前 3）。有“精确名排第一”的 1000 分。结果里的 `note` 已提示“已装的都不对口就自己做”，模型要自己判断对不对口。建议：加 `search.min_score`（放 `policies/skills.toml`），默认让“只有正文命中一个词”的结果不再返回，名称或简介命中的照常；改之前先拿真实查询样本看误杀率。

## 怎么改
改提示词：`~/.pam/design/blocks/shared/<文件>.md` 或 `~/.pam/design/browser/<文件>.md`；改参数：`~/.pam/design/policies/tools.toml` 只写要改的键。用 `pam design where tools.approvals` 确认生效来源。

## 改完的效果
下一轮对话起生效（浏览器提示词在下一个浏览器任务起生效）。改 `tool_descs.md` 时保留 `## <工具名>` 标题，缺某一节会回退到包内默认文本并在日志里报出。`options.max_per_message`、`min_options_*` 会影响端上的选项卡显示；`approval.*` 影响审批卡（A3:cards-approval 的界面）。
