# 进主界面后的功能导览（FeatureTour）：3 步 Spotlight 页面跳转 + 页内临时预制效果

> **状态**：本文是导览的**唯一真相源**（2026-12-15 重写）。旧版「5 屏首次打开引导（naming / connect / model / permissions / try）」已**整份废止**，废止理由与清单见 [onboarding.md](onboarding.md) §1 与 §9。
> **口径来源**：计划第三节 WP-3（`familiar_onboarding_dev_plan.md`）+ 接口冻结 [CONTRACT-1plusn.md](../../../CONTRACT-1plusn.md) §3.3。任何字段名、路由名、文案、数字改动，必须先改本文，再同时改 Web 与 Android 两份实现。
> **适用端**：Web（zh / en）、Android（cn）。两端**逐字逐数字一致**，不接受任何一端自行改词。
> **首启主路径**（FirstOpen / 加入链接 / `#join=` / 模型闸门）不在本文范围，见 [onboarding.md](onboarding.md) 附录 A。

> **变更记录（2026-12-16）**：用户实机反馈「第一句看不懂、且像凭空盖上来」后，Web 侧先改了文案
> （FIX-TOUR：`01a98aac` / `462fa71b` / `c32676da`），本文与 Android 随后同步
> （FIX-TOUR-SYNC：`strings_guide.xml` ＋ `global/`、`FirstRunGuideTest.kt`、数据源页真实分组 `ds_pf_core`）。
> 顺序与上面「必须先改本文」相反，原因是这一版口径来自用户看到的第一现场；本条即补的手续。
> §3 / §3.1 / §3.3 / §7 的逐字文案已按新实现改齐，**旧的「Familiar 主机」「各 AI 的对话自动汇总到这里。」
> 「停下的事，后台会自己接着做。」三句作废**，不要再往实现里写回去。

---

## 0 一页结论

1. 导览**不是配置问卷**，也不是独立路由：它是**覆盖层 + 真实页面跳转**，用户看到的是自己的设置页、目标页、主聊天页，页内预先摆好一份**只读示例数据**。
2. 严格 **3 步**，顺序钉死：`设置 › 数据源` → `目标（从别的 AI 工具发现的）` → `主要聊天`。**不含「动态」。**
3. 每一步都是一次**真实路由跳转**（`history` 变化、浏览器后退有反应），不是弹窗里画一张假页面。
4. 页内示例数据只活在**前端内存**（`web/src/lib/tourPreview.ts`），**绝不写 Core**；示例态下所有会改数据的开关 / 按钮禁用，页面顶部有轻标 `示例`（en `Sample`）。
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

## 2 挂载门禁（四条，缺一不挂）

导览覆盖层只在下面**四条同时成立**时才挂载：

| # | 条件 | 取值来源 | 说明 |
| :- | :-- | :-- | :-- |
| 1 | **已连上 Core** | 端上已有可用会话、`onboarding.state` 读得回来 | 连不上就不挂，也别拿本地缓存假装读过 |
| 2 | **`models.list.usable === true`** | `models.list` 回包（`web/src/lib/modelSetup.ts` 的 `ModelsView.usable`） | 等价于「已过 `ModelGate`」。**未过闸门时绝不挂导览**——否则用户会在没有模型的空聊天里被教「在这儿说话」 |
| 3 | **非访客页** | 路由判定（`web/src/lib/onboarding.ts` 的 `hostRouteOf`） | `#/shared/<tok>` 访客只读页、`#/inspiration-public` 公开预览 → 整层不挂（不读状态、不订阅事件、DOM 里不出现遮罩）；`owner` / `unknown`（首帧路由未定）照旧挂 |
| 4 | **`onboarding.state`(v2) `completed === false`** | `onboarding.state` 回包 `completed` | Core 是唯一真相；本地只做显示缓存。`completed === true` 一律不挂 |

补充规则：

- 状态读不到（RPC 失败 / 超时）：**不挂**，且不写任何状态；下一次拿到状态再判定，绝不用宽 `catch` 把真错误吞掉。
- 收到 `onboarding.updated` 且 `completed === true`：**当场卸载**覆盖层与预制态（另一端点了「开始使用」/「跳过」时，本端不再继续讲）。
- 挂载期间**主界面本身可用**：覆盖层不吃全屏点击（可点到锚点附近），只有气泡本身接收交互。

---

## 3 三步主线（路由 / 锚点 / 进度 / 气泡 / 按钮）

| 步 | 真实路由 | Spotlight 锚点 | 进度 | 气泡正文（逐字） | 按钮（逐字） |
| :-- | :-- | :-- | :-- | :-- | :-- |
| 1 | `#/settings?p=data-sources` | `data-tour="ds-agents"` | `1/3` | `已经连上 Familiar 了。你在 Claude Code、Codex 这些 AI 工具里的对话，会自动汇总到这里。` | `跳过` ｜ `下一步` |
| 2 | `#/goals?v=handoff` | `data-tour="goals-handoff"` | `2/3` | `上次没做完的事，会自动接着往下做；要你拿主意时会标「等你定」。` | `上一步` ｜ `跳过` ｜ `下一步` |
| 3 | `#/chat` | `data-tour="chat-aha"` | `3/3` | `想做什么，直接在这里说。` | `上一步` ｜ `跳过` ｜ `开始使用` |

气泡本体的无障碍名（`role="dialog"` 的 `aria-label`，Android 侧是这一层的标题语义）：`上手引导` / `Getting-started intro`
（旧值 `功能导览` / `Feature tour` 作废；「功能导览」只留在文档里当功能名，不再是用户可见文案）。

第 1 步正文的第一句必须先说「已经连上 Familiar 了。」——用户读不出「先加入这台电脑」这一步发生过，
就会觉得 spotlight 是凭空盖上来的（这正是本次改文案的起因，不是措辞偏好）。

跳转细节：

- 每次进下一步先 `pushState` 到目标路由，等锚点元素真正挂载（目标页首帧数据到位）再画气泡；找不到锚点元素（页面结构变了）就**跳过气泡但保留路由**，不许整层卡死。
- `上一步`  = 反向推路由（3 → 2 → 1），不重复创建历史条目。
- `跳过` / `Esc` 在**任意一步**都是同一语义：走收尾（§6），不是「回上一步」。
- 浏览器后退键不作为前进/后退控制：收到 `popstate` 且当前还在导览内 → 按收尾处理（避免用户被路由与覆盖层状态撕开）。

### 3.1 第 1/3 步：`#/settings?p=data-sources`（数据源）

锚点 `data-tour="ds-agents"` 打在第 1 组分组容器上。

顶栏：`← 数据源` + 轻标 `示例`。

顶部说明（**原文复用** `web/src/pages/DataSources.tsx:41`，一个字都不改）：
`这些是我在读的内容，用来更了解你。关掉「读取」后不再读新的，已经读到的还在；要删掉请点「删除读到的内容」。`

分组标题（复用 `web/src/lib/sources.ts` 的原生平台分组）：`这台电脑上的 Familiar`（en `Familiar on this computer`）

> 这一句**不是导览自带的词**：Web 侧取 `lib/sources.ts` 里 `platform='core'` 那一组的 `label`（导览不自留一份）；
> Android 侧的真实分组是 `ui/DataSources.kt` 的 `PLATFORMS`（`"core" → R.string.ds_pf_core`），导览另有一份
> `guide_ds_group`，两者必须逐字相等（单测 `guideGroupIsTheSameStringAsTheRealDataSourcesPageGroup` 钉住；Web 侧同一条是
> `TOUR_SOURCE_GROUP === groupSources([{platform:'core'}])[0].label`）。旧值 `Familiar 主机` / `Familiar host` 里的
> 「主机」是内部说法（术语表 §1：泛指写「Familiar」，要分清是哪台机器才写「这台电脑上的 Familiar」），已废。

4 行 `SourceRow`（`progress_text` 走原生格式 `已读 N 个会话，最早到 YYYY-MM`）：

| # | 名称 | 进度文案 | 更新时间 | 开关 |
| :- | :-- | :-- | :-- | :-- |
| 1 | `Claude Code 会话` | `已读 1,280 个会话，最早到 2026-06` | `更新于 刚刚` | `开` |
| 2 | `DSH 会话` | `已读 690 个会话，最早到 2026-08` | `更新于 3 分钟前` | `开` |
| 3 | `Antigravity 会话` | `已读 310 个会话，最早到 2026-10` | `更新于 12 分钟前` | `开` |
| 4 | `Codex 会话` | `已读 240 个会话，最早到 2026-09` | `更新于 今天 09:20` | `开` |

**真实数据优先**：Core 冷启动极速首拍（`agent_ingest` Hot Quick-Scan，最近 7 天 Top 15 会话）若已扫到真实来源，第 1 步**直接渲染真实列表**（不叠示例、不改数字）；一条都没扫到时才用上表的纯前端预制态。两种情形都必须带 `示例` 标或真实数据自身的时间戳，**不许混排**。

### 3.2 第 2/3 步：`#/goals?v=handoff`（从别的 AI 工具发现的）

锚点 `data-tour="goals-handoff"` 打在 3 行目标列表容器上。

顶栏：`← 从别的 AI 工具发现的` + 轻标 `示例`。

3 行 `GoalRow`（严格按 `GoalParts.tsx` + `web/src/lib/goalLoop.ts:138,167` 的原生格式：`LoopMark` = `正在做…` / `等你定`；`handoffLine` = `从 {tool} 发现 · {project} · {月日}`）：

| # | 目标名 | 状态行（逐字，含间隔点） |
| :- | :-- | :-- |
| 1 | `像素肉鸽数值与存档` | `正在做…` · `从 Claude Code 发现 · pixel-rogue · 11月28日` |
| 2 | `春节关西 6 天行程` | `等你定` · `从 Antigravity 发现 · kansai-trip · 12月2日` |
| 3 | `美股定投仓位复盘` | `正在做…` · `从 DSH 发现 · portfolio-2026 · 11月19日` |

一游戏 + 一生活旅游 + 一投资，三行都**不同工具、不同项目名**，就是为了让人一眼看出「这是从别的 AI 那儿捡回来的」。

### 3.3 第 3/3 步：`#/chat`（主要聊天）

锚点 `data-tour="chat-aha"` 打在 Familiar 的第一条回复气泡上。

顶栏：`Familiar` + 轻标 `示例`。

消息区 = 1 条用户气泡 + 1 条 Familiar 气泡；**底部保留真实输入框**（占位 `消息`），但示例态下不发送（§5）。

用户气泡（逐字）：
`帮我整理一下我最近没做完的想法`

Familiar 气泡（逐字，分四段，前一段后跟三条编号）：

```text
翻了你在 Claude Code、Antigravity、Codex 和 DSH 里的记录，有 3 件之前停下的事，我已经在后台接着做了：
1. 春节关西 6 天行程（Antigravity · 12月2日）：按地铁换乘和退改政策挑好了 3 家酒店，行程表也排完了，放着等你确认。
2. 像素肉鸽数值与存档（Claude Code · 11月28日）：后台正在跑第 11 轮数值模拟和存档测试，跑完把对比表发你。
3. 美股定投仓位复盘（DSH · 11月19日）：后台正在拉近 3 年回测数据，做完整理成年度调仓记录。
```

末段（逐字）：
`这台电脑的额度不设上限，这三件会一直推完；有哪件想先看或改方向，直接说就行。`

（旧末段 `这台机器不限额，这三件后台会一直推完；…` 作废：设备口径一律写「这台电脑」，「机器」不是产品里的说法；
额度口径照术语表 §6 写「额度」。）

数字一致性（**跨三页必须对得上**，这是导览的核心说服力）：

| 事实 | 第 1 步 | 第 2 步 | 第 3 步 |
| :-- | :-- | :-- | :-- |
| 4 个 Agent（Claude Code / DSH / Antigravity / Codex） | 4 行数据源 | 3 行的来源工具取自这 4 个 | 开头点名这 4 个 |
| 3 件停下的事 | — | 3 行目标 | 「有 3 件之前停下的事」+ 3 条编号 |
| 日期 | — | 11月28日 / 12月2日 / 11月19日 | 一一对应 |

---

## 4 页内预制数据规范

1. **唯一载体**：`web/src/lib/tourPreview.ts`（新）。Android 侧对等：`FirstRunGuide.kt` 内的同一份常量表。**只导出常量与纯函数**，不 import `client.ts`、不发任何 RPC、不写 `localStorage`。
2. **形状照抄真实组件**：预制数据必须能塞进真实的 `SourceRow` / `GoalRow` / 聊天气泡组件（字段名、`progress_text` 文本、`handoffLine` 拼接规则一律复用真实实现），**不许为导览新写一套假 UI**。
3. **数字与日期逐字**：见 §3.1–§3.3。改任何一个数字都要同时改 Web + Android 两处常量，并同步本文。
4. **轻标**：示例态页面顶部统一显示 `示例`（en `Sample`）。零真实数据参与时也必须显示；真实列表参与的第 1 步不显示轻标（那是真数据）。
5. **可重入**：同一页面在 `reopen` 后重新挂载时，预制态必须能从常量表重建；不接受「第一次渲染时生成的随机数」之类不可复现的来源。
6. **零持久化**：预制态不写 Core DB / kv，不写浏览器存储，不进聊天历史，不进 `observations`。进程重启后不存在任何残留。

---

## 5 只读隔离规则（硬约束）

示例态下这些交互**必须禁用**（`disabled` / 不渲染 / 点了无效果，视觉上明显变灰）：

| 位置 | 演示态下的禁用项 |
| :-- | :-- |
| 数据源页 | 每行「读取」开关、`删除读到的内容`、任何跳去授权 / 选目录的按钮 |
| 目标页 | 行内确认 / 放弃 / 暂停按钮、目标详情跳转、新建目标 |
| 主聊天页 | 输入框发送、附件、语音、快捷首问、任何会发 `sessions.*` / `chat.send` 的入口 |

同时：

1. **不调任何写 RPC**：`ingest.*`、`goals.*`、`sessions.*`、`naming.*`、`models.*` 的写方法在示例态一律不发起（可以用单测断言 RPC 调用次数为 0）。
2. **不读不写 Core 数据来「补」示例**：示例数据完全来自常量表；真实数据只允许第 1 步「极速首拍已扫到」这一种例外（且是只读渲染）。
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
- 主聊天：**100% 干净为空**（真实空状态），没有示例气泡残留、没有「示例」标、输入框可用。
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
| 预制数据 | `web/src/lib/tourPreview.ts`（新） | `FirstRunGuide.kt` 同表常量 |
| 判定表 | `web/src/lib/onboarding.ts` | `net/OnboardingApi.kt` + Kotlin 侧同表（单测逐条比对） |
| 锚点 | `data-tour="ds-agents"` / `goals-handoff` / `chat-aha` | Compose `Modifier.testTag("ds-agents")` 等，值同名 |
| 文案 | zh 逐字照本文；en 见下 | cn 渠道：与 zh 逐字一致 |

- **en 文案（已定稿，回填于此）**：计划只给了 zh 逐字稿；en 统一落进 `web/src/i18n/en.ts`（key 是中文原文、值是英文），与 zh 一一对应，**禁止两端各自造词**。Android 的 `values-en` 照同一份表对齐。

| zh（真相源） | en |
| :-- | :-- |
| `示例` | `Sample` |
| `上手引导`（气泡 aria-label；旧值 `功能导览` / `Feature tour` 作废） | `Getting-started intro` |
| `上一步` / `跳过` / `下一步` / `开始使用` | `Back` / `Skip` / `Next` / `Start` |
| `已经连上 Familiar 了。你在 Claude Code、Codex 这些 AI 工具里的对话，会自动汇总到这里。` | `You are connected to Familiar now. Conversations from AI tools on this computer, like Claude Code and Codex, are gathered here.` |
| `上次没做完的事，会自动接着往下做；要你拿主意时会标「等你定」。` | `Things you left unfinished carry on by themselves; when your call is needed they are marked “Your call”.` |
| `想做什么，直接在这里说。` | `Just say what you want right here.` |
| `这台电脑上的 Familiar`（旧值 `Familiar 主机` / `Familiar host` 作废） | `Familiar on this computer` |
| `这台电脑的额度不设上限，这三件会一直推完；有哪件想先看或改方向，直接说就行。` | `Credits on this computer are unlimited, so all three will run to the end. If you want to look at one first or change direction, just say so.` |
| `{0} 会话` / `已读 {0} 个会话，最早到 {1}` | `{0} chats` / `{0} chats read, earliest {1}` |
| `更新于 {0}` / `刚刚` / `{0} 分钟前` / `今天 {0}` | `Updated {0}` / `just now` / `{0} min ago` / `Today {0}` |
| `从别的 AI 工具发现的` | `Found in other AI tools` |
| `像素肉鸽数值与存档` / `春节关西 6 天行程` / `美股定投仓位复盘` | `Pixel roguelike stats and saves` / `Spring Festival: 6 days in Kansai` / `US index DCA position review` |
| `正在做…` / `等你定` / `从 {0} 发现` | `Working on it…` / `Your call` / `Found in {0}` |
| `帮我整理一下我最近没做完的想法` | `Help me sort out the ideas I never finished` |
| `消息`（输入框占位） | `Message` |
| `把 Familiar 装到手机上` | `Put Familiar on your phone` |
| `扫码连上这台 Agent Computer，出门也能接着聊。` | `Scan to connect to this Agent Computer and keep chatting when you are out.` |
| `扫码装到手机` / `不用了` | `Scan to install` / `No thanks` |

en 下第 1 步四行实际渲染：`Claude Code chats` · `1,280 chats read, earliest 2026-06` · `Updated just now`（其余三行同形）；第 2 步三行：`Working on it…` · `Found in Claude Code · pixel-rogue · Nov 28` / `Your call` · `Found in Antigravity · kansai-trip · Dec 2` / `Working on it…` · `Found in DSH · portfolio-2026 · Nov 19`。

> **⚠ 待收口（Web 侧一条字符串）**：第 2 步正文要引用屏幕上那个状态词，端上「等你定」的 en 是 `Your call`
> （`ls_waiting`，Android `global/res/values/strings_loop.xml`），所以 Android en 正文写的是 `“Your call”`；
> Web `en.ts` 同一条正文写的是 `“Waiting on you”`，与它自己的 `'等你定': 'Your call'` 对不上 —— 正文与标签是两个说法。
> Android 单测（`goalsStepCopyIsVerbatimFromThePlan` 里的两条 `ls_waiting` 断言）已经钉住「正文引用的标签 == 端上真实标签」，
> Web 侧待改一条 en 字符串收口。

- 进度文本：中文 `1/3`、`2/3`、`3/3`（不写「第 1/3 步」以外的花活）；**页面正文**里不出现「引导」「教程」「新手」这类词。
  两处例外，且必须与产品里已有的字对齐，不许另造：气泡 `aria-label` 是 `上手引导`（用户认出它＝设置页那句「重新看一遍引导」），
  设置页入口是 `重新看一遍引导`。
- 文案纪律（沿用全仓规矩）：不出现内部词（Core / RPC / 引擎 / 中继 / SSE / Spotlight / 锚点），不解释架构，一句话 ≤ 24 汉字。

---

## 8 验收

单测（Web）：`cd web && bash test/run_all.sh firstRunGuide onboarding tourPreview`，必须覆盖

1. **门禁四条**：`usable=false` / 无 Core / `completed=true` / 访客路由 四种输入下覆盖层不挂（DOM 里没有遮罩）。
2. **步序与路由**：3 步顺序 = `data-sources` → `goals?handoff` → `chat`，且每步锚点元素存在。
3. **进度与按钮**：`1/3`「跳过｜下一步」、`2/3`「上一步｜跳过｜下一步」、`3/3`「上一步｜跳过｜开始使用」逐字。
4. **只读**：示例态渲染期间写 RPC 调用次数 = 0；开关为禁用。
5. **收尾**：`开始使用` → `onboarding.complete` 被调用一次、预制态卸载、路由停在 `#/chat`、页面显示空状态；`跳过` / `Esc` 同语义但不出手机卡。
6. **手机卡**：仅 `开始使用` 出现，文案三条逐字；`不用了` 关掉后不再出；非桌面端不出现。
7. **重看**：`onboarding.reopen` 后重新挂载，`answered` 不影响步序。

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

1. **en 逐字稿**：已由 WP-3 定稿并回填 §7（`示例` → `Sample`，三段正文 / 四个按钮 / 第 1 步四行 / 第 2 步三行 / 第 3 步五段气泡 / 扫码卡四句）。
2. **`answered` 写入时机**：定为「**进入某步即写**」（`data_sources`、`goals`；`chat` 不写），`completed` 只由 `onboarding.complete` 写。v2 **不做中途续播**——中途退出再进从第 1 步重来（要续播属新增需求）。
3. **手机卡的触发来源**：不复用 `InstallPhoneHint` 的三重门禁；导览侧用本地状态显式触发（`开始使用` 正常走完 && 桌面端 && 无已绑定手机 && 未点「不用了」），样式复用 `InstallHint.tsx`，跳过 / Esc 不弹。

实现侧的两处已知偏差（不影响文案与数据，记在此处避免误以为漏做）：

4. **「页面跳转」的容器差异**：Web 是真实路由跳转（`#/settings?p=data-sources` → `#/goals?v=handoff` → `#/chat`）后在页内注入预制数据；Android 的数据源 / 目标真页由 `sources.list` / `goals.list` 驱动，为避免给真实渲染路径开演示分支，导览用**覆盖层内的整屏页面快照**，但三屏**复用真实 Compose 组件**（`SourceRow` / `GoalRow` / `MessageItem`，喂 fixture 数据 + `locked` / `interactive=false` + `示例` 轻标），收尾统一 `openMain()` 落干净空态。两端文案、数字、锚点、按钮顺序完全一致，差别只在渲染容器。
5. **锚点缺失的降级**：`data_sources` 模块被关（`ModuleOff`）或真实列表里没有 `platform === 'core'` 分组时，第 1 步没有 `ds-agents` 锚点 → 气泡落**视口正中**（`.tour-anchor.center`）、遮罩全屏，进度/正文/跳过/下一步照常可见可点。模块关闭**不作为门禁**（严格 3 步优先于「这一步没内容就不出」）。
