# 选项体系：盘点、统一的出法、触发与优先级

**原则（用户 11-16）：选项的文字只由模型出，代码里不写死任何一个选项。** 规则只管「要不要出、要不要去问模型」；出什么，是模型的判断。

起因：用户 11-16 在主聊天里看到助手问「你平时用的是哪台手机？一台 测试手机，一台 测试手机」，是个选择题，却没有选项卡；同时另一条「不对 / 不再提醒」两个都是否定项（另一个分支 `claude/fix-negative-only-options` 在修，本文只把它纳入盘点）。

> **11-16 晚更新（UNIFY-SPEC，R3）——以本段为准，下文 §3.1–§3.3、§3.6、§8 里与之冲突的旧说法已作废：**
> 1. 回合结束没带选项卡的回复，**不再用词表预筛**（`_TRIGGER` / `should_check` 已删）：直接交给选项模型，由它判断 `need`。只剩结构上的闸（总开关、正文为空、简报类、已有选择类卡），见 `option_agent.worth_asking`；模型说 `need=true` 之后还要过 **Tier 3 静默闸**（§3.3.1）。`options.agent_tail_chars` 已删。
> 2. **没有 dismiss，也没有拒绝词表**：`options.decline_patterns`、`option_shape.SKIP`、`DISMISS_RULE`、选项上的 `dismiss` 字段都已删；`presentations.create` 建卡时会丢掉任何调用方带来的 `dismiss`。选项文字全是模型写的，「先不用 / 跳过」只是模型写的普通一句；点哪个选项都是「他说了这句话」（卡状态里记 `selectedOptionId`），由主模型接着办。形状规则（`option_shape.shape`）只剩个数、长度、去重、主动消息至少两项。
> 3. 「何时出选项」只写在 `blocks/shared/presentations.md` 的「何时出选项」一条里；`tools/brief.md`、`tools/widget/__init__.py` 的说明只指向它，选项模型的提示词（`steps/option_agent.md` 的 `{{when_rule}}`）原文读取同一条。
> 4. 「回复是不是在问他」不再看问号（`agent._asks_user` 已删）：放了选项卡 = 在等他选；没放卡的开放提问，提示词要求模型把要等他答复的清单项标 `blocked`，续跑回合读到 blocked 就静默收口。
> 5. 没改：`rpc.chat_option_select` 里对**库里旧卡**的 `dismiss` 分支、`agent._interrupted_notice` 里仍传的 `dismiss` 参数（建卡时被丢）、`proactive_delivery/present.md` / `workflows.md` 里的选项措辞，不在这次范围，后续清理。

> **11-20（0.4.0.3，用户拍板，取代 §3.7 / §3.8 里与之冲突的部分）：所有卡共用一个外壳，「不再提醒」「删除这张卡」只在「⋯」菜单里，不再有任何卡上的固定按钮或列表里的单独按钮。** 菜单项由 Core 按卡的类型声明（`menu` 字段，`core/src/pam/chat/card_menu.py`，契约见 `proto/CONTRACT.md`「卡的 ⋯ 菜单」，设计见 [unified-card-shell.md](unified-card-shell.md)），端上只画、点了调 `call`（现有 RPC）。§3.8 里「卡上保留固定操作 `mute`」一条作废：`item.mute` 只为旧客户端保留 0.4.0.3 一个版本。「按钮 / 选项的字只来自模型」不变。

## 1. 现有的“出选项”机制（盘点）

聊天里「让他点一下」的东西一共 **10 种机制**，分三类：回答类（点了 = 他说了一句话）、动作类（点了 = 调这张卡自己的接口）、设置 / 引导类（不在聊天流里）。登记表 `core/src/pam/chat/cards.py` 里每个卡种的 `click`（say / act / open）就是这个分类。

| # | 机制 | 数据结构 | 谁产生 | 端上渲染 | 点了以后 | click |
|---|---|---|---|---|---|---|
| 1 | **选项卡 `option`** | `{prompt, options:[{text, option_id}]}`，state `{selectedIndex, selectedText, selectedAt}` | 模型 `widget.options`（`builtin_tools._create_options`，`option_shape` 只校验个数 / 长度 / 去重 / 同轮一组）；主模型漏了由**选项补全**（`option_agent`，单独一次轻量模型调用，见 §3）补；`agent._interrupted_notice`（重启后「接着做 / 不用了」，系统控制按钮）、`phone_use._card`（手机任务的问题 / 「好了」/ 排队三按钮，`data.phone`）是系统控制类固定按钮，不属于选项补全 | web `Cards.tsx:OptionCard`（Mac / Windows / iPhone 共用 web）、Android `ChatCards.kt:OptionCard`；手机任务的按钮排在 `PhoneCard.tsx` / `PhoneCard.kt` | `chat.option.select`：选项文字作为**用户消息**（meta `option_of`）进会话并起一轮回复。`data.phone` 的卡同样过主模型：ref 带 `phone` 与按钮的 `action`，主模型调 `phone.use` 转给任务，成功后才标已选（`phone_use._card_apply`；`card_choice` 直送已删，`dismiss` 标记已删，旧卡里残留的也不再读） | say |
| 2 | 清单卡的可发送项 `generic_list` | `items:[{title, subtitle, sendText \| url}]` | 模型 `widget.result`（shape=checklist）按路由出 | `Cards.tsx:ListCard` / `ChatCards.kt:ListCard` | `chat.list.select`：`sendText` 作为用户消息发出，只能点一项 | say |
| 3 | 图片选择卡 `image_picker` | `{images, multiple, max_select}` | 模型 `widget.image_picker` | `WidgetCards.tsx` / `WidgetCards.kt` | `chat.image_picker.select`：所选序号作为用户消息 | say |
| 4 | **主动出口卡 `proactive_card`** | `{item_id, exit, seen, did, button:{label, action}, dismiss:{label}, mute:{label}, status…}` | 程序 `proactive_exits.post`（模型只交 button / no 文案） | `ProactiveCard.tsx` / `ProactiveDiscovery.kt` | `proactive.card.act`：`confirm / go` 把「按钮文字：要做的事」作为用户话进主聊天起一轮；`no` 只收起这一张；`mute` 记「不再提醒」；`wrong` 撤回记忆；`open / fix` 跳转。另有 `proactive.mute(message_id)`：非卡的主动消息标签上的同一个入口 | act |
| 5 | 点子卡 `idea` | `{idea_id, status, show_do_it_button…}` | 主动链路 | `IdeaRow.tsx` / `ChatCards.kt:IdeaChatCard` | `ideas.execute`（起执行）/ `ideas.feedback` | act |
| 6 | **审批卡 `approval`** | 审批表：`{approval_id, tool, card, status, scope, expires_at}`；决定 `allow_once / allow_session / allow_always / deny / deny_session / deny_always` | 只由程序（`sentinel`）；模型不能建。选项有哪几个由 `Sentinel.slots` 按结构定，**选项文字**（`card.option_labels` → `options[].label`）由同一个出选项入口（`option_agent.ask_model`，kind `approval.options`，提示词块 `steps/option_approval`）在出卡前取；模型失败 / 超时 / 没给的选项不下发 label | `ApprovalCard.tsx` / `ApprovalCards.kt`；iOS / Android 通知按钮 | `approval.decide`：改审批状态，被挂起的工具接着跑或被拒；不产生用户消息 | act |
| 7 | 付款卡 `pay` | `{stage, merchant, amount, items, button}`（存在手机任务卡里） | 程序（`phone_pay` 判定、`pay_card`） | `ApprovalCard.tsx:payCard` / `PayCardView.kt` | 付款 / 不付：只认这张卡，聊天里的「可以」和普通选项都不算授权 | act |
| 8 | 手机任务卡 `phone` | `{run_id, status, ask:{question, options}, approval, handoff, queue…}` | 程序 `phone_card`；`ask.options` 来自操作器 `ask_user`（2–5 项）并同时建一张 `option` 卡（`option_card`） | `PhoneCard.tsx` / `PhoneCard.kt` | 选项走机制 1 的 `data.phone` 分支；批准 `phone.task.approve`；接管 / 停止 | act（选项部分是 say） |
| 9 | 设备确认 `login` | `{request_id, code_choices:[3 个数字], device, expires_at}` | 程序 `access.py` | `LoginApproval.tsx` / `LoginApproval.kt` | `login_requests.decide`：三个数字里选对新设备屏幕上那个才允许，选错整条作废 | act |
| 10 | 其它动作卡 | 忘掉预览 `forget`（`forget.card.decide`）、功能开关 `module_switch`（`modules.undo`）、目标建议（`goals.suggestions.decide`）、浏览器任务 / 工作流 / 频道权限（接管、停止、打开） | 程序 | 各自组件，登记表里有 | 各自接口 | act |

不在聊天流里、不算本体系：第一分钟三问 `intro.py`（`naming.get/set`，跳过 = 不写）、设置页的枚举项（产出偏好 `output.prefs`、主动类别）、CLI 的 `pam options pick`（和机制 1 同一份数据）。

提示词里关于「何时出选项」的规则一共在 **4 处**：`blocks/shared/presentations.md`（是 / 否、选哪个、他多半接受的提议必须同时带选项）、`tools/brief.md` 的 options（口吻）、`blocks/proactive_delivery/present.md`（问他拍板的一律放卡，选项文字全由模型写）、`blocks/shared/workflows.md`（要并行派 agent 先给他选项，文字由模型写）；另有 `turn_directives/voice_screenless.md`（没屏幕时口头讲完选项）和 `policies/tools.toml [options]`（个数、长度、投递至少 2 项）。

## 2. 混乱处

1. **「该出必出」只写在主动投递里**：聊天里的规则是「有几个清楚的下一步时用」，没有「问他是 / 否、问他选哪个必须出」。线上历史里主聊天 / 旁聊的问句几乎都没带卡（见 §4 的数）。
2. **（11-16 前）兜底只有一处、只认「问句收尾」、只会出写死的一种卡**：`proactive_choice` 只在主动投递后跑；问句在中间（「…哪台手机？现在连着两台…那台。」）认不出；认出了也永远是写死的「好，去办 / 先不用」，对选择题是错答案。上一版曾改成「按正文抠候选 + 写死的默认」，用户 11-16 否掉：**选项内容不能写死，也不能由规则抠**，所以这套已整体删除（见 §3）。
3. **模型抄旧 token 会静默没有卡**：`presentations.bind` 只挂还没挂的卡，模型把更早消息里的 `[[widget:…]]` 抄进新回复时，新消息没卡、旧卡原样，库里正文还留着那个 token。线上 11-16 00:09 那条就是这样（正文末尾是 23:20 另一条消息的卡，且那一轮只调了 `memory` 一个工具，没调 `widget.options`）。
4. **「收起」类选项的文案和语义不一致**：默认选项「先不用」（dismiss）、主动卡默认「不用了」/ Not now、重启说明里的「不用了」（**没标 dismiss，点了会起一轮回复**，本次改成 dismiss）、聊天里模型建卡带「不用 / 算了」会被工具拒绝（不点就是不要）。
5. **肯定项文案各写各的**：「好，去办」「就这么办」「接着做」「确认」「好了」；点了之后也有三种去向（起一轮 / 走卡自己的接口 / 送回手机任务）。
6. **同一类问题两种卡形态**：主动消息问「要不要办」，可以是 `proactive_card`（按钮 + 先不用 + 不再提醒）也可以是选项卡（好，去办 / 先不用）；前者有长期偏好入口，后者没有。
7. **登记表没有「点了等于什么」**：端上和测试都无从判断一个按钮是在「说话」还是「改状态」（本次加 `click` 字段）。
8. **各端渲染**：选项卡 web / Android 一致（竖排胶囊、选中主色 + ✓、其余 40%；未选中是淡蓝底 + 蓝细边 + 蓝字——11-16 前是和 Familiar 灰气泡同色同宽的灰胶囊，Android 真机上被当成两条普通消息，见 §7），手机任务的按钮是另一套排法（一排按钮）；端上不区分 dismiss 项的外观，语义全在 Core（这点保持不变）。
9. **另一个分支在修的点**：主动卡「不对 / 不再提醒」两个都是否定项——属于「反馈入口」而不是「回答选项」，见 §3.4 与 §6。

## 3. 统一后的设计

### 3.1 数据结构

回答类只有一种结构，不再新增：

```json
{"prompt": "", "options": [{"text": "…", "option_id": "<pid>:1"}, {"text": "…", "option_id": "<pid>:2"}]}
```

`text` ≤ 20 字（英文 ≤ 40 字符）、一条消息最多一组、最多 4 项、放在这条回复最后（`policies/tools.toml [options]`）。**模型给的选项没有语义标记**（11-16 晚 UNIFY-SPEC：删掉 `dismiss`；`presentations.create` 会丢掉带进来的 `dismiss` 字段）。

唯一的例外是 Core 自己加的 `free_input: true`（`presentations._with_options`）：模型一个选项都没给时，Core 补「继续 / 取消」**并**开自由输入——这张卡上没有可点的答案，他就得能直接说话。端上看到它就在卡上画一个输入框，回话走 `chat.option.select{presentation_id, text}`（文字按 typed 进会话，卡记成已答，`selectedIndex = 0`）；手机任务卡（`data.phone`）不带这个键，它的按钮是结构化动作，自由回答照常走聊天框。动作类（审批、付款、设备确认、主动卡按钮…）**不并进这个结构**：它们各自要改的状态不同，登记表里 `click=act` 单独分类，由程序出、模型不能建。

### 3.2 出选项只有一条路：模型出，两个入口

```
回复写完 ──▶ ① 主模型自己放了（widget.options；「何时必须出」只写在 shared/presentations.md 的「何时出选项」那一条）──▶ 完
           └▶ ② 没放：回复发完后交给选项补全（option_agent）：单独一次轻量调用，把回复原文给模型，
                                                               输出 JSON {need, tier3, options[]}，need 与 tier3 都由模型判断
                                                               need=false / 没有合格选项 / 模型不可用 / 超时 ──▶ 不出卡
                                                               Tier 3 静默闸：quiet / closed / no_trigger / 拿不准 ──▶ 不出卡（日志 option_suppressed:<reason>）
                                                               否则 ──▶ 校验形状 ──▶ 挂卡（普通 option 卡）
```

- **没有任何写死的选项文案，也没有「不用 / 算了」词表**：删除了「好，去办 / 先不用」「对 / 不对」「Yes / No」「跳过 / Skip」、`decline_patterns`、`dismiss` 标记和按正文抠候选的 `option_infer`；`test_option_unify` 里有测试守着。「先不用 / 跳过」想放不放由模型决定，放了就是一句普通的话，**点了 = 他说了这句话**，起一轮回复，和点别的选项一样。
- **主动消息走同一条路**：投递回合的主模型自己放（`present.md`），漏了在 `proactive_deliver.deliver` 里调同一个 `option_agent.supply(audience="delivery")`。模型没给 / 用不了，**宁可不出卡，也不写死一个**（回复照常发出）。
- **形状只数个数、量长度、去重**（`option_shape.shape`，模型自己调工具时违规报错重发，补全时违规项丢掉）：个数 ≤ 4、单个不超长（不截字）、不重复、主动消息至少两项。不改字、不补字、不认词。

### 3.3 要不要出：模型判断，不用词表预筛

以前 `option_agent.should_check` 用一份词表（问号、「要不要」「是否」「哪台」…）扫结尾 300 字，决定要不要去问选项模型（`rules-cards.md #9`：修辞问句白烧一次调用，「麻烦你挑一个」没有触发词就漏卡）。**现在整套删掉**：回合结束、这一条消息没带选项类卡，就把回复原文交给选项模型，由它填 `need`。留下的只有结构上的闸（`option_agent.worth_asking`，不看内容）：总开关 `options.agent`、正文去掉 token 后为空、简报类（`letter` 自带卡）、这条消息已经有选择类卡；调用处只在主聊天 / 旁聊里有人在场的回合（`agent._option_fallback`，来源档 ≤ 交办）和主动投递（`proactive_deliver.deliver`），后台回合不触发。代价：每个有人在场的回复多一次轻量调用，且在回复发完之后的后台里做、不拖回复（§3.4）。

#### 3.3.1 Tier 3 静默闸（12-12，6J card 簇的 card:forbidden 三连）

证据：`familiar-eval` 的 V2-6J card 簇里 3 条 `card:forbidden` 全是「聊天里出卡」（`outbox.rows=[]`、`bot_message.push=null / source=reply`）；其中 qwen PN01 整轮 0 个 `widget` 调用，卡是 Core 的 `option_agent` 自动补的，ds PN01 两种都有。根因：补全只筛「正文非空、非简报」，没有任何 Tier 3 闸，闲聊轮、已经结束的轮次照样补卡，而契约写着「静默优先于该出卡」「拿不准时按不出办」。

现在的口径（`option_agent.tier3_verdict` / `tier3_due`，判定本体就是 `turn/grounding.py::card_due`，不另写一套）：

| 模型给的 `tier3` 标签 | 含义 | `card_due` 入参 | 结果 |
|---|---|---|---|
| `hard_node` | 硬时间节点（马上要出门、今天到期） | `hard_node=True` | 补卡 |
| `blocked_decision` | 卡着不动、等他拍板才能往下走 | `blocked=True` | 补卡 |
| `quiet` | 闲聊、情绪安抚、安静时段 | `quiet=True` | 不补 |
| `closed` | 已经结束（散会、已签收、已办完） | `closed=True` | 不补 |
| `no_trigger` | 随口一提，没有等他拍板的事 | 全 false | 不补 |
| `unsure` / 标签缺失 / 认不出 | 拿不准 | —（不喂给 `card_due`，它没有这一档） | 不补 |

- 标签与 `need` 是两件事：`need` 说「这条回复像不像在等他答一句」，`tier3` 说「这一轮该不该出卡」，两个都成立才补卡。
- 安静时段 / 免打扰是代码手里握着的事实，模型看不见：`option_agent.context_note(app)` 把「现在在不在安静时段、他开没开免打扰」写进这次调用的提示词（`steps/option_agent.md` 的 `{{context}}`），判定仍归模型；读不到就当不知道，只多问一次，不影响出不出卡。
- 被拦下的不写进用户可见文本，只记一行结构化日志：`option_suppressed:<reason> sid=… mid=… audience=… tier3=…`；`need=false`（模型自己说不需要）不走这一行，那不是被闸拦下的。
- 原有结构闸一个字没改（`worth_asking`：总开关、正文为空、简报类；`CHOICE_KINDS`：已经有选择类卡）。

**「何时出选项」只写一处**：`blocks/shared/presentations.md` 里「何时出选项」那一条。`tools/brief.md` 的 options 行、`tools/widget/__init__.py` 里 options 的工具说明都只指向它（「见系统提示『卡片和选项』」），选项模型的提示词（`steps/option_agent.md`）通过 `option_agent.when_rule()` 原文读出同一条，不再各写各的（原来是四处说法不一，见 §8 #5）。`DISMISS_RULE` 已删。

**「是不是在问用户」不再靠问号**：以前 `agent._asks_user` 看回复是不是问号结尾，用来决定「清单没做完时要不要自动续跑」。现在由模型自己表态，复用现有机制：这一轮放了选项卡就是在等他答，不续跑；没放卡的开放提问，提示词要求模型把等他答复的清单项标 `blocked`（`todo.write` 已有该状态），续跑那一轮读到 blocked 就静默收口。`proactive_exits.py` 里同类的判断（R1 的范围）不在本次范围（`proactive.py` 的 `_pending_question`（#16）随旧主动管线 M34 已删）。

`policies/tools.toml [options]`：`agent`（总开关）、`agent_reply_chars`（输出上限和等多久在 `llm_kinds.toml` 的 `option.supply`：300 字、20 秒）（`agent_tail_chars`、`decline_patterns` 已删）。

### 3.4 优先级：补选项跟着它所属的那条消息走

结论：**选项补全不另设档位，在回复所在的回合里调，档位照回合走**（`model_gate.PRIORITY` 随 `enter_turn` 设在回合的 task 里，同一个 task 里的下一次 `llm.chat` 自动继承；主动投递在回合外调，显式 `model_gate.level(tier)` 用投递回合的档）。

| 补的是哪条消息 | 档位 | 理由 |
|---|---|---|
| 他当面说话得到的回复（主聊天 / 旁聊） | **用户档**（USER） | 回复已经流完，选项是同一条消息的一部分，紧跟其后；别让他看着一条没选项的问句等后台活让出名额。此时撤后台在途请求的规则照旧（名额满了才撤，被撤的从头重做） |
| 他交办的事的回复（提醒、交办子任务回交） | 交办档 | 跟着那一轮 |
| 主动消息（投递回合） | **投递回合自己的档**（`PROACTIVE` = 第 3 档；答应过的提醒是交办档） | 用户 11-13：「系统发起的都在 3 以下」「主动不抢在途调用」；补选项不比它所属的投递更高，仍是系统发起 |

不动 `test_proactive_priority.py` 的任何约定（`turn_priority`、来源表、`wire_name` 都没改）。**回复先发、选项稍后补（11-16 拍板，已改）**：`agent._option_fallback` 挪到这一轮最后一步、`message_done` 发出之后才调，回复不再被补选项那次模型调用拖住，卡晚到几秒（`delta.presentation`）；补全调用的超时（`option.supply` 的 `timeout_s`）因此从 8 秒放宽到 20 秒（他看到的回复不受影响，只是本轮结束晚一点；超时仍不出卡）。

**登记为 LLM 任务管理器的一个 kind**（[task-system.md](task-system.md) 已加一行）：`option_completion`——选项补全，来源 / 档位**继承父**（他当面的回复挂在 `turn` 名下、主动消息挂在 `card_gen` 的 `deliver` 阶段名下，记在父 job 名下、不单独占「在办总数」，同 `subagent`）。本文不实现管理器，只定下它是一种需要被看见的 LLM 调用。

### 3.5 模型不可用时的表现

选项模型是 `subagent` 角色（和聊天同一个模型来源链）。没有可用来源、报错、超时、输出不是 JSON、输出里没有合格选项：**这条消息不出选项卡**，回复照常发出，不写死、不换成别的卡；日志一行 info。主模型自己放的卡不受影响（它是回复的一部分）。用户可以直接在输入框回话——选项只是点一下的捷径，不是回答的唯一方式。

### 3.6 统一的点击语义

- **回答类（say）**：点选项 = 用户说了那句话（UNIFY-SPEC §1）。选项文字作为用户消息进会话（meta `option_of`，选中的 `option_id` 记在卡的 state 里），起一轮回复，由主模型带着上下文去办。选项卡、清单卡、图片选择卡都是这样。「先不用 / 跳过 / 取消」不是特殊选项：模型要放就放，点了和点别的一样是一句话，由模型决定怎么回。
- **动作类（act）**：调这张卡自己的接口改状态，由程序出，模型不能建。
- **反馈入口**：不是回答选项。见 §3.7。
- 遗留：`rpc.chat.option.select` 里对旧卡上 `dismiss` 项「只记一条用户消息、不起回复」的分支还在（只服务本次改动前已落库的旧卡，新卡不会再有 `dismiss`），不在本次范围，后续清理。

### 3.7 「不再提醒」只在消息的「⋯」菜单里

用户 11-16：长期不再提这类的入口只放消息的「⋯」菜单，不放选项卡 / 主动卡上。做法：Core 的消息标签 `label.mute`（`msg_label.for_meta`）对 Familiar 自己发起的消息（目标推进的话、主动消息、主动卡、自建跟进）给文字和 `done`；端上只在「⋯」（web 悬停栏 ⋯ / 长按菜单；Mac、Windows、iPhone 共用 web；Android 长按浮层）里画这一项，点了调 `proactive.mute(message_id)`（主动卡消息按卡上每一项记并收起，其余记这条消息）；点过后菜单里换成一句说明。**选项卡上从不放它**；主动卡上原来的那个按钮删掉（「主动发现」列表是另一个页面，里面的按钮保留）。`_mutable` 的限制不变：程序直接发的通知（模型连不上、建了跟进、目标收掉了）本来就没有哪一步会看清单，点了拦不住，所以没有这一项。

「不对 / 不再提醒」那一组的语义（主按钮不能是否定项、「知道了」垫底）由 `claude/fix-negative-only-options` 落实，本文只对齐入口位置。

### 3.8 主动卡上的字只来自模型，只固定留一个结构化操作「不再提醒」（11-17，覆盖 3.7 里「卡上的按钮删掉」一句）

用户 11-17 拍板：主动卡上所有按钮 / 选项的文字都由模型生成，卡上只保留一个固定的结构化操作「不再提醒」（把这一类提醒关掉）。落实：

- **主按钮和次要按钮（`button` / `dismiss`）的字**：只用判断那一步模型写的 `button` / `no`；`proactive_exits._from_offer`、`proactive_triggers` 里 `no` 为空时不再补「不用了 / Not now」，没有次要按钮就不画。相册视频不再有专属的卡文案：看到了 / 说 / 做法 / 按钮都由判断模型写，没写出确认按钮就不出卡。
- **「不再提醒」**：复用现有结构字段 `mute: {label}`（`ProactiveExits._out`，`_mutable` 的卡才有）和 `proactive.card.act(action=mute)`，没有新字段、新 rpc。文字走界面文案表：Core 的 `locale.STRINGS["proactive.mute"]`（`proactive_dont.MUTE_LABEL` 取它，消息 `⋯` 菜单、设置里「你说过不要的事」那一行同一份）；web 用 `tr('不再提醒')`（`en.ts` 有英文），Android 用 `pd_mute`（cn / global 各一份）。端上看 `mute` 有没有值决定画不画，不看文字。
- **画在哪**：主动卡上（web `ProactiveCard`、Android `ExitItemBody`）和「主动发现」列表里各一个文字按钮；消息的 `⋯` 菜单里仍有同一项（入口不变，调 `proactive.mute`）。选项卡上依旧不放。
- **第二轮（`claude/cards-all-model-text`，用户 11-17 再次强调：选项卡、卡片按钮没有任何固定文案，都交给模型，最多在提示词里写常见回答倾向）**：上一轮留下的 Core 兜底字全部去掉，按钮的**动作**（`action`）仍是结构化的，**字**只来自模型写的字段，没写的按钮不显示。
  - `ack`「知道了」/ 次要「不对」（`ACK_LABEL / WRONG_LABEL` 删除）：`notice` 的字用判断那一步的 `button` / `no`（`no` 只在引用了具体 claim 时才用）；没写 `button` 就没有主按钮，次要按钮也不单独出。
  - `suggest` 的「就这么办」兜底删除：`button` 没写就是只有文字的建议。
  - `open`「打开」：判断那一步在 `exit=done` 时写 `button`（打开那份成果的一句），存进工作单 `brief.button`，`ProactiveExits._from_work` 用它；没写就没有按钮。`proactive.card.inject` 的 `button` 同理，不再默认「打开」。
  - `last_step` 的「替我做最后一步 / 不要」（`locale.STRINGS["last_step.button" / "last_step.dismiss"]` 删除）：`goal.loop_finish` 新增可选参数 `button`、`no`（提示 `loop_round_handoff` 让接过来的目标自己写），存进 `loop_state.last_step`；卡和目标页（`goals.get/list` 的 `loop.last_step.button / no`）都用它，没写就没有按钮。`last_step.text` 也不再写「在目标页点…」。
  - `undo` 的「撤销」、「接着跟」、`retry` 的「重试」、`fix` 的「去设置 / 去看看」：这些是系统自己发的通知（跟进建好了、模型连不上、通知读取没开…），出卡时没有模型，文字删除，卡上不画按钮，只留正文；动作（`undo` / `retry` / `fix`）和接口不变，用户直接在聊天里说一句即可。`missed()` 正文里的「点重试」同步改成「跟我说一声」。
  - 一组选项必须有肯定项：主按钮没有字时，次要按钮不单独出（`ProactiveExits._out` 里 `dismiss` 置空）；`mute`（不再提醒）是结构化操作，照旧。
  - 端上：web `ProactiveCard` / `DiscoveryWindow` / `LastStepBar`、Android `ProactiveDiscovery` / `GoalParts.LastStepBar` 只在按钮有字时才画；旧主动产出行（`fromWork`）和点子行（`fromIdea`）本来就没有模型写的字，窗口里不再画它们的主 / 次按钮（点子在详情页里开始）；macOS 的卡走 web 视图，原生只有系统弹窗，没动。
  - 提示词：常见回答倾向写在 `blocks/shared/presentations.md`（卡上按钮同选项）和 `steps/proactive_judge.md` 的 `button` / `no` 说明里；`blocks/proactive_delivery/present.md` 已经正好 923 字，没动。

### 3.8 文案原则

按 `docs/design/glossary.md`：不出现 token / 中继 / Core 等；选项是用户口吻、动词开头、点明对象，**不写说明性句子**；每组至少有一个肯定项；不写隐私 / 同意类文案。选项文字由模型按用户的语言写（`i18n.lang_instruction`）。

### 3.9 各端渲染一致性

补出的卡就是普通 `option` 卡，端上和模型自己给的选项卡走同一个 `OptionCard`（web 与 Android 一致；样子见 §7）。「⋯」菜单里的这一项：web（`MessageActions.tsx` 的 `MsgActs.mute`）与 Android（`MessageActions.kt` 的 `mute`）一致。

## 4. 证据（备用服务器 `pam.db`，`mode=ro`，只统计类型 / 有无选项 / 来源数，不取聊天内容）

- **11-16 00:09 那条**：`origin=proactive`、`category=coldstart`（每日两问），前一步只调了 `memory`；正文末尾的 token 指向 11-15 23:20 另一条消息（`category=goal`）上的一张卡，该卡 `message_id` 是那条旧消息 → `bind` 挂不上；`asks_decision` 看最后一句（「以后…那台。」）为 False，`_ASK` 没命中，兜底没触发；即使触发，默认两项「好，去办 / 先不用」也不是这道题的答案。
- **助手正文里 token 指向别的消息的**（库里全部正文带 token 的 279 个引用）：选项卡 20 个正常、5 个抄的是更早消息上的卡（占选项卡引用的 20%），另有 8 个指向不存在的卡。
- **问句有多少没带选项**（主聊天 + 旁聊里用户可见的助手消息 743 条）：末尾 300 字里带问号的 **100** 条；其中已带选项卡 5 条、带别的卡（主动卡 / 点子 / 简报…）16 条，**裸问句 79 条（79%；排除带别的卡的 84 条里占 94%）**。按来源：主聊天回复 25 / 26、旁聊回复 28 / 30、主动消息 26 / 44（主动消息兜底 11-15 才上线，这 26 条基本在它之前）。
- **改前的规则兜底（已删）估算**：是 / 否卡 65、确认卡 4、候选卡 1、不挂 9。现在这 79 条由选项模型逐条判断，卡的内容来自模型。

结论：「该出而没出」的主体是**聊天里的是 / 否问句没有任何兜底**（选择题只占 1/79，但它是用户看到的那条）；根因是规则只写在主动投递里、兜底只认问句收尾、旧 token 静默丢卡。

## 5. 改动与没做的

- 11-16 第一版（已被取代）：规则抠候选 + 写死默认。第二版（本版）：删 `option_infer.py`、`proactive_choice.py`；新 `option_agent.py`、`prompts/steps/option_agent.md`（注册 `options.agent`）；`agent._option_fallback` 与 `proactive_deliver.deliver` 改调 `option_agent.supply`；`policies/tools.toml [options]` 删两个 fallback 开关、加五个 agent 参数；提示词净字数不增；「⋯」菜单加「不再提醒」、卡上删掉。
- 没做：系统控制类固定按钮（重启后「接着做 / 不用了」、手机任务的问题按钮、`proactive_card` 的按钮文案由主动链路模型给、缺省「不用了」）没动，不是选项补全的范围；任务管理器本身不实现；「主动发现」列表里的 mute 按钮保留。

## 6. 需要产品拍板的

1. ~~补选项的等待上限~~ 已按推荐改：先发回复、选项稍后补（见 §3.4）。
2. **系统控制类固定按钮要不要也改成模型出**：重启后「接着做 / 不用了」、`proactive_card` 缺省的「不用了」是写死的短按钮，语义固定（继续 / 收起），不是在向他提问；现在保留。
3. **主动消息问「要不要办」用哪种卡**：`proactive_card` 还是选项卡。推荐：主动链路统一用 `proactive_card`，选项卡留给聊天里的提问；现状两种并存，本次不合并。
4. **「不对」先只算一句回答**（起一轮让模型去改，不自动撤回记忆）。

## 7. 选项卡的样子（11-16 Android 真机：选项看起来像两条普通消息）

用户在 测试手机（Familiar 0.3.9.76）主聊天里看到助手回复后面跟着两个灰色圆角块「好，发送出去」「先不发，我自己点」，看不出能点。`uiautomator dump`（只读）显示这两个是 `clickable=true` 的 `View`，没有「Familiar：」开头的内容描述，不是消息气泡、也不是用户消息；位置、宽度（屏宽 0.88）、圆角和填充色（`Muse.agentBubble` #E9EAEB）与上一条助手气泡完全一样。**它们就是选项卡（`OptionCard`）正常渲染的结果，数据和结构没有问题**：补出的选项和模型自己给的一样，作为 `option` 卡挂在同一条消息上（不是单独一条消息，也不在 meta 里），Android 按 `presentations` 读；手机任务相关的选项（`data.phone.run_id`）才会收进手机任务卡，这里没有。

根因是**样式**：选项卡用的是和助手气泡同一个填充色、同一宽度、同一侧，连续排在气泡下面，没有边框、没有强调色，用户只能当成消息。web 同样的样式，只是桌面上有悬停态和手型光标，手机宽度下同样看不出。

改法（web `.options .opt` 与 Android `OptionCard` 同步）：未选中 = 淡蓝底（`--accent-bg` / `Muse.accentTint`）+ 1px 蓝细边（`--accent-border` / `Muse.accentBorder`）+ 蓝字；选中 = 蓝色浅底 + 蓝边 + ✓（发送中转圈）；其余 40%、回复中置灰不变；点击区域、数据与点击语义（点了等于他说了这句话；`dismiss` 项只记一条用户消息）不变。

## 8. 聊天选项链路核对（claude/option-reliability，11-16）

范围只到「聊天里的选项」：数据结构 → 校验 → 补全 → 挂卡 → 渲染 → 点了去哪。主动卡出口、出行规则不在这里（归总负责人 `claude/proactive-reliability`）。不调模型做统计，结论都用代码位置和契约测试说话。

**线上现状（备用服务器 `pam.db` 只读，近 7 天主聊天 + 旁聊助手消息 793 条；是否「在问是非 / 选择」由本机模型粗标，只作量级参考）**：问是非 186、问选择 27，共 213；带选项卡 29（约 14%），带别的卡 48，其余约 136 条是裸问句。助手正文里抄了别条消息 token 的 18 条是问句。这是改前的数。

| # | 问题 | 代码位置（改前） | 处理 |
|---|---|---|---|
| 1 | 模型自己放卡与补全出卡**两套校验**，规则漂移：聊天里「跳过」补全路径标 dismiss、模型自己放的不标（点了会起一轮回复）；「skip」模型自己放被当拒绝词拒掉、补全放行；否定项顺序、重复、只剩否定项各管各的 | `builtin_tools._create_options`、`option_agent.clean` | **已修**：只留一份 `option_shape.shape`（strict=模型调工具，报错让它重发；非 strict=补全，丢掉违规项）；契约测试 `test_tool_and_agent_paths_shape_the_same` |
| 2 | 补选项等最多 8 秒才结束这一轮，高负载时回复被拖 / 超时没卡 | `agent._loop` 里 `_option_fallback` 在 `message_done` 前 | **已修**：回复和 `message_done` 先发，这一轮立即结束；补选项在后台任务里做，卡晚到几秒（`delta.presentation`），超时放宽到 20 秒；`options.agent_async=false` 可退回等它做完 |
| 3 | 模型抄旧 token：`bind` 只挂没挂过的卡，新消息没卡，库里正文却留着那个 token，下一轮历史里模型以为这条有卡、还会接着抄 | `presentations.bind` | **已修**：`bind` 顺手把挂不上的 token（卡在别的消息上或不存在）从这条消息的库内正文去掉；旧卡、旧消息不动；问句仍由补全兜住 |
| 4 | 触发词漏判：「要再试的话跟我说一声」「要…的话我可以…」没问号 | `option_agent._TRIGGER` | 已补（只决定要不要问模型，不产生选项文字） |
| 5 | 提示词四处规则对「聊天里能不能放跳过」说法不一：`tools/brief.md` / `tools/widget` 说聊天不加否定项，`DISMISS_RULE["chat"]` 允许「跳过」 | `prompts/tools/brief.md:17`、`tools/widget/__init__.py`、`option_agent.DISMISS_RULE` | 代码侧以 `option_shape` 为准（聊天只留「跳过」且只收起）；提示词文字未改，**留给总负责人统一** |
| 6 | 系统控制类卡自己写死文案、各自建卡、不走形状规则：手机任务问题按钮 `[:40]` 截断、重启说明「不用了」最后一项标 dismiss | `phone_use.py:1827`、`agent.py:1191` | 未动（不是模型出的回答类选项，见 §5「没做」） |
| 7 | 端上不区分 dismiss 的外观，语义全在 Core（`rpc._card_send` 选中后查 `dismiss`） | `rpc.py:_card_send`、web `Cards.tsx` / Android `ChatCards.kt` | 保持，不改 |
| 8 | 主动投递的补选项（`proactive_deliver.deliver`）同走 `supply`，但是在回合外，不受上面 #2 影响，也没有「旧 token 去掉」之外的单独逻辑 | `initiative/proactive_deliver.py` 的 `deliver`（原 `proactive.py:1689`） | 未动，归总负责人的主动卡出口 |

## 9. R3：选项与「是否在问」改走模型（claude/unify-options，11-16 晚）

按 UNIFY-SPEC：凡「理解自然语言」的事交给模型，不用词表 / 正则。本次删掉的旧规则：

| 删掉的 | 原来 | 现在 |
|---|---|---|
| `option_agent._TRIGGER` / `should_check` | 词表扫结尾 300 字决定要不要问选项模型 | 没带卡就问模型，由 `need` 决定；只剩空正文 / 简报 / 已有选择卡的结构闸；再由 Tier 3 静默闸（§3.3.1）定该不该出 |
| `DISMISS_RULE` + `dismiss` 标记 | 提示词教模型给「先不用 / 跳过」标 dismiss，点了只收起 | 没有标记；`presentations.create` 丢掉任何 `dismiss` 字段；点哪个都是他说的一句话 |
| `policies/tools.toml decline_patterns`、`builtin_tools._decline_re`、`option_shape.SKIP` | 整项匹配「不用 / 算了 / 先这样 / 没事…」就拒绝建卡 / 当拒绝类收起 | 删；形状只数个数、量长度、去重 |
| `agent._asks_user`（问号结尾） | 回复以问号结尾就不自动续跑清单 | 放了选项卡就不续跑；其余由模型把等他答复的项标 blocked |
| 四处提示词的不同说法 | `brief.md` / `tools/widget/` / `DISMISS_RULE` / `presentations.md` | 只写在 `presentations.md` 一条；其余指向它或原文引用 |

没动：`agent.py` 重启说明里写死的「接着做 / 不用了」（系统控制按钮，仍带 `dismiss` 但卡出口会丢掉它，所以点「不用了」现在会起一轮回复）；`proactive_delivery/present.md`、`shared/workflows.md` 里关于选项的句子；`rpc.py` 的旧 dismiss 分支；`proactive_exits.py`（R1）。
