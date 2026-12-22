# 卡片系统：分类、登记、路由

聊天、动态、目标页、通知里出现的每一种卡，都在 Core 的一张登记表里（`core/src/pam/chat/cards.py`）。端上按登记表对组件，模型只交结果、由程序按路由出卡（第 2 步），动态只是卡能出现的一个地方（第 3 步）。

## 分类

| 分类 | 是什么 | 谁出 | 卡种 |
|---|---|---|---|
| action 动作 | 一件事走到要他在场的那一步 | 只由程序在那一步出（trigger=program），模型不能建、不能改状态、不能绕过 | browser_task、workflow_run、approval、pay、phone、login |
| result 结果 | 做出来给他看的东西 | 模型交结果，按路由出卡（trigger=route） | letter、generic_list、external_link、local_map、image、file、html_widget |
| choice 选择 | 要他挑一个才往下 | 模型或程序兜底；每条消息最多一组、放最后、不替他选 | option、image_picker |
| proactive 主动 | Familiar 自己发现、自己做了的 | 主动性链路（pro-card） | idea、proactive_card、proactive_work（旧，只为老消息） |
| navigation 导航 | 带他去别处 | 主动投递按候选来源挂 | navigation |
| feed 动态 | 动态页的一条 | 动态生成管线 | feed_unit |

过程展示（工具步骤、思考）不算卡，归 ui-trace；通知是卡出现的一个位置，不是卡种。

## 登记表

每一行（`cards.Card`）：

- `kind`、`category`、`trigger`（program / route / pipeline）
- `store`：数据存在哪（presentations / approvals / phone_card / login_requests / units）
- `fields`：数据字段；`surfaces`：能出现的地方（chat / feed / goal / notify）；`actions`：支持的操作
- `created_in`：允许建这种卡的 Core 源文件；`web` / `android`：组件（`文件:符号`）；`owner`：负责的包

`presentations.KINDS` 由登记表导出（store=presentations 的那些），没登记的 kind `presentations.create` 直接拒。

各包的卡（pay / pay-flow、phone-speed / phone-fix、pro-card、ui-look、浏览器、工作流、频道）只登记，触发方式和数据由各包自己管；字段改了由 owner 改登记行。

### 守着它的测试（core/tests/test_cards_registry.py）

- 扫 Core 源码里所有建卡的地方（`presentations.create("…")`、模块级 `KIND` 常量、直接 `INSERT INTO presentations / approvals / units`）：每一种都要登记，建卡位置要在 `created_in` 里，`created_in` 里的每个文件也确实在建它。
- 每张卡在 web 和 Android 都找得到登记的组件；web `Cards.tsx` 的分支、Android `SUPPORTED_PRESENTATIONS` 覆盖所有聊天里的卡种。
- 动作类：`trigger` 只能是 program；模型的卡片工具模块（widget_tools / builtin_tools / product_tools）不能建动作卡、不能写审批表；`widget.state` 改不了动作卡的状态（读可以）。

## 结果路由（第 2 步）

模型用 `widget.result`（旧名 `result.deliver`）交一份结果并说明 `shape`，程序查 `policies/output.toml [route]`、以产出偏好为输入选卡（`pam/chat/result_route.py`）。表可热改，`~/.pam/design/policies/output.toml` 只写要改的行；表里的卡必须是登记过的结果卡（测试守着）。

| shape | 卡片和网页 | 文档 |
|---|---|---|
| points 结论、要点 | 简报卡 | 简报卡 |
| compare 对比、评估 | 带表格的简报卡 | 带表格的简报卡 |
| checklist 可逐条处理的事 | 清单卡 | 清单卡 |
| links 一组网页 | 清单卡（外链项） | 清单卡 |
| link 一个网页 | 链接卡 | 链接卡 |
| report 长报告 | 简报卡 + 全文网页 | Word 文件卡 |
| deliverable 要下载、转发、打印的 | 文件卡（`route.file_format`，默认 docx） | 文件卡 |
| places 地点 | 地点卡 | 地点卡 |
| images 图片 | 图片卡 | 图片卡 |
| interactive 小工具、图表 | 内嵌网页卡 | 内嵌网页卡 |

- 给了 `format`（他点名的格式）一律按 deliverable 出文件卡；文件正文由要点、表格、全文、来源拼成 Markdown 交给 `artifact.create_file`。
- 旧卡片工具 `widget.letter / list / link / map / image / html` 不再下发给模型（动作表、说明、短说明里都只有 `result`，同一件事只教一种调法；`tools.Action.hidden`），历史会话和已有技能里的调用照常能调：先按内容认 shape（带全文 body_md 是 report，带表是 compare，只有要点是 points；清单项全是网址是 links，否则 checklist），再走同一张表。默认偏好下出的卡和以前一样；「文档」偏好下长简报改出 Word。
- 卡的受众限制照旧：清单、链接、地点、图片卡只在面向他的会话里出，子 agent 交这几类会报错。
- 已有消息里的卡不受影响，照旧显示。

## 聊天和动态同一套卡（第 3 步）

动态只是卡能出现的一个地方。简报卡、文件卡挂到他看得到的消息上时（`presentations._attach` 发 `delta.presentation`），`pam/feeds/feed_output.py` 按 `policies/output.toml [feed]` 决定进不进动态：

- 进：聊天里的长报告（交结果时 shape 说是 report 的简报，卡上记着 `shape`）；定时任务、事件触发、持续推进的目标、主动产出做好的简报和文件。短简报不进。
- 一份产物只一条：改了新版本重交、改名只更新原来那条并挪到新消息；删产物、删那条消息、删那张卡都收掉；产物从回收站恢复时放回来。
- 设置 › 外观「做好的结果同步到动态」（`output.prefs` 的 `feed_sync`，默认开）关着、或动态模块关着，一律不出；动态模块关着时设置里也不显示这个开关。
- 「为什么给我看这条」写来历（聊天里你让我做的 / 定时任务「…」的结果 / 目标「…」/ 我主动做的）。
- 动态条目带 `card`（`feed_output.card_of`，见 proto/CONTRACT.md `feed.list`）：卡种、产物、来自哪个会话哪条消息。web（`components/FeedOutputActions.tsx`）和 Android（`ui/FeedOutput.kt`）按它在卡片底下出「打开全文」「回到对话」。

卡片外壳的样子归 ui-look 的 FeedCard（web `components/FeedCard.tsx`、Android `ui/feed/FeedCard.kt`）：我这边只出数据（`card`）和两个操作，FeedCard 合进来后两个按钮放进它的底栏槽，不另做样式。

点卡上的按钮 / 选项等于什么，登记表里每个卡种有 `click`：say（他说了那句话）/ act（调这张卡自己的接口）/ open（只是打开）。选项体系的盘点、何时必须出选项、兜底和点击语义见 [options.md](options.md)。

## 出现位置

| 分类 | 聊天 | 动态 | 目标页 | 通知 |
|---|---|---|---|---|
| 动作 | 发起那条消息下 | — | loop 在等他时一行入口 | 卡在他身上才推 |
| 结果 | ✓ | 长报告、定时任务 / loop / 主动产出的结果（第 3 步，policies/output.toml [feed]） | 属于这个目标的（goal_id） | 定时任务结果站内 |
| 选择 | ✓ | — | — | 等他选 |
| 主动 | ✓ | 主动产出 | 挂到目标的 | 按主动消息规则 |
| 导航 | ✓ | — | — | — |

## 迁移

1. 统一登记（本文）：登记表、KINDS 由它导出、扫描测试。老行为不变，唯一收紧的是 `widget.state` 不能写动作卡。
2. 结果走路由（见上）：`widget.result` + `[route]`，旧卡片工具内部走同一条路由，提示词和工具说明收短。
3. 聊天和动态同一套卡（见上）：动态条目带登记过的 `card`，做好的结果同步到动态，两端「打开全文」「回到对话」和设置开关。

## 不动的

- 动作类的触发时机和安全语义（审批、付款判定、手机任务、浏览器接管、登录确认、频道授权）。
- 主动卡的判定和链路；已有消息里的卡数据格式、`[[widget:…]]` token、选项卡的规则。
- 卡片视觉（pi-look / ui-look）、过程展示（ui-trace）、排队（ui-queue）。
