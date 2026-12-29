# 首次使用导览 · 三步 Spotlight

> **状态**：本文是导览的**唯一真相源**（2026-12-15 重写）。旧版「5 屏首次打开引导（naming / connect / model / permissions / try）」已**整份废止**，废止理由与清单见 [onboarding.md](onboarding.md) §1 与 §9。
> **口径来源**：计划第三节 WP-3（`familiar_onboarding_dev_plan.md`）+ 接口冻结 [CONTRACT-1plusn.md](../../../CONTRACT-1plusn.md) §3.3。任何字段名、路由名、文案、数字改动，必须先改本文，再同时改 Web 与 Android 两份实现。
> **适用端**　Web（zh / en）与 Android（cn / global）共用步序、目标、状态、说明和按钮文案。设备分组名沿用各端的数据源页。
> **首启主路径**（FirstOpen / 加入链接 / `#join=` / 模型闸门）不在本文范围，见 [onboarding.md](onboarding.md) 附录 A。

> **2026-12-29**　每步保留短标题和一句说明。聊天页同时高亮用户提问、助手短答和三张只读卡片。

---

## 0 一页结论

1. 导览依次展示数据源、目标和聊天。首次打开与设置里重看使用相同内容。
2. 严格 **3 步**，顺序钉死：`设置 › 数据源` → `目标（从别的 AI 工具发现的）` → `主要聊天`。**不含「动态」。**
3. Web 在实际页面之间切换。Android 在导览层复用原生页面组件。
4. 预制内容只存在于前端内存，既不写入业务数据，也不显示额外标签或讲解小字。
5. 收尾只有一条路：`开始使用` / `跳过` / `Esc` → `onboarding.complete` → **立刻卸载全部预制态** → 停在 **100% 干净为空的真实 `#/chat`**。
6. 只有「走完第 3 步并点 `开始使用`」才在 `#/chat` 顶部弹一次「扫码装到手机」轻卡；`跳过` / `Esc` 不弹。设置里留「重新看一遍引导」→ `onboarding.reopen`。

---

## 1 三层分工（不许互相越界）

| 层 | 何时 | 只负责 | 代码 |
| :-- | :-- | :-- | :-- |
| `FirstOpen` | 装 Core **之前** | 定 `1 + N`：本机装 / 连已有 `1` / 部署远程主机 | `web/src/components/FirstOpen.tsx`、各端首启页 |
| `ModelGate` | 装 Core 之后、进聊之前 | **唯一**模型闸门（本机引擎 / 算力链接 / API Key） | `web/src/components/NoModelEntry.tsx`、`pages/Chat.tsx` |
| `FeatureTour`（本文） | 进主界面之后 | 只用 3 步说明「数据从哪来 / 上次没做完的事会自动接着做 / 在这儿说话」 | `web/src/components/FirstRunGuide.tsx`（重构替换）、`web/src/lib/onboarding.ts`、`web/src/lib/tourPreview.ts`（新） |

导览**不许**在页内做模型配置、不许申请系统权限、不许新建会话、不许改名 —— 那些分属 `ModelGate`、权限中心、设置 › 称呼。旧 5 屏之所以废止，就是因为它把上面三层的活全揽进了一个弹窗（详见 [onboarding.md](onboarding.md) §1）。

---

## 2 显示条件

三项条件成立且主界面稳定、前台流程空闲后显示。模型是否可用由聊天页判断。

| # | 条件 | 取值来源 | 说明 |
| :- | :-- | :-- | :-- |
| 1 | **已连上 Core** | 端上已有可用会话、`onboarding.state` 读得回来 | 连不上就不挂，也别拿本地缓存假装读过 |
| 2 | **非访客页** | 路由判定（`web/src/lib/onboarding.ts` 的 `hostRouteOf`） | `#/shared/<tok>` 访客只读页、`#/inspiration-public` 公开预览 → 整层不挂（不读状态、不订阅事件、DOM 里不出现遮罩）；`owner` / `unknown`（首帧路由未定）照旧挂 |
| 3 | **`onboarding.state`(v2) `completed === false`** | `onboarding.state` 回包 `completed` | Core 是唯一真相；本地只做显示缓存。`completed === true` 一律不挂 |

补充规则：

- 状态读不到（RPC 失败 / 超时）：**不挂**，且不写任何状态；下一次拿到状态再判定，绝不用宽 `catch` 把真错误吞掉。
- 收到 `onboarding.updated` 且 `completed === true`：**当场卸载**覆盖层与预制态（另一端点了「开始使用」/「跳过」时，本端不再继续讲）。
- 导览期间只有说明卡操作可用。内容超出可视范围时，允许在高光内滚动，底页控件保持只读。

---

## 3 三步主线（路由 / 锚点 / 进度 / 气泡 / 按钮）

| 步 | Web 路由 | Spotlight 锚点 | 进度 | 标题与正文 | 按钮 |
| :-- | :-- | :-- | :-- | :-- | :-- |
| 1 | `#/settings?p=data-sources` | `data-tour="ds-agents"` | `1/3` | **AI 工具会话**<br>Claude Code、Codex 的对话自动汇总 | 跳过 ｜ 下一步 |
| 2 | `#/goals?v=handoff` | `data-tour="goals-handoff"` | `2/3` | **没做完接着做**<br>上次停下的事会自动继续，需要确认时标「等你定」 | 上一步 ｜ 跳过 ｜ 下一步 |
| 3 | `#/chat` | `data-tour="chat-aha"` | `3/3` | **直接说就行**<br>想查进度、改方向或派新任务，直接发消息 | 上一步 ｜ 跳过 ｜ 开始使用 |

气泡本体的无障碍名（`role="dialog"` 的 `aria-label`，Android 侧是这一层的标题语义）：`上手引导` / `Getting-started intro`
（旧值 `功能导览` / `Feature tour` 作废；「功能导览」只留在文档里当功能名，不再是用户可见文案）。

Web 桌面高光左右各 24px、上下各 20px。窄屏各 12px，左右空间不足时收窄以保留至少 8px 屏幕边距。说明卡与高光左右齐边，间隔 16px。初入和鼠标翻步不画自动焦点外圈，键盘导航保留可见焦点。

### 跳转和焦点

- Web 首次进入新增一条历史，前进与返回替换当前导览路由。等对应锚点挂载后再定位高光与说明卡。
- `上一步` 按 3 → 2 → 1 返回，同一尺寸下复用相同位置。
- `跳过` / `Esc` 在**任意一步**都是同一语义：走收尾（§6），不是「回上一步」。
- 浏览器后退键不作为前进/后退控制：收到 `popstate` 且当前还在导览内 → 按收尾处理（避免用户被路由与覆盖层状态撕开）。

### 3.1 第 1/3 步：`#/settings?p=data-sources`（数据源）

锚点 `data-tour="ds-agents"` 包含会话分组标题和列表。

顶栏显示「数据源」。列表上方不加读取或删除说明。

分组标题复用各端真实数据源页。Web 为「这台电脑上的 Familiar」，Android 为「你连接的 Familiar」。

4 行 `SourceRow`（`progress_text` 走原生格式 `已读 N 个会话，最早到 YYYY-MM`）：

| # | 名称 | 进度文案 | 更新时间 | 开关 |
| :- | :-- | :-- | :-- | :-- |
| 1 | `Claude Code 会话` | `已读 1,280 个会话，最早到 2026-06` | `更新于 刚刚` | `开` |
| 2 | `DSH 会话` | `已读 690 个会话，最早到 2026-08` | `更新于 3 分钟前` | `开` |
| 3 | `Antigravity 会话` | `已读 310 个会话，最早到 2026-10` | `更新于 12 分钟前` | `开` |
| 4 | `Codex 会话` | `已读 240 个会话，最早到 2026-09` | `更新于 今天 09:20` | `开` |

**真实数据优先**　有实际 AI 工具会话来源时只读展示实际分组，保留真实数字和时间。没有该组时显示上表四行，不混排。

### 3.2 第 2/3 步：`#/goals?v=handoff`（从别的 AI 工具发现的）

锚点 `data-tour="goals-handoff"` 打在 3 行目标列表容器上。

顶栏显示「从别的 AI 工具发现的」。

3 行 `GoalRow`（严格按 `GoalParts.tsx` + `web/src/lib/goalLoop.ts:138,167` 的原生格式：`LoopMark` = `正在做…` / `等你定`；`handoffLine` = `从 {tool} 发现 · {project} · {月日}`）：

| # | 目标名 | 状态行（逐字，含间隔点） |
| :- | :-- | :-- |
| 1 | `像素肉鸽数值与存档` | `正在做…` · `从 Claude Code 发现 · pixel-rogue · 11月28日` |
| 2 | `春节关西 6 天行程` | `等你定` · `从 Antigravity 发现 · kansai-trip · 12月2日` |
| 3 | `美股定投仓位复盘` | `正在做…` · `从 DSH 发现 · portfolio-2026 · 11月19日` |

一游戏 + 一生活旅游 + 一投资，三行都**不同工具、不同项目名**，就是为了让人一眼看出「这是从别的 AI 那儿捡回来的」。

### 3.3 第 3/3 步：`#/chat`（主要聊天）

Web 的 `data-tour="chat-aha"` 与 Android 的 `testTag(Guide.ANCHOR_CHAT)` 同时包含用户提问、助手回复和三张卡。助手名只在聊天顶栏出现一次。输入框在高光外，只读。

**用户**　帮我整理一下我最近没做完的想法

**助手**　有 3 件事还没做完，关西行程等你确认。

| 卡片标题 | 类型图标 | 状态行 |
| :-- | :-- | :-- |
| 像素肉鸽数值与存档 | 代码 | 第 11 轮数值模拟和存档测试进行中 |
| 春节关西 6 天行程.html | 网页 | 网页 · 行程表已备好，等你确认 |
| 美股定投仓位复盘 | 表格 | 正在拉取近 3 年的回测数据 |

卡片直接遍历第二步的目标，标题和顺序保持一致。只有已备好的行程显示文件后缀和类型。两件进行中的任务显示当前进展，工具和日期留在目标页。

Web 使用聊天的 `card-slot`、`card-host`、`pcard file-card`、`FileBadge` 和文件标题、类型样式。Android 用 `MessageItem(interactive = false)`、`MuseCard` 和 `FileBadge`。不提供文件菜单、下载、跳转、确认或发送操作。

---

## 4 页内预制数据规范

1. **预制内容**　Web 在 `web/src/lib/tourPreview.ts` 定义，Android 在 `ui/TourPreview.kt` 定义。只用常量和纯函数，不访问网络或持久化存储。
2. **形状照抄真实组件**：预制数据必须能塞进真实的 `SourceRow` / `GoalRow` / 聊天气泡组件（字段名、`progress_text` 文本、`handoffLine` 拼接规则一律复用真实实现），**不许为导览新写一套假 UI**。
3. **数字与日期逐字**：见 §3.1–§3.3。改任何一个数字都要同时改 Web + Android 两处常量，并同步本文。
4. **文案**　三步都不显示「示例」或 “Sample”，不再追加要点列表、演示提示或重复标题的说明。
5. **可重入**：同一页面在 `reopen` 后重新挂载时，预制态必须能从常量表重建；不接受「第一次渲染时生成的随机数」之类不可复现的来源。
6. **零持久化**：预制态不写 Core DB / kv，不写浏览器存储，不进聊天历史，不进 `observations`。进程重启后不存在任何残留。

---

## 5 只读隔离规则（硬约束）

导览期间，下列操作必须禁用或不渲染。

| 位置 | 导览期间的禁用项 |
| :-- | :-- |
| 数据源页 | 每行「读取」开关、`删除读到的内容`、任何跳去授权 / 选目录的按钮 |
| 目标页 | 行内确认 / 放弃 / 暂停按钮、目标详情跳转、新建目标 |
| 主聊天页 | 输入框发送、附件、语音、快捷首问、卡片点击、菜单、下载和确认 |

同时：

1. **不调任何写 RPC**：`ingest.*`、`goals.*`、`sessions.*`、`naming.*`、`models.*` 的写方法在预制态一律不发起（可以用单测断言 RPC 调用次数为 0）。
2. 固定内容只取自前端常量。第一步可以读取真实来源，不把预制内容写回。
3. **关掉导览即撤**：预制态随覆盖层卸载一起销毁，不存在「先在演示里点一下，退出后发现真多了一条」的路径。
4. **多端并发**：另一端 `complete` → 收到 `onboarding.updated` 立刻撤（§2 补充规则）。

---

## 6 收尾闭环

### 6.1 三条退出路径（同一语义）

| 触发 | 动作 | 结果 |
| :-- | :-- | :-- |
| 第 3 步 `开始使用` | `onboarding.complete` → 卸载覆盖层与全部预制态 → `#/chat` | 干净空聊天 + 弹手机轻卡（§6.2） |
| 任意一步 `跳过` | 同上 | 干净空聊天，**不弹**手机卡 |
| `Esc`（任意一步） | 同上 | 干净空聊天，**不弹** 手机卡 |

收尾后：

- 用户再点进 `数据源` / `目标`：**真实状态**（该空就空、该 `还没有数据源` 就显示那句话），零脏数据。
- 主聊天恢复真实内容，移除导览气泡和三张卡片。首次打开的空聊天保持为空，重看导览不改变已有聊天记录。
- `onboarding.state` 回包：`{version:2, completed:true, completed_at:<ISO>, answered:[…]}`；`answered` 只可能含 `data_sources` / `goals`（见 [onboarding.md](onboarding.md) §3）。

### 6.2 扫码装手机轻卡（**仅**「开始使用」走完第 3 步时弹）

前置：桌面端、当前在 `#/chat`、设备表里**还没有**已绑定的手机 `N`。样式复用 `Chat.tsx` 现有 `InstallPhoneHint`（`web/src/components/InstallHint.tsx`）的轻卡外观，**浮在顶部、不锁输入框**。

文案三条（逐字）：

| 项 | 文案 |
| :-- | :-- |
| 标题 | `把 Familiar 装到手机上` |
| 正文 | `扫码连上这台 Agent Computer，出门也能接着聊。` |
| 按钮 | `[ 扫码装到手机 ]`（直接唤起添加设备二维码弹窗） ｜ `[ 不用了 ]` |

- 只弹一次：`不用了` 关掉后本次不再出（`onboarding.complete` 已落，重开 App 也不会重弹）。
- `跳过` / `Esc` 走的收尾**不弹**这张卡（用户已经表达了「先别打扰我」）。
- 手机上（`deviceFamily()` 非桌面）不弹。

### 6.3 再看一遍

设置页保留入口「重新看一遍引导」→ `onboarding.reopen`（`completed_at` 清空、`answered` 保留）→ 覆盖层重新挂载。
重看时 `answered` 已含 `data_sources` / `goals` 也不影响：v2 的 3 步是**演示型**，不按 `answered` 跳过（与 v1 的「答过就不问」语义不同，见 [onboarding.md](onboarding.md) §4）。

---

## 7 跨端一致性

| 项 | Web | Android |
| :-- | :-- | :-- |
| 组件 | `web/src/components/FirstRunGuide.tsx`（重构替换旧 5 屏） | `ui/FirstRunGuide.kt`（替换旧 5 屏 Compose 版） |
| 预制数据 | `web/src/lib/tourPreview.ts` | `ui/TourPreview.kt` |
| 判定表 | `web/src/lib/onboarding.ts` | `net/OnboardingApi.kt` + Kotlin 侧同表（单测逐条比对） |
| 锚点 | `data-tour="ds-agents"` / `goals-handoff` / `chat-aha` | Compose `Modifier.testTag("ds-agents")` 等，值同名 |
| 文案 | 中文与英文 | cn 与 global 两套资源 |

Web 英文取自 `web/src/i18n/en.ts`，Android 使用 `main/res/values/strings_guide.xml` 和 `global/res/values/strings_guide.xml`。

| zh（真相源） | en |
| :-- | :-- |
| `上手引导`（气泡 aria-label；旧值 `功能导览` / `Feature tour` 作废） | `Getting-started intro` |
| `上一步` / `跳过` / `下一步` / `开始使用` | `Back` / `Skip` / `Next` / `Start` |
| AI 工具会话 | AI tool sessions |
| Claude Code、Codex 的对话自动汇总 | Familiar automatically gathers chats from Claude Code and Codex. |
| 没做完接着做 | Pick up where you left off |
| 上次停下的事会自动继续，需要确认时标「等你定」 | Work resumes automatically until a task is marked “Your call”. |
| 直接说就行 | Just ask |
| 想查进度、改方向或派新任务，直接发消息 | Message me to check progress, change plans or start a task. |
| 这台电脑上的 Familiar（Web） | Familiar on this computer |
| 你连接的 Familiar（Android） | Connected Familiar |
| `{0} 会话` / `已读 {0} 个会话，最早到 {1}` | `{0} chats` / `{0} chats read, earliest {1}` |
| `更新于 {0}` / `刚刚` / `{0} 分钟前` / `今天 {0}` | `Updated {0}` / `just now` / `{0} min ago` / `Today {0}` |
| `从别的 AI 工具发现的` | `Found in other AI tools` |
| 像素肉鸽数值与存档 / 春节关西 6 天行程 / 美股定投仓位复盘 | Pixel roguelike stats and saves / Lunar New Year in Kansai, 6 days / US stock DCA portfolio review |
| `正在做…` / `等你定` / `从 {0} 发现` | `Working on it…` / `Your call` / `Found in {0}` |
| 帮我整理一下我最近没做完的想法 | Which tasks are still open? |
| 有 3 件事还没做完，关西行程等你确认。 | Two are underway and one needs your OK. |
| 第 11 轮数值模拟和存档测试进行中 | Round 11 of balance and save tests underway |
| 网页 · 行程表已备好，等你确认 | Website · Itinerary ready for your approval |
| 正在拉取近 3 年的回测数据 | Fetching 3 years of backtest data |
| `消息`（输入框占位） | `Message` |
| `把 Familiar 装到手机上` | `Put Familiar on your phone` |
| `扫码连上这台 Agent Computer，出门也能接着聊。` | `Scan to connect to this Agent Computer and keep chatting when you are out.` |
| `扫码装到手机` / `不用了` | `Scan to install` / `No thanks` |

en 下第 1 步四行实际渲染：`Claude Code chats` · `1,280 chats read, earliest 2026-06` · `Updated just now`（其余三行同形）；第 2 步三行：`Working on it…` · `Found in Claude Code · pixel-rogue · Nov 28` / `Your call` · `Found in Antigravity · kansai-trip · Dec 2` / `Working on it…` · `Found in DSH · portfolio-2026 · Nov 19`。

两端第二步的正文引用同一个目标状态词「等你定」或 “Your call”。

- 进度文本：中文 `1/3`、`2/3`、`3/3`（不写「第 1/3 步」以外的花活）；**页面正文**里不出现「引导」「教程」「新手」这类词。
  两处例外，且必须与产品里已有的字对齐，不许另造：气泡 `aria-label` 是 `上手引导`（用户认出它＝设置页那句「重新看一遍引导」），
  设置页入口是 `重新看一遍引导`。
- 说明卡中文标题最多 8 字，正文最多 25 字。只写产品用途，不展示内部术语。

---

## 8 验收

单测（Web）：`cd web && bash test/run_all.sh firstRunGuide onboarding tourPreview`，必须覆盖

1. **显示条件**　未连接、访客页、已完成时不挂载。未配模型不妨碍走完三步。
2. **步序与路由**：3 步顺序 = `data-sources` → `goals?handoff` → `chat`，且每步锚点元素存在。
3. **进度与按钮**：`1/3`「跳过｜下一步」、`2/3`「上一步｜跳过｜下一步」、`3/3`「上一步｜跳过｜开始使用」逐字。
4. **只读**　预制数据无业务写入。第三步须在同一高光内看到一个提问、一句回复、三张与第二步一一对应的卡片，卡片没有可操作入口。
5. **收尾**：`开始使用` → `onboarding.complete` 被调用一次、预制态卸载、路由停在 `#/chat`、页面显示空状态；`跳过` / `Esc` 同语义但不出手机卡。
6. **手机卡**：仅 `开始使用` 出现，文案三条逐字；`不用了` 关掉后不再出；非桌面端不出现。
7. **重看**　`onboarding.reopen` 后从第一步开始，`answered` 不影响步序。
8. **桌面与窄屏**　在真实低磁盘条下检查 1440×900、1280×760、1024×700、393×851。逐图核对文字完整、无多余标签、无自动双圈。1280×760 走 1 → 2 → 3 → 2 → 1，再前进并点「开始使用」。

Android：`./gradlew testCnDebugUnitTest`，同一批断言 + 与 Web 逐字比对（`strings_guide.xml` 的旧 `第 %1$d/5 步` 必须消失）。

真机：见 [onboarding-1plusn-acceptance.md](onboarding-1plusn-acceptance.md) 第 C 节（`llmini` Windows 低配、高配 Mac、Android 扫码 + iPhone Safari `#join=`）。

---

## 9 明确不做 + 遗留待确认

不做：

- 不做第 4 步、不做「动态」、不做视频、不做新手任务进度条、不做统计上报。
- 不为导览新增独立路由（会让人深链接进导览卡死）。
- 不把「已完成」只写本地存储（Core 是唯一真相，本地只做显示缓存）。
- 不在导览里申请任何系统权限（权限归权限中心）。

遗留待确认 → **本轮已全部拍板并落地**（保留记录，便于回溯）：

1. 中英文标题、正文、进展卡和按钮以 §3、§7 为准。
2. **`answered` 写入时机**：定为「**进入某步即写**」（`data_sources`、`goals`；`chat` 不写），`completed` 只由 `onboarding.complete` 写。v2 **不做中途续播**——中途退出再进从第 1 步重来（要续播属新增需求）。
3. **手机卡的触发来源**：不复用 `InstallPhoneHint` 的三重门禁；导览侧用本地状态显式触发（`开始使用` 正常走完 && 桌面端 && 无已绑定手机 && 未点「不用了」），样式复用 `InstallHint.tsx`，跳过 / Esc 不弹。

### 跨端容器

Web 在实际路由展示只读内容。Android 在覆盖层中复用 `SourceRow`、`GoalRow`、`MessageItem` 和文件图标，退出后回到真实主聊天。
模块关闭或加载失败导致没有锚点时，保留可操作的说明卡。缺少 AI 会话来源时使用 §3.1 的四行预制内容。
