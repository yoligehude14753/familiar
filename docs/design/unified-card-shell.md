# 统一卡片形态：盘点与设计（阶段一、二；阶段三待主会话确认）

| 项 | 值 |
|---|---|
| 分支 | `claude/feat-unified-card-shell`（推 私有仓库） |
| worktree | /Users/alice/Documents/pam-unified-card |
| 基准 | pam-release-040 当前本机 HEAD `3a95fc5a839e71305762e3b56e369bf1b6035a9e`（该提交本身是对 bb129a6db「不再提醒从主动卡删掉」的 Revert，所以基线上主动卡仍有「不再提醒」按钮 + ⋯ 菜单一份） |
| 仓库内副本 | docs/design/unified-card-shell.md（同内容，随分支提交） |
| 不做 | 不合并不发版（0.4.0.3 的事，不进 0.4.0.2）；没动 release-040；没碰手机 / 主服务器 / 线上 Core；没用 git stash / 强推 |
| 证据说明 | 下面「盘点」全部来自读代码（文件与行为在表里写了位置）；**没在真机上操作过**。凡标「推断」的未验证，阶段三第一步写测试验证 |

## 0 用户的话 → 要解决的三件事

1. 主动卡没有可见的「…」菜单。
2. 主动卡的形态和其他卡不一样，所以也删不掉（用户视角）。
3. 「不再提醒」放进「…」，不要例外；不要为补缺口另搞一套（打补丁、后续迭代难）。

## 1 盘点

### 1.1 每种「卡 / 气泡」三端形态对照

三端：Android（Compose）、web（React；Mac / Windows / iPhone 的壳都加载 web，所以 macOS 随 web）。

| 卡 | Core 数据（存哪 / kind / 关键字段） | web 外壳 | Android 外壳 | 主操作区 | 可见「…」 | 长按 / 悬停菜单 | 能删 | 能「不再提醒」 |
|---|---|---|---|---|---|---|---|---|
| 主动卡 `proactive_card` | presentations；`data.items[]`= `_out`：`item_id, exit, seen, did, button{label,action}, dismiss{label}, mute{label}\|null, muted, status, progress, file…` | `Chat.tsx CardShell → MessageShell`（`ProactiveCard.tsx`，卡内无菜单） | `ChatCards.kt PieceActions` 包 `ProactiveDiscovery.kt ProactiveExitCard` | 模型写的主按钮、「不用管」(dismiss)；**卡上另有固定按钮「不再提醒」**（`it.mute` 有值才画） | **无**（web 只有悬停 / 窄屏 ⋯ 栏，触屏常显心情/回复/复制栏但那是消息操作；Android 只能长按，没有任何可见入口） | web 右键 / 长按、Android 长按：心情 / 回复 / 删除 /「不再提醒」(`label.mute`) | 能（messages.delete + presentation_id；这条消息就是为卡发的则整条删；`card_in_progress` 不拦它）。用户感觉「删不掉」= 没有可见入口 + 想到长按的人很少 | 三处：卡按钮、菜单里 `proactive.mute(message_id)`、发现列表按钮 |
| 审批卡 `approval` | **approvals 表**（不是 presentations）；`approval_id, tool, card{channel, recipient_display, headline, category, fields, option_labels…}, status, scope, expires_at` | `Chat.tsx:587 ApprovalDelete 包 ApprovalCard`：自己的右上 ⋯ | `ApprovalCards.kt ApprovalDeletable`：自己的 DropdownMenu ⋯ | 按槽位的选项（`options[].label` 由出选项入口取） | **有，但仅「已结束」的卡**（`canDeleteApproval = status != pending`，web `lib/approvalDelete.ts`、Android `ApprovalCards.kt:395` 各一份） | 无（不走 MessageShell；没有心情/回复） | 已结束的能（`approvals.delete`，事件 `approval.deleted`）；待批不能 | 无 |
| 手机任务卡 `phone` | phone_card（嵌在 tool_progress.phone，不进 presentations）；`run_id,status,ask{question,options},approval,handoff,queue` | `PhoneCard.tsx`，**无 ⋯、无外壳菜单** | `PhoneCard.kt` 同 | 选项（走 `chat.option.select` 的 `data.phone`）、批准、接管、停止 | 无 | 无（`phone-slot` 不在 MessageShell 里） | 只能删它所在的整条消息（`messages.delete`，先停任务） | 无 |
| 付款卡 `pay` | 嵌在手机任务卡里（`stage, merchant, amount, items, button`） | `ApprovalCard.tsx payCard` | `PayCardView.kt` | 付款 / 不付 | 同审批卡（一旦落成 approvals 行才有） | 无 | 同审批卡 | 无 |
| 选项卡 / 询问卡 `option` | presentations；`prompt, options[{text, option_id}]`，state `selectedIndex/Text` | `Cards.tsx OptionCard`，包在 CardShell | `ChatCards.kt OptionCard` | 一组竖排胶囊 | 无 | 同主动卡（但 `option` 不能单删，`UNDELETABLE_CARDS=['option']` 三处各写一份） | 卡不能单删；所在消息：非主动来源且有选项时 `canDeleteMsg` 为假 | 无（`label.mute` 只在 Familiar 自己起头的消息上有） |
| 清单卡 `generic_list` / 图片选择 `image_picker` | presentations | `Cards.tsx ListCard` / `WidgetCards.tsx` | `ChatCards.kt` / `WidgetCards.kt` | 点一项 = 他说一句话 | 无 | 同上 | 能 | 无 |
| 点子卡 `idea` | presentations；`idea_id,status,show_do_it_button` | `IdeaRow.tsx`（chat 内同 CardShell） | `ChatCards.kt IdeaChatCard` | 开始做 | 无 | 同主动卡 | 能 | 无 |
| 目标 / 任务进度、最后一步 | 目标页 `goals.get/list`（`loop.last_step.button/no`）；聊天里是普通消息 + `label` | `GoalParts.tsx LastStepBar` | `GoalParts.kt` | 模型写的 button / no | 目标详情自己的 GoalMenu | — | 目标可删（`goals.delete`），最后一步条不能单删 | 无 |
| 定时任务确认卡 | **审批卡的一种**（`cron.add/update` 走 `outside_ask`，`sentinel.outside_card`），`card.headline/category/fields`（`tasking/schedule_card.py`） | 同审批卡 | 同审批卡 | 允许 / 拒绝 | 同审批卡（已结束才有） | 无 | 同审批卡 | 无 |
| 文件卡 `file` | presentations | `FileCard.tsx`：**自己的 ⋯ 菜单**（预览/下载/版本/分享/删除，删除走 `CardDeleteCtx`→同一个确认框） | `FileCard.kt` 同 | 打开 | **有** | 有 | 能 | 无 |
| 工作流卡 `workflow_run` | presentations | `WorkflowCards.tsx`（无 ⋯） | `Workflows.kt:353` 自带 ⋯ DropdownMenu | 停止 / 打开 | web 无；Android 有（不是同一个组件） | — | 运行中不能删（`card_in_progress`） | 无 |
| 遗忘预览 `forget`、功能开关 `module_switch`、浏览器任务、设备确认 `login` | presentations 或 login_requests | 各自组件，无 ⋯ | 各自组件，无 ⋯ | 各自 | 无 | 同主动卡（presentations 里的） | 遗忘预览未点前不能删 | 无 |
| 发现窗口 / 目标页「Familiar 主动做的」列表条目 | `proactive.discover.list` → 同一份 `_out` Item；web `DiscoveryRow`（`DiscoveryWindow.tsx`）、Android `DiscoveryItemRow` / `DiscoveryRow` | 条目是 `dw-item`，**不是卡外壳**；按钮：主 / dismiss /「不再提醒」 | 同 | 主、不要、「不再提醒」 | **无**（列表页没有菜单） | 无 | **不能**（没有入口；Core 也没有「删一个发现项」的方法——discover.list 过滤的是 `status='new'`，只能「不要」收起） | **有，只此一处靠按钮**（=补缺口：列表页没有菜单所以把按钮摆出来） |
| 动态页单元 `feed_unit` | units | `Feed.tsx` 自己的 ⋯（`u.deletable`） | `FeedScreen.kt` | 讨论 / 回聊天 | 有（deletable 时） | — | 能（`feed.unit.delete`） | 无（feed 有自己的 `feedstream.prefs`） |

### 1.2 「操作」入口的实现数（同一件事现在有几个口）

| 操作 | 现在的实现 | 数量 |
|---|---|---|
| 删这张卡 | `messages.delete(+presentation_id)` / `approvals.delete` / `feed.unit.delete` / 工作流自己的 delete / 目标 `goals.delete` | 5 个 RPC、3 个事件（`message.deleted` / `presentation.deleted` / `approval.deleted`） |
| 「能不能删」的判断 | Core：`sessions.delete_card`（`undeletable_cards` + `card_in_progress`）、`approvals.delete`（status）；web：`reactions.ts canDeleteMsg/canDeleteCard`、`approvalDelete.ts`；Android：`ChatLogic.canDelete/canDeleteCard`、`ApprovalCards.canDeleteApproval` | **Core 2 份 + web 2 份 + Android 2 份**，端上只能靠硬编码猜 |
| 不再提醒 | 卡按钮 `proactive.card.act(action=mute)`；列表按钮同；菜单 `proactive.mute(message_id)`；Core 里 `_mutable`、`card_mute`、`mute_any`、`mute_message` 四个函数；两个渲染字段 `item.mute{label}` 与 `label.mute{label,done}` | 3 个入口、2 个方法、2 套渲染字段 |
| 菜单项集合 | web `MsgActs`（react/reply/copy/delete/mute…）、Android `MessageActionsOverlay`（同）、审批卡自带 ⋯、文件卡自带 ⋯、工作流自带 ⋯、目标页自带 GoalMenu | 6 套菜单组件，没有一个由 Core 声明 |
| 答复后卡失效（落库收口） | 审批：`approval_decide.apply`（已合入）；主动卡：`proactive.card.act → ProactiveExits._finish / accept / decline / _mute`；手机任务：`phone_use._close_card`；选项：`chat.option.select` 标 `selectedOptionId`；清单 / 图片：`chat.list.select` / `chat.image_picker.select` | 每类一个出口，**各自内部是单出口**，不是要合并的对象（见 3.4） |

### 1.3 「形态不统一导致的例外」清单

| # | 例外 | 位置 | 为什么是例外 |
|---|---|---|---|
| E1 | 主动卡 / 选项卡 / 点子卡等 presentations 卡**没有可见 ⋯**，菜单只能长按（Android 完全不可发现） | `ChatCards.kt PieceActions`、`Chat.tsx CardShell` | 菜单是「消息的附属手势」，不是卡外壳的一部分 |
| E2 | 审批卡单独一套 ⋯ + 仅已结束才出现 + 不走 MessageShell | `ApprovalDelete.tsx`、`ApprovalCards.kt ApprovalDeletable` | 数据在 approvals 表，外壳另起；于是同样叫「卡」，有的有 ⋯ 有的没有 |
| E3 | 手机任务卡、付款卡、定时任务（审批）卡没有任何菜单入口 | `PhoneCard.tsx/.kt` | 不在 presentations，漏掉了 MessageShell |
| E4 | **卡上固定按钮「不再提醒」**：Core `item.mute{label}` 专为让端上画这一个按钮存在；`_out` 里为它读 `proactive_dont` | `proactive_exits._out`、`ProactiveCard.tsx`、`ProactiveDiscovery.kt` | 按钮不是模型写的、也不是这类事的主操作，却占在主操作区，用户 11-20 说要放进 ⋯ |
| E5 | **发现列表里的「不再提醒」按钮**：列表页没有菜单，所以把按钮摆出来 | `DiscoveryWindow.tsx DiscoveryRow`、`ProactiveDiscovery.kt:437` | 补没有菜单的缺口（用户点名的例子） |
| E6 | 菜单里的「不再提醒」走另一套：`label.mute` + `proactive.mute(message_id)` + `mute_any / mute_message`，与卡上的 `item.mute` + `card.act(mute)` 同一件事两条路 | `msg_label.for_meta`、`ProactiveExits.mute_any/_message/card_mute` | 同一操作两个 RPC、两个字段 |
| E7 | 「能不能删」规则在端上各写（`UNDELETABLE_CARDS`、`status != pending`、`canDeleteMsg` 里 `proactive` 特判），Core 一份、端两份，互相可漂移 | `reactions.ts`、`ChatLogic.kt`、`approvalDelete.ts`、`ApprovalCards.kt`、`sessions.delete_card` | 没有单一事实来源 |
| E8 | 删除有 3 个事件（message / presentation / approval）、5 个方法；各端各接各的 | 上表 | 端上要为每类卡写一遍删除后的收起 |
| E9 | 列表条目（发现窗口 / 目标页）完全不是卡：没有外壳、没有菜单、不能删 | `DiscoveryRow` / `DiscoveryItemRow` | 同一个 Item 在聊天里是卡、在列表里是行，渲染两套 |
| E10 | 文件卡、工作流卡（Android）、目标页、动态页各有自己的 ⋯ 组件 | `FileCard`、`Workflows.kt`、`GoalMenu`、`Feed.tsx` | 每个自己造菜单 |
| E11 | `canDeleteMsg` 对「带选项的消息」特判：非主动来源不能删；主动来源能删 | `reactions.ts:143`、`ChatLogic.kt:306` | 规则为一类卡开了例外 |

（推断，阶段三先验证：删掉主动卡所在消息后，`proactive_exits` 行由 `forget` 钩子标 `expired`、不会在发现列表里复活；`delete_card` 对主动卡「卡就是整条消息」走 `delete_message`。）

## 2 设计：一个外壳、一个菜单声明

### 2.1 外壳（所有卡一样）

```
┌ 内容区（各类型自己的内容） ──────────── [⋯] ┐   ← ⋯ 恒在右上角；点它 / 长按卡 = 同一个菜单
│ 主操作区（该类型的选择 / 按钮）              │   ← 由模型（选项 / 按钮文字）或固定模板（审批槽位、付款）出
└──────────────────────────────────────────┘
```
- **外壳是唯一一份组件**：web 的 `CardShell`、Android 的 `PieceActions` 升级成 `CardFrame`：任何卡（presentations、approvals、phone、列表条目）都套它；类型只提供「内容区」和「主操作区」两个插槽。去掉 `ApprovalDelete` / `ApprovalDeletable` / 手机卡无菜单的特例，列表条目也套同一个外壳（紧凑样式），不再自己摆「不再提醒」按钮。
- 「…」可见常显（不依赖悬停 / 长按）；长按和右键仍保留，打开**同一个**菜单（心情 / 回复 / 复制这几项是端上本地消息操作，仍由 `MsgActs` 给，排在 Core 菜单项前后不变）。

### 2.2 菜单声明：Core 一个字段 `menu`

Core 给每张卡（每条 presentation、每个 approval、手机卡、Item）一个 `menu` 数组，**菜单有哪些项由 Core 决定，端上不再硬编码「能不能删 / 有没有不再提醒」**：

```json
"menu": [
  {"id": "mute",   "label": "不再提醒这类",   "done": false, "call": {"method": "proactive.card.act", "params": {"item_id": "pci_x", "action": "mute"}}},
  {"id": "delete", "label": "删除这张卡片",   "danger": true, "confirm": {"title": "删除这张卡片？", "body": "只从聊天里删掉这张卡……"},
                    "call": {"method": "messages.delete", "params": {"message_id": "m_x", "presentation_id": "wgt_x"}}}
]
```
- 项 id 取固定词表：`delete` / `mute` / `copy`(预留) / `details`(预留)；**文字（`label`、`confirm`）由 Core 按语言给**（现在审批卡的「删除」、卡菜单的「删除这张卡片？」在端上 i18n 里各一份，收口到 Core 文案表；沿用 `locale.STRINGS`）。
- `call` 是端上点了要调的**现有** RPC 和参数（端上不再认识「approvals.delete 还是 messages.delete」，只调 `call`；确认框由 `confirm` 驱动）。**不新增 rpc**。
- `enabled` 的类型规则只在 Core 一处（新 `chat/card_menu.py`）：
  | 类型 | delete | mute |
  |---|---|---|
  | 主动卡 / 点子卡 | 有（本身不拦） | 有（`_mutable` 的才有；`done` = 点过且生效） |
  | 选项 / 清单 / 图片选择 | `option` 无；其余有 | 无 |
  | 审批卡 / 付款 / 定时任务确认 | 已结束才有（待批不出） | 无 |
  | 手机任务卡 | 有（`messages.delete`，先停任务） | 无 |
  | 工作流 / 浏览器 / 遗忘预览 | 未结束不出（`card_in_progress`） | 无 |
  | 文件卡 | 有 | 无（文件卡自己的预览/下载/版本/分享项保留为 `extra`，见下） |
  | 发现 / 目标页列表条目 | 有（见 2.4） | 有 |
- 仍然是端上自己的东西（不进 `menu`）：心情、回复、复制、查看模型来源行；文件卡的预览 / 下载 / 版本 / 分享等**该类型自己的**动作项以 `menu` 里 `id:"extra:<name>"` 的形式也可声明，阶段三先不动（文件卡当前已经有 ⋯，先让它的「删除」项取 Core 的声明，其余保持）。

### 2.3 去掉的例外

| 例外 | 怎么没的 |
|---|---|
| E1、E3 | 所有卡套同一外壳，恒有 ⋯ |
| E2 | 审批卡用同一外壳；「已结束才能删」变成 Core 在 `menu` 里不给 delete（待批时） |
| E4 | 删 `item.mute` 渲染（卡主操作区不再画「不再提醒」）；按钮只留模型写的 button / dismiss。`_out` 里不再读 proactive_dont 来拼 `mute{label}`；改为 `menu` 里的一项 |
| E5 | 列表条目套外壳，「不再提醒」进它的 ⋯，删掉 `DiscoveryRow` 里的按钮 |
| E6 | `menu.mute.call` 统一指向 `proactive.card.act(action=mute)`（有 item 的）或 `proactive.mute(message_id)`（没有 item 的 Familiar 自己起头的消息，如目标推进的话）；`label.mute` 保留给消息标签（目标推进的话那类没卡的消息）——**这一类本来就不是卡**，保持原样，不作为卡例外 |
| E7、E8 | 删除可否由 Core `menu` 定；端上删掉三份判断；删除后的收起仍由 Core 事件驱动（`message.deleted`/`presentation.deleted`/`approval.deleted` 三个事件保留，端上已按它们收起，**不做本地先收起**） |
| E9 | 列表行就是外壳的紧凑样式 |
| E10、E11 | 阶段三不动文件卡/工作流/目标页/动态页自己的菜单组件，但文件卡「删除」改取 Core 声明；`canDeleteMsg` 的 `option/proactive` 特判由 Core 的 `menu` 取代（旧 Core 不带 `menu` 时端上回退到旧规则，见 2.5） |

### 2.4 一个出口（不另造）

- **答复 / 删除 / 静音只有一个出口**：菜单项点了只会调 `call` 里的现有方法，Core 侧落到已有的单点：审批 `approval_decide.apply`（决策）、主动卡 `proactive.card.act`（含 `mute`，内部 `ProactiveExits.act → _mute/_finish`）、手机卡 `phone_use._close_card`、删除 `sessions.delete_card / delete_message / sentinel.delete_card`。**不新增「统一动作路由」。**
- 菜单点击后卡的状态变化**只由 Core 事件驱动**（`proactive.card.updated` / `message.deleted` / `presentation.deleted` / `approval.deleted` / `approval.decided`）：端上点了只置「处理中」（菜单项禁用 + busy），等事件才收起，**不做本地先收起**（用户确认「就让 Core 来运行」）。这与已有的 `muteNow`「先收起」在**卡聊天里**不一样：阶段三把 `muteNow` 的本地先收起从聊天卡路径去掉（列表条目也走同一外壳，所以同样去掉）；「断线 / 超时补发一次」的 `send` 保留（幂等，不是本地改状态）。
- 删除一个**列表条目**（没有聊天卡的发现项，例如目标页的）：语义 = 「我不想看到这条」。落到现有 `proactive.card.act(action=no)`（收起、不记「不再提醒」，已有幂等语义），菜单里的 `label` 仍写「删除」，`confirm` 写清「只是从这里去掉」；**不新增删除发现项的 RPC**。这点是**需要主会话 / 用户拍板的开放项**（见 §5 Q1）。

### 2.5 数据结构与契约改动范围

只加字段，不改旧字段语义：
- `proto/CONTRACT.md`：新增小节「卡的菜单 `menu`」（上面的 schema + 类型表 + `call` 只能是已有 `owner` 方法 + 无 `menu` 的客户端回退规则）；`chat.history.presentations[]`、`approvals.list` / `approval.*` 事件里的 approval、`proactive.discover.list` 的 Item、手机卡（`delta.tool_progress.phone`）各加一行 `menu?`。
- `proto/methods.json` / `events.json`：**不新增方法 / 事件**（只改 returns 的字段说明时无需改，因为它们只列 returns 顶层键）；若 `contract_scan` 棘轮因返回字段键变化抖动，跑 `PAM_CONTRACT_WRITE=1 ci/contract_scan.py` 重新生成并在提交里解释。
- Core：新增 `chat/card_menu.py`（唯一的类型规则表 + `for_presentation / for_approval / for_phone / for_item`）；`chat_rpc` 的 `pres(...)`、`approvals_rpc` 的 list/事件、`proactive_exits._out` 调它；`locale.STRINGS` 加菜单文字（`card.menu.delete / delete.confirm.* / mute`）。`proactive_exits._out` 的 `mute{label}` 保留一版（旧客户端还在读它画按钮），文档标 deprecated，新客户端不读。
- 旧客户端遇到新字段：JSON 多出的键无害（Android `JsonObject` 取用、web 按字段读，均忽略未知键）；旧客户端没有 `menu` 渲染，行为与今天一致（卡上仍画 `item.mute` 按钮、审批卡自带 ⋯）——所以**要保留 `item.mute` 一版**。新客户端连旧 Core（无 `menu`）：回退到现有端上规则（保留 `reactions.ts` / `ChatLogic` / `approvalDelete` 里那三份规则**作为 fallback，标注「仅旧 Core」**，并加测试断言「有 `menu` 时不看 fallback」）。这是 0.4.0.3 的一次小版本，Core 与端同发，fallback 只为滚动升级期间。
- 迁移：无数据迁移（`menu` 现算，不落库）。

### 2.6 对已有测试的影响

| 测试 | 影响 |
|---|---|
| web `muteMenu.test.ts`（在 bb129a6db 上，已被 Revert，基线上没有）、`discovery.test.ts` muteNow 用例 | 基线只有 muteNow；muteNow 的「先收起」断言要改为「不先收起，等 Core 事件」；补发用例保留 |
| web `cardDelete.test.ts`、`approvalDelete.test.ts`、`reactions` 相关 | 规则迁到 Core；fallback 保留，测试改成「有 menu 听 menu，没有走 fallback」两路 |
| Android `DiscoverySendTest`、`ProactiveDiscoveryTest`、`ChatLogicTest`（canDelete）、approval delete 测试 | 同理两路；`muteCall` 保留（fallback / `menu.call` 解析复用） |
| Core `test_mute_this.py`、`test_proactive_*` 里 `mute` 有值的断言 | 保持（`item.mute` 保留一版）；新增 `menu` 断言 |
| Core `test_cards_registry.py`（登记表扫描） | 不变；加一条「每个 `Card` 要么在 `card_menu` 规则表里有一行、要么显式标 `no_menu`」，防漏 |
| `check_ratchets.sh`（`app.<属性>` 计数、dup、dead、契约扫描） | `card_menu` 尽量用现有 `app.db / app.presentations`，不新增 app 属性；契约扫描如抖动再 `PAM_CONTRACT_WRITE=1` |

## 3 阶段三计划（待主会话点头后再做；每步一个提交、每步可测）

1. Core：`card_menu.py` + locale 文案 + 接入 chat.history / approvals / phone / Item；`test_card_menu.py`（类型表逐类断言；去掉接入变红）。
2. 契约文档 + `PAM_CONTRACT_WRITE=1`（如需要）。
3. web：`CardFrame`（恒有 ⋯，读 `menu`，fallback 旧规则）；套到 presentations / 审批 / 手机 / 列表条目；去掉卡上「不再提醒」按钮和 `DiscoveryRow` 里的按钮；`muteNow` 去掉本地先收起；真渲染测试（`renderToStaticMarkup`/现有 `purify-stub` 方案）：每种卡都有 ⋯；主动卡无「不再提醒」按钮；菜单里有；点击只调 `call`、不改本地状态。
4. Android：`CardFrame`（可见 ⋯ + 长按同一个）；`ProactiveExitCard` / `DiscoveryRow` 去掉 `TextAction(pd_mute)`；解析 `menu`；纯函数测试（`CardMenuLogic` 解析 / fallback / 事件驱动）+ 源码结构测试（grep 式：卡组件文件里没有 `pd_mute` 的 TextAction、每个卡组件被 `CardFrame` 包）。
5. 去掉修复变红证明、`lint-imports`、`ci/check_ratchets.sh`、备用服务器 跑 Core 测试（本机 rsync `git ls-files` 增量到 `~/pam-remote-test/claude-feat-unified-card-shell/`，`-n 8`、`--basetemp`、nice，不动 final-*）与 Android 单测（JDK17/SDK 在 `/home/user/pam-android-build/tools`）。
6. CHANGELOG `[Unreleased]`（0.4.0.3）：一行「所有卡片右上角都有「…」，删除和「不再提醒」都在里面」；更新 `docs/design/options.md` §3.7/§3.8（把 11-17 的「卡上固定留不再提醒」和 11-20 的用户拍板合并写成「只在 ⋯」，列表条目一并）。

## 4 影响范围与风险

- 范围：Core（新模块 1 个，改 `chat_rpc`、`approvals_rpc`、`proactive_exits._out`、手机卡）、Android 卡组件 6~8 个、web 卡组件 6~8 个；macOS 随 web；iOS 同 web。
- 风险：
  1. 审批卡的外壳改动面最大（付款链路）。阶段三对审批卡**只改外壳（⋯ 来源），不改按钮行为**；加测试：待批卡没有 delete 项、点「允许 / 拒绝」仍走 `approval.decide`。
  2. 手机卡原先没有 ⋯：给它 delete 需确认「先停任务」文案（Core 已有 `messages.delete_preview` 的「还在做」行，沿用）。
  3. `menu.call` 是 Core 给的方法名：端上要白名单（只允许 `messages.delete / approvals.delete / proactive.card.act / proactive.mute`），防 Core 误给；测试覆盖。
  4. 旧 Core + 新端 / 新 Core + 旧端的滚动期：见 2.5；`item.mute` 保留一版。
  5. 本文第 1 节未经真机验证（用户在用手机，红线不动）。

## 5 需要主会话 / 用户拍板的开放项

- **Q1 列表条目的「删除」**：落成「不要」（`card.act(no)`，收起、可再来）还是新增真删除？我的建议：落成「不要」，不新增 RPC（不造新出口）。
- **Q2 手机任务卡要不要有 delete**：原来没有；建议有（同审批卡，已结束的才有，进行中不出）。
- **Q3 `item.mute{label}` 保留几个版本**：建议保留 0.4.0.3 一个版本再删。
- **Q4 基线 HEAD 是 Revert 提交**：这条分支基于 3a95fc5a8，也就是「不再提醒」仍在卡上；本任务的实现会把它收进 ⋯，与之前 bb129a6db 的做法不同点是：不再是只改两端，而是 Core 给 `menu`。若主会话希望沿用 bb129a6db 那个已 Revert 的改动里的 `muteMessageNow` / `sendMuteMessage`（断线补发），阶段三 cherry-pick 它们的补发部分。

## 6 账本

- 写过：本报告；`/Users/alice/Documents/pam-unified-card/docs/design/unified-card-shell.md`（同内容）；新建 worktree + 分支。
- 零接触：release-040（只读 git rev-parse）、手机、主服务器、备用服务器、线上 Core。
- 没跑测试（阶段一二只读代码 + 文档）。


## 7 实现状态（Core，0.4.0.3）与契约冻结

- **契约已稳定**：`menu` 数组项字段 `id / label / danger? / done? / confirm?{title,body} / call{method,params}`，固定词表 `delete` / `mute`，`call.method` 白名单 `messages.delete` / `approvals.delete` / `proactive.card.act` / `proactive.mute`。字段名不再改，只加不减（端上并行实现依赖它）。全文见 `proto/CONTRACT.md`「卡的 ⋯ 菜单」。
- 落地（`core/src/pam/chat/card_menu.py`）：聊天卡（`chat.history presentations[].menu`）、手机任务卡（`tools[].phone.menu`，已结束才有）、审批 / 付款 / 定时任务确认卡（`approvals.list` 与 `approval.*` 事件，待批为空，按钮仍是 `approval.decide`）、发现列表条目（`proactive.discover.list items[].menu`，删除 = `card.act(no)`）。审批与主动出口经注入（`Sentinel.menu_fn`、`ProactiveExits.menu_fn`，app_wiring 接）拿到它，不新增同层依赖。
- 没新增 rpc / 事件，`methods.json` / `events.json` 无需重新生成（`test_contract_sync` 通过）；`CONTRACT.md` 的审批卡行和新小节已更新。
- 一个出口：菜单只指向已有单点（`sessions.delete_card / delete_message`、`sentinel.delete_card`、`ProactiveExits.act / mute_any`）；卡怎么变只由已有事件推。`Item.mute`、`label.mute` 保留 0.4.0.3 一版。
- 已证实：删掉主动卡所在消息后，库里那一项仍是 `new`，但 `proactive.discover.list` 不再给它（`proactive_exits.list` 过滤 `gone == "deleted"`；`test_card_menu.py::test_proactive_card_menu_has_mute_and_delete_and_delete_does_not_resurrect`）。
- 测试：`core/tests/test_card_menu.py` 9 项；去掉 `chat.history` 里的 `attach_history` 变红 4 项。

### 7.1 推送事件带 menu（补）

直播里推来的卡也带最新 `menu`，卡状态变了事件里的 `menu` 同步刷新：`EventBus.enrich`（`app_wiring.bus` 接 `card_menu.enricher`）在 `emit` / `emit_ephemeral` 前给 `delta.presentation`、`delta.tool_progress.phone`、`proactive.card.updated` 补；审批事件本来就是 `Sentinel.view`，已带。字段形态不变。测试 `test_card_menu.py` 后半（15 项），关掉 enrich 变红 4 项。
