# reactions.ui：消息操作菜单、心情、引用的界面约定

负责：B:react-ui。完整规格与来源：内部规格文档（未随仓库发布）（条目编号 RU-*）。存储、模型何时回心情 / 引用、`policies/reactions.toml` 归 B:react-core（`docs/design/reactions.md`）。

本模块没有 prompt、没有 policy。下面的常量都是客户端常量，不影响模型行为，改了要发版，所以不进 `policies/`。

## 入口在哪

| 入口 | web | Android |
|---|---|---|
| 宽屏悬停栏（Familiar：心情 · 回复 · 复制；用户：复制 · 回复） | `web/src/components/MessageActions.tsx` `MessageShell`，栏在气泡旁边、垂直居中，气泡给栏留 `--msg-rail-w:148px` | 不做（RU-A2） |
| 窄屏 ⋯（聊天区 ≤480 进、≥496 出） | 同上，`useCompact` | — |
| 右键 / ContextMenu 键 / Shift+F10 | 同上，`onContextMenu` / `onKeyDown`；有选中文字时不拦截 | — |
| 长按：压暗只露气泡可见部分，上方心情胶囊、下方菜单卡 | 同上，`openFocus`（触屏，700ms，移动 >6px 取消） | `ui/MessageActions.kt`（系统长按时长） |
| 菜单内容：时间行 → 快捷心情（只 Familiar 的）→ 回复 → 复制 | `MenuCard` | `MessageActions.kt` |
| 快捷 6 个 + 完整选择器（8 类，无搜索） | `components/ReactionPicker.tsx` | `ui/ReactionPicker.kt`（底部弹层） |
| 心情徽标（Familiar 气泡上我点的可撤销；我气泡上 Familiar 回的不可点） | `components/ReactionBadge.tsx` | `ui/ReactionBadge.kt` |
| 引用：预览卡、眉标 + 引用条、点了跳回 | `components/ReplyContext.tsx` | `ui/ReplyContext.kt` |
| 卡片 / 图片 / 用户附件的操作（心情、回复；附件另有删除） | `MessageShell`（图片、附件用 `wide`） | `ChatCards.kt` `PieceActions`（长按 + TalkBack customActions） |
| 双击 Familiar 气泡切换 ❤️ | 不做 | `ChatMessage.kt` `Bubble` |
| 滑动即回复（向右拖过 56dp） | 不做 | `ChatMessage.kt` `Bubble` |
| 选择文本（长按菜单，全屏弹层可部分选中） | 不做（web 直接拖选） | `MessageActions.kt` `SelectTextDialog` |

操作只有 心情 / 回复 / 复制（Android 长按菜单另有「选择文本」，两端菜单末尾有「删除」）。重试、有用、没用都删了；发送失败的「重发」保留（那是补发）。

## 常量在哪个文件

- `QUICK_REACTIONS`（👍 ❤️ 😂 😮 😢 🙏）、`EMOJI_CATEGORIES`（8 类约 400 个，Unicode 14 以内）、窄屏阈值、长按参数：web `web/src/lib/reactions.ts`，Android `ui/Reactions.kt`。两端各一份、内容必须一致，`core/tests/test_reactions_ui.py` 比对。
- 快捷心情托盘以 Core 为准：`core.status.reactions.tray`（按 `policies/reactions.toml` 的 `user.tray` 下发，CONTRACT「客户端不写死」），`QUICK_REACTIONS` / `Reactions.QUICK` 只在 Core 没下发时兜底；`core.status.features.reactions=false` 时两端都不出心情入口（web `TrayCtx`，Android `Reactions.tray` / `Reactions.on`）。
- 气泡最大宽只有一处：web `styles.css` 的 `--bubble-max`（宽屏 min(600px,85%)、≤760 为 88%，再扣操作栏宽），Android `ChatMessage.kt` 的 `BUBBLE_MAX`。
- 一条消息只有一个悬停栏（正文有就在正文上，否则在第一个非选项条目上：卡片、图片或用户附件）；心情徽标挂在这条消息的最后一项上。
- 删除规则两端同一份：web `lib/reactions.ts canDeleteMsg`、Android `ChatLogic.canDelete`（稳定 id、不在流式、没失败、有正文或用户附件、没挂选项卡）；入口在正文气泡和用户附件上。
- 改列表：两端同时改，跑一次上面的测试。

## 行为约定

- 每人每条最多一个心情：点同一个撤销，点别的替换（`nextReaction`）。先改界面，再调 `messages.react {message_id, emoji|null}`，以返回的 `reactions` 为准；失败回滚并提示「没能留下心情，稍后再试」。连点时上一个请求没回就只改本地，回来后补发最终值。离线时排队，重连后补发。
- 用户只能给 Familiar 的消息点心情；流式中、本地未送达、合成 id 的消息不出心情和回复。
- 引用：`chat.stream` 带 `reply_to: <message_id>`，正文只放用户打的字，不再拼 `> `。旧消息正文以 `> …\n\n` 开头的照样画成引用条，但不可点。
- 这条有引用、自己只有卡片 / 图片 / 附件时，眉标和引用条照样画。只发附件时摘录是文件名用「、」连起来（与 Core `att_names` 同）。
- 悬停栏、⋯、右键打开的胶囊和菜单上下夹在聊天列表（`.thread`）可见区里，与长按、Android 同。
- 跳转：滚到居中，闪 2 秒；不在已加载范围先往前翻页。找不到提示「这条消息已不在聊天记录里」。
- 复制：Familiar 的去 markdown 记号（列表写「• 」），web 另写 `text/html`；用户的复制原文。

## 和 react-core 的字段对应

| 客户端用 | 字段 |
|---|---|
| 点心情 | RPC `messages.react {message_id, emoji\|null}` → `{reactions:[{by, emoji}]}` |
| 实时更新 | 事件 `message.reaction {session_id, message_id, by, emoji\|null, reactions}`，`reactions` 整组覆盖 |
| 首屏 / 翻页 | `chat.history` 每条 `reactions`；引用了别的消息时 `reply_to:{message_id, role, excerpt, missing?}` |
| Familiar 的引用 | `delta.message_done.reply_to`（对象） |
| 发引用 | `chat.stream` 的 `reply_to` |

客户端只把**对象**形状的 `reply_to` 当引用；旧 Core 的字符串 `reply_to`（本轮对应的用户消息）一律忽略。字段名以 react-core 合并后的 `proto/CONTRACT.md` 为准，差的地方改 web `web/src/lib/reactions.ts` 的 `quoteOf` 和 Android 对应函数。
