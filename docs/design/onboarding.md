# onboarding 状态机 v2（导览向导的唯一真相源）

> **状态**：现行（2026-12-15，随 `feat/onboarding-1plusn` 落地）。本文是 `onboarding` 这一层的**唯一真相源**：状态模型、四键回包、迁移口径、`complete` / `reopen` 语义、事件、端上门禁、以及**旧 5 屏设计的废止清单**。
> **导览的界面与文案**（路由 / 锚点 / 进度 / 气泡 / 预制数据 / 收尾）见 [first-run-guide.md](first-run-guide.md)；本文只管状态机与边界。
> **首启主路径**（`FirstOpen` / 加入链接 / `#join=` / 模型闸门）的事实仍是本文的一部分，见**附录 A**（本轮不改写它，只把与计划冲突的地方标注出来）。
> **口径来源**：计划第三节 WP-1 1.4 + 接口冻结 [CONTRACT-1plusn.md](../../../CONTRACT-1plusn.md) §3.2。字段名、步名、语义改动必须先改本文。

---

## 0 一页结论

1. `VERSION = 2`，`STEPS = ("data_sources", "goals", "chat")` —— **严格 3 步，无 `feed`，无 `naming` / `connect` / `model` / `permissions` / `try`**。
2. `onboarding.state` 回包**仍是四键**：`{version, answered, completed, completed_at}`（字段名一个不改，只换取值与内容）。
3. `answered` 里只会出现 `data_sources` / `goals`；`chat` **不写** `answered`（它只是「在这儿说话」，不是配置决定）。
4. `onboarding.complete` / `onboarding.reopen` 语义不变：`complete` 落 `onboarding.completed_at`；`reopen` 清掉 `completed_at`、`answered` 保留；两者幂等。
5. 老用户迁移：kv 里已有 v1 的 `onboarding.completed_at`，**或**已有历史聊天记录 → 视为 `completed=true`，不强弹。
6. 端上门禁四条件（已连 Core / `models.list.usable === true` / 非访客页 / `completed === false`）见 §7。
7. 状态一变就发 `onboarding.updated`（payload = 整份 state + `change`），多端以最早的 `completed_at` 为准，另一端收到自己收起。

---

## 1 为什么取代旧 5 屏（naming / connect / model / permissions / try）

旧设计的目标是「把首次打开收敛成最多 5 屏配置」（原文见 git 历史的 `docs/design/first-run-guide.md` v1、`core/src/pam/onboarding/state.py` 顶部注释）。落到真机上暴露四个结构性问题：

| # | 问题 | 具体表现 |
| :- | :-- | :-- |
| 1 | **和上层职责打架** | 旧第 2 屏「这台设备连哪儿」= `FirstOpen` 的活；旧第 3 屏「用哪个模型」= `ModelGate` 的活；旧第 4 屏「它需要什么权限」= 权限中心的活。三层本来各有唯一入口，弹窗再问一遍就是**二次确认**（对应计划 D4）。 |
| 2 | **弹窗盖死模型闸门** | `llmini`（Windows 低配主机）上旧 5 屏弹窗把 `ModelGate` 盖住，用户配不了模型也进不去，形成死路（D4 的原始成因）。 |
| 3 | **配置型引导给不出价值** | 5 屏全是「回答问题」，没有一屏展示「这东西真的会替我干活」；第 5 屏「试一句话」还要求真发消息，与「先看效果再决定」的诉求相反。 |
| 4 | **维护面爆炸** | 每屏都要三端逐字对齐（`web/src/lib/onboarding.ts` 的 `stepList`、`FirstRunGuide.kt`、`strings_guide.xml` 的 `第 %1$d/5 步`），任何一屏文案改动都要三端 + 两份 i18n 同时动。 |

v2 的取舍：**把「配置」全部还给已经存在的唯一闸门**（`FirstOpen` / `ModelGate` / 权限中心 / 设置 › 称呼），导览只做一件配置之外的事 —— **在真实页面上演一遍效果**（3 步 Spotlight 页面跳转 + 页内临时预制效果）。判据也从「最多 5 屏」变成三条硬线：

- 配置问题归零：导览里没有任何一个「你需要做决定」的控件；
- 零脏数据：示例数据只在内存，退出后各页都是真实空态；
- 逐字一致：Web 与 Android 共用同一份 3 步表（[first-run-guide.md](first-run-guide.md) §3）。

---

## 2 状态模型

| 项 | 值 | 落点 |
| :-- | :-- | :-- |
| `VERSION` | `2` | `core/src/pam/onboarding/state.py` |
| `STEPS` | `("data_sources", "goals", "chat")` | 同上；顺序 = 出步顺序 |
| `answered` 落盘键 | `onboarding.answered`（JSON 数组，只加不删） | 主机 kv |
| `completed_at` 落盘键 | `onboarding.completed_at`（ISO 8601 UTC，秒级、带 `Z`） | 主机 kv |
| `completed` | 由 `completed_at 非空` 推导，**不另存布尔**（两份会打架） | 同上 |
| 事件 | `onboarding.updated` | payload = 整份 state + `change` |

`onboarding.state` 回包（四键，字段固定）：

```json
{"version": 2, "answered": ["data_sources", "goals"], "completed": false, "completed_at": null}
```

- `answered` 顺序 = `STEPS` 顺序，重复值去重。
- 不认识的、以及 `chat` 这种不该进 `answered` 的 id **一律忽略**（不让一条脏字符串把整层卡死）。
- `version` 不匹配的处理沿用旧规矩：端上带上来的版本与 Core 不一致 → 端上按自己的 `VERSION` 拒掉并降级为「不挂导览」，绝不猜语义。

RPC 三个方法（路由名不变）：

| 方法 | 参数 | 语义 |
| :-- | :-- | :-- |
| `onboarding.state` | `{}` = 纯读；`{version:2, answer:"<step>", value?}` = 记某步 | 读写同门（Web 把「进入某步」也发在这个方法上） |
| `onboarding.complete` | `{version:2}` | `completed=true`，写 `completed_at`，不删 `answered`（幂等） |
| `onboarding.reopen` | `{version:2}` | 清 `completed_at`，`answered` 原样保留（幂等） |

---

## 3 推进语义（`answered` 何时写）

- `data_sources`：第 1 步**进入**时写。
- `goals`：第 2 步**进入**时写。
- `chat`：**永远不写**（第 3 步是「在这儿说句话」的展示，不是配置决定）。
- `跳过` / `Esc` 走的收尾**不补写**未进入的步：只写用户真的看到过的那些步。
- 写上一条幂等：重复进入同一步不产生第二条记录，也不发多余事件。

> 这一条（「进入即写」）是本文的落笔口径；冻结文档只规定了「`answered` 里只会出现哪两个 id」，没规定时机。实现若改成「点下一步才写」，必须同时改本文与两端实现，不许各写一套（见 §11 待确认 1）。

---

## 4 `complete` / `reopen` 与「重看」

- `complete`：任意一步的 `开始使用` / `跳过` / `Esc` 都调它，一次导览只调一次；调完立刻卸载全部预制态（见 [first-run-guide.md](first-run-guide.md) §6）。
- 收尾后的 `answered` 只反映「用户真的走过了哪几步」，**不决定**任何后续行为：v2 的 3 步是演示型，**不按 `answered` 跳过**（这是与 v1 最大的语义差异 —— v1 是「答过就不问」，v2 是「要么整段演一遍，要么不演」）。
- `reopen`（设置页「重新看一遍引导」）：清 `completed_at` → 门禁第 4 条重新成立 → 覆盖层重新挂载，步序**永远从 `1/3` 开始**。
- `reopen` 不清 `answered`：保留「用户见过哪几步」的记录，供后续埋点/排查用，但不用来做跳过判断。
- 多端：以**最早的** `completed_at` 为准；另一端收到 `onboarding.updated` 且 `completed === true` → 立即收起。

---

## 5 老数据迁移口径（v1 → v2）

| 情形 | 判定 | 动作 |
| :-- | :-- | :-- |
| kv 里已有 v1 的 `onboarding.completed_at` | 视为 `completed = true` | **不强弹**；`version` 报 2，`completed_at` 原样保留 |
| 没有 `completed_at`，但已有历史聊天记录 | 视为 `completed = true` | 同上（老用户不该在升级后被塞一段「新功能介绍」打断） |
| kv 里 `onboarding.answered` 存着 v1 的 id（`naming` / `connect` / `model` / `permissions`） | 全部**忽略**（既不认、也不删） | 回包 `answered` 里只出现 v2 的 id；不因为这些残留而改变挂载判定 |
| 首次打开、无历史聊天、无 `completed_at` | `completed = false` | 过门禁（§7）后挂导览 |
| 端上本地缓存的旧屏序（5 屏） | 一律作废 | 端上只信 Core 的 `version` + `answered`；本地缓存不得作为挂载依据 |

迁移不改写 kv 里的旧 key（不改历史数据、不做一次性清洗任务）；旧 id 只是读时被过滤掉。

---

## 6 事件 `onboarding.updated`

- 触发点：`answer` / `complete` / `reopen` 任一状态变化。
- payload：整份 state（四键）+ `change`（`answer` / `complete` / `reopen`），端上不需要再拉一次。
- 端上行为：`completed === true` → 收起覆盖层并卸载预制态；`completed === false`（`reopen`）→ 门禁重新评估，成立则从 `1/3` 重新挂。
- 事件失败不影响主链路：状态以 Core 落盘为准，事件只是加速器。

---

## 7 端上门禁（Web & Android 同一张表）

导览挂载必须**四条同时成立**：

| # | 条件 | 取值 |
| :- | :-- | :-- |
| 1 | 已连上 Core | 端上有可用会话，`onboarding.state` 读得回来 |
| 2 | `models.list.usable === true` | 已过 `ModelGate` |
| 3 | 非访客页 | Web：`hostRouteOf` ≠ `guest`（`#/shared/<tok>`、`#/inspiration-public`）；Android：等价的非访客判定 |
| 4 | `onboarding.state`(v2) `completed === false` | Core 回包 |

- 读不到状态 → **不挂**，也不写状态（宁可这次不演，也不留半条记录）。
- 挂载期间主界面可用，覆盖层不吃全屏点击。
- 判定表必须是**纯函数**、可单测（Web `web/src/lib/onboarding.ts`；Android 逐条比对同一批输入）。

完整界面规则（锚点、文案、预制数据、收尾、手机卡）见 [first-run-guide.md](first-run-guide.md)。

---

## 8 与其他模块的边界

| 模块 | 归谁 | 导览能做什么 | 导览不许做什么 |
| :-- | :-- | :-- | :-- |
| 装 Core 前的 `1+N`（本机 / 连已有 / 远程） | `FirstOpen` | 无 | 不许在导览里连 Core / 装 Core |
| 模型闸门（本机引擎 / 算力链接 / API Key） | `ModelGate` | 无 | 不许在导览里配模型；`usable !== true` 时导览根本不挂 |
| 系统权限（通知 / 相册 / 无障碍 / 麦克风） | 权限中心（`permission-onboarding.md`、`phone-permission-onboarding.md`） | 无 | 不许在导览里申请授权 |
| 称呼 | `naming.*`（连上后静默一次） | 无 | 不许在导览里问名字 |
| 数据源 / 目标 / 聊天 | 真实页面组件 | 只做**只读预制态渲染** + Spotlight | 不许写 Core、不许开真会话、不许改开关 |

---

## 9 废止清单（v1 → v2）

以下内容**整份作废**，仓库里不该再有实现或文档按它描述：

1. `VERSION = 1`、`STEPS = ("naming", "connect", "model", "permissions")`、`LAST_STEP = "try"`。
2. 五屏：`naming`（先认识一下）、`connect`（这台设备连到哪儿）、`model`（用哪个模型）、`permissions`（它需要这些权限）、`try`（试一句话）。
3. 「最多 5 屏 / 第 6 屏属于 bug」这条判据，以及配套单测 `test_guide_has_at_most_five_steps`、`test_guide_skips_answered_steps`、`test_guide_resumes_after_kill` 的旧语义（v2 只剩「3 步顺序 + 门禁四条 + 收尾」）。
4. 端上旧文案：`web/src/i18n/*` 里 `先认识一下` / `这台设备连到哪儿` / `它需要这些权限` / `试一句话` / `第 {n}/5 步`；Android `strings_guide.xml` 的 `第 %1$d/5 步` 与五屏键。
5. 旧文档：`docs/design/first-run-guide.md` v1 全文（屏序表、屏合并规则、屏文案表、`stepList` 语义、5 屏验收）；本文旧版（「首启：零选择直达第一个 Token」）里关于引导的小节。
6. 旧实现骨架：`web/src/components/FirstRunGuide.tsx` 的 `GuideFrame` 五屏编排、`web/src/lib/onboarding.ts` 的 `GUIDE_STEPS` / `GUIDE_MAX_STEPS` / `stepList` 旧判定表。
7. 「答过就不问」的跳过语义（v1 §3 规则 1）——v2 不按 `answered` 跳过。
8. 旧版「第 4 屏列权限、默认只开通知」的规则（权限归权限中心，见 §8）。

保留不变：`onboarding.state` / `onboarding.complete` / `onboarding.reopen` 三个路由名、四键回包字段名、事件名 `onboarding.updated`、kv 的两个键名。

---

## 10 落地清单（谁改什么）

| 位置 | 改动 |
| :-- | :-- |
| `core/src/pam/onboarding/state.py` | `VERSION=2`、`STEPS` 三步、去掉 `LAST_STEP`/`naming` 联动、迁移口径（§5） |
| `core/src/pam/onboarding/rpc.py` | 版本校验放行 2、合法 `answer` id 改成 `data_sources`/`goals`（`chat` 传了也不落）、注释同步 |
| `proto/CONTRACT.md` | 登记 v2 与四键回包（WP-1 负责） |
| `web/src/lib/onboarding.ts` | 判定表换成 3 步 + 门禁四条；`ONBOARDING_VERSION = 2` |
| `web/src/components/FirstRunGuide.tsx` | 5 屏编排整块替换为 3 步 Spotlight（见 first-run-guide.md） |
| `web/src/lib/tourPreview.ts`（新） | 只读预制数据常量 |
| `android/.../FirstRunGuide.kt`、`strings_guide.xml`、`OnboardingApi.kt` | 同表对齐（WP-5） |
| 测试 | `core/tests/test_onboarding_guide.py`、`web/test/onboarding.test.ts`、`web/test/firstRunGuide.test.ts` 按 v2 重写 |

---

## 11 待确认（实现时必须回填，不许两端各自发挥）

1. **`answered` 写入时机**：本文按「进入某步即写」（§3）；WP-1 与 WP-3/5 需统一。
2. **`chat` 步是否要留痕**：现口径是「不写 `answered`」，若将来要统计「用户走到第 3 步」需另开字段，不许复用 `answered`。
3. **老用户判定里的「历史聊天记录」取哪个口径**：`sessions.list` 非空？还是 `sessions.list` 里存在非系统会话？实现前需与 Core 对齐一个具体判据（本文不写死 SQL/RPC 名）。
4. **`version` 不匹配的端上降级文案**：暂定「不挂导览、不提示」；若产品要提示，文案需先写进 [first-run-guide.md](first-run-guide.md)。

---

# 附录 A：首启主路径事实（FirstOpen / 加入链接 / `#join=` / 模型闸门）

> 本附录由原「首启：零选择直达第一个 Token」正文拆自同一份文档（2026-12-15），**内容没删，只重编号**，因为别处文档大量引用 `docs/design/onboarding.md` 的首启事实。
> 事实以工作区里**改完后的代码**为准（`web/src/components/FirstOpen.tsx`、`web/src/main.tsx`、`web/src/lib/{join,joinController,deviceSecret,noServer,engineSetup,localInstall}.ts`、`web/src/components/{Naming,NoModelEntry}.tsx`）。旧版文档里「四选一」「开屏问卷」以及登录口令那一整套（已移除，逐条见 [identity-system.md](identity-system.md) §9）的分支已全部删掉，不再保留。
> **本轮（`feat/onboarding-1plusn`）正在改首屏排版**：`FirstOpen` 按 `1+N`（Agent Computer）零常驻输入框重构（计划 §2.1；WP-2 / WP-4 / WP-5 分端实施）。A.1、A.2 的表格是**改前现状**，与计划冲突处**以计划 §2.1 为准**，合流后更新。A.3 起的加入链路、H5、模型闸门、算力链接落地事实本轮不改。
> 性质：只写现状与用户实际动作，不写方案、不估时间。对不上的地方集中在 A.10。

## A.0 一页结论

1. **首屏没有四选一**。桌面只有 `[ 在这台电脑上安装并开始 ]` 一个主按钮 + 一个万能粘贴框 + 底部极低调的 `我有 Linux 服务器 ›`；手机只有 `[ 扫码 ]` + 粘贴框。（**本轮 WP-2 按计划 §2.1 改为**：标题「设置你的 Agent Computer」+ 一句人话同位语 + 零常驻输入框 —— 主按钮「将这台电脑设为我的 Agent Computer」、次按钮「连接我已有的 Agent Computer」（点开才出单一「粘贴加入链接」框）、底部弱化入口「部署到远程 / 云端主机 ›」。）
2. **一个框认三种链接**：加入链接（`familiar://join#…` / `https://…#join=…`）→ 直接加入；算力链接（`https://familiar.yoliyoli.uk/s#…` / `FAMILIAR-…`）→ 电脑上暂存、连上后出确认框，**手机上不消费**并提示回电脑；入口地址 → 当服务器地址用。
3. **H5（iPhone / 浏览器）打开 `<入口>#join=<b64u>`**：擦掉地址栏 hash → Noise 兑换 → 静默 `POST /v1/auth/device` 种 Cookie → 直进。失败（过期 / 用过 / 连不上）落到加入页重贴一条。
4. **称呼那道拦屏没有了**（`NamingGate` / `NamingScreen` 已删）：连上后静默调一次 `naming.set({device, hint, lang})`，界面上不再问；「设置 › 称呼」还能改。
5. **进聊前有一道模型硬闸门**：`models.list` 说没有可用来源时不放人进空聊天，按 `models.engine_plan` 分两种——硬件够 → **只给一个按钮**「安装推理引擎（约 N 分钟、占 X GB）」；带不动 → 诚实拦截，只给算力链接输入框 + 折叠的「我自己的 API Key」。
6. **服务器先装也行**：`bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)"` 不带参数，装完终端打印二维码和加入链接（1 天、一次性），手机扫或桌面粘贴。
7. **过了模型闸门之后**才是导览：3 步 Spotlight 页面跳转 + 页内临时预制效果（`设置 › 数据源` → `目标` → `主要聊天`），退出即干净空态，见 [first-run-guide.md](first-run-guide.md)。

## A.1 四端首屏（改前现状，本轮按计划 §2.1 改写）

| 端 | 主按钮 | 次入口 | 说明 |
|---|---|---|---|
| **Mac App**（原生首启页 `macos/Sources/PamMac/FirstOpenView.swift`） | `[ 在这台电脑上安装并开始 ]`（已经装过是 `[ 启动这台电脑上的 Familiar ]`） | 粘贴框「已有链接？粘贴在这里」+「继续」；底部 `我有 Linux 服务器 ›` | 标题「欢迎使用 Familiar」，说明「装在这台电脑上就能开始。手机和别的电脑想接着用，用加入链接连过来。」；装的时候可以去做别的，装好会自动连上；失败会发通知并给出原因 |
| **Windows 壳**（web 首屏；壳带本机核 `local_core`） | `[ 在这台电脑上安装并开始 ]` → `localcore.install`，分步进度「准备运行环境 / 启动这台电脑上的 Familiar / 等它就绪」 | 万能粘贴框「已有链接？直接粘贴在这里」+ `我有 Linux 服务器 ›` | 装的时候可以离开这一页，装好自动切过去；没装成会发系统通知，回来还留着哪一步、什么原因（`lib/localInstall.ts`） |
| **桌面浏览器**（Mac / Windows） | `[ 在这台电脑上安装并开始（下载 Mac 版 / Windows 版） ]` → 打开下载页 | 万能粘贴框 + `我有 Linux 服务器 ›` | 浏览器里装不了本机核，所以主按钮给对应系统的安装包 |
| **Linux 电脑浏览器** | 没有可装的本机核 | 万能粘贴框 + `我有 Linux 服务器 ›`（页面明说「Linux 电脑只能把 Familiar 当服务器用」） | `localCoreOffer()` 认 Linux 时只给安装命令那一路 |
| **Android** | `[ 扫码 ]`（相机实时取景，扫到即加入；点了才申请相机权限，被拒退回粘贴） | 粘贴框「或粘贴链接」+ `我有 Linux 服务器 ›` | 手机自己跑不了 Familiar：文案是「扫码接上你电脑上的 Familiar，或粘贴它给你的加入链接。」 |
| **iPhone / 任意手机浏览器** | 扫码 / 粘贴加入链接；打开 `#join=` 链接直接进 | — | iPhone 上用的是**浏览器里的网页版**（Safari 打开服务器地址），没有安装包 |

web 首屏（Windows 壳、所有浏览器）标题是「开始使用 Familiar」，Mac App 的原生首启页标题是「欢迎使用 Familiar」；桌面那句说明是「Familiar 得在一台电脑或服务器上运行，才能替你做事、存你的数据。」；页面底部小字：「已经有 Familiar 了？在它的 设置 › 设备 › 添加手机或电脑 里生成一条加入链接（有效期最长 24 小时，只能用一次），粘贴到上面。」（`FirstOpen.tsx`，`joinLinkTtlText()` = `24 小时`，值来自 `lib/installHint.ts:14-17` 的 `JOIN_LINK_MAX_MIN = 1440`）。

计划 §2.1 同时对 Windows 壳提出两条补强（WP-2）：挂载时调已有 IPC `clipboard.share_code`（+ `share.check`）亮出算力欢迎卡、主按钮切成「安装并自动接上算力」；删除「Mac /」字样残留（`FirstOpen.tsx:140`、`web/src/i18n/en.ts:2752`，行号为本轮实查值）。

## A.2 万能粘贴框：一个框认三种链接

识别顺序（`lib/engineSetup.ts:81-92` `parseEntryInput`，并集 `lib/join.ts` 的 `findJoinLink`）：

| 输入 | 认成 | 做什么 |
|---|---|---|
| `familiar://join#<b64u>`、`familiar://join/#<b64u>`（Windows 壳规范化过）、`https://<入口>#join=<b64u>` | 加入链接 | 交给唯一的加入入口 `lib/joinController.ts`：只按链接里的名册顺序连、钉 `core_pub`、hello 带 `pairing_token`；成功后存会话 + 存 `pds_` + 种 Cookie |
| `https://familiar.yoliyoli.uk/s#FAMILIAR-…`、或只贴 `FAMILIAR-` 开头那串 | 算力链接 | **电脑**：`rememberFrom` 记来源、`savePendingCode` 暂存 + 壳里 `share.pending.set`，提示「算力链接已记下，装好 Familiar 后自动接上」；**手机**：不消费，提示「这是算力链接，请在电脑上打开 Familiar 后再用。」 |
| `https://主机[:端口]`、`host:port/h/<host_id>` | 入口地址 | 当服务器地址用（不是加入链接、也不是算力链接） |
| 别的（含带空格的整句） | 认不出来 | 提示「没认出链接。加入链接是一长串 familiar://join#… 或 https://…#join=…，算力链接是 https://familiar.yoliyoli.uk/s#…。」 |

- 同一时间只跑一个加入（`JoinController`）；加入中 / 已成功时再贴一条直接忽略，失败后可以重试；页面卸掉后迟到的结果丢掉（`lib/joinController.ts:1-5`）。
- `node_taken`（这台设备标识还占在对方 Familiar 上）时多给一个「换一个设备标识重试」；壳里 node_id 归原生管时不摆这个按钮。
- 本轮新增（计划 §2.3 / 冻结 §3.1）：Join 载荷里可选键 `s`（`share_code`）→ `JoinInfo.shareCode?`，配对成功后自动暂存并走算力确认，**不再让用户手贴第二条链接**。

## A.3 扫码加入（Android / 网页）

- 二维码由已登录设备生成：设置 › 设备 ›「添加手机或电脑」→ `devices.pairing.create` → **默认画紧凑的 `link`（`familiar://join#…`）**；`web_link` 只在有真实非中继 https 入口时作为「网页打开链接」辅助；有效期 1 天、只能用一次；倒计时显示「23 小时 59 分内有效」这种格式（`fmtRemaining`，不再出现 `1440:00`）。
- 扫码页（Android `JoinScan` / Web `QrLiveScan`）底部固定 **`[相册]`**（Android `PickVisualMedia` 零存储权限，Web `<input type=file accept=image/*>` + `jsQR` 本地解码，长边 ≤1600、原图+反色两次尝试）、`[手电筒]`（有闪光灯时）、`[粘贴链接]`、`[取消]`。**一级首屏不出现相册入口**；相机被拒或非 HTTPS 局域网时，扫码页内仍可用相册完成加入。
- 手机 `[ 扫码 ]` 用相机实时取景（web 用 `getUserMedia` + `BarcodeDetector`，不支持或没权限就退回相册/粘贴），认到即加入，不走「扫完再点确认」；同一次加入只发一次 `hello(pairing_token)`（Web 两阶段：先并发探 `/v1/health` 选最快入口，再只对胜出线路握手）。
- 名册里一条非回环地址都没有（纯本机核）时 Core 照签，名册里就是那条回环、另回 `loopback_only: true`（FIX-BUILD-META / D2-05：「只在这台电脑上自己用」也要能配对，端和 Core 在同一台电脑上照 127.0.0.1 真连得上）；端上据此不画二维码、不给「复制链接」，改成「这台电脑还没有对外地址」+「打开通道」入口，开成功（`network.updated`）自动重生成。名册里还有中继但没连上时照旧回 `no_reachable_entry`。
- 扫码页识别不出、链路失败、`node_taken` 时都要把真话给用户：Android `FirstOpenScreen` 渲染红色错误卡（`node_taken` 给「用新设备标识重试」，网络类错误逐条列出 LAN / 通道原因 + 「再试一次」）；Web `#join=` 失败透传到 `ReconnectGate`（预填链接 + 逐条 `tried` 诊断）。
- 加入失败的终态码只有 5 个（`unauthorized` / `node_taken` / `device_removed` / `client_too_old` / `wrong_core`）：立刻停手并把真话给用户；其余码（`too_many`、代理层塞的码等）只算「这条入口这次不可用」，继续试名册里的下一条（`lib/join.ts:96-110`）。

## A.4 H5：`#join=` 直进（iPhone / 浏览器）

1. 打开 `<https_entry>#join=<b64u>`（Core 的 `devices.pairing.create` 回的 `web_link`，载荷与深链完全一致）。
2. 模块加载时立刻 `takeHashJoinLink()`：取出整条链接，并 `history.replaceState` 把 hash 整段擦掉——令牌不留在地址栏、浏览历史、后端日志里（`lib/join.ts:35-42`、`main.tsx:101-103`）。
3. 走 Noise 兑换拿 `device_secret`，静默调一次 `POST /v1/auth/device` 把 HttpOnly cookie `pam_device` 种下（一年）；同时把 `pds_` 存进 localStorage / IndexedDB（`lib/join.ts:155-159`、`lib/deviceSecret.ts`）。
4. 直接进主界面。失败落到加入页让用户重贴一条（过期 / 用过 / 连不上）——不自动换地址重试。
5. 之后再打开同一个地址：会话 → `/v1/auth/device`（cookie / `pds_`）→ 本机免登录 → 要加入链接的整屏门，四级依次试；用户手动「清除站点数据」会把 cookie 和本地凭据一起清掉，那时要一条新的加入链接。

## A.5 称呼：不再拦屏

- `NamingGate` / `NamingScreen` 整屏阻断页已删（连带里面的旧登录输入框、已移除的恢复码弹窗、22 个多选标签）。现在连上后由 `App.tsx:76` 静默调一次 `silentNaming(c)` → `naming.set({device, hint, lang})`，Core 记下「问过了、用默认」，界面什么都不问。
- `hint` 来自端上已知的信息（Mac 壳给系统账户全名，其他端给「你」；语言、时区、平台一并带上）（`lib/naming.ts:24-49`）。
- 想改名字随时去 **设置 › 称呼**（`NamingForm`：怎么称呼你 / 怎么称呼我 + 随机取名 + 恢复默认，保存写回 USER.md 的「称呼」与 IDENTITY.md 的「名字」）。
- 首启不再先要名字，所以**第一句话就能问**；首屏（`FirstScreen`）保留 1 句问候 + 3 个一键首问。

## A.6 进聊前的模型硬闸门

`models.list.usable === false` 时，主聊天**不放人进空聊天框**（`pages/Chat.tsx:138-141,392` 用 `ModelGate` 换掉输入框）。闸门只看三件已有的事，0 个新 RPC、没有预热探针：

| 用到的东西 | 作用 |
|---|---|
| `models.list` | 现在有没有可用来源（`usable`），以及 `autosetup` 的进度 |
| `models.engine_plan` | 这台电脑的硬件能不能装本机引擎、要下多少 GB、大约多少分钟；装不了给出原因分类和下一步 |
| `models.autosetup` | 先让 Core 自己找引擎接上（本机在跑的直接登记；找到局域网的列出来点「接上」） |

两种摆法：

- **硬件够（`showInstall(plan)`）**：只给**一个**按钮「安装推理引擎（约 N 分钟、占 X GB）」，装完自动进聊；文案「这台电脑的硬件够用，装一个本机模型就能聊，不用配任何 key。」
- **带不动 / 装不了**：诚实拦截，不进空聊。给一句 `models.engine_plan` 写好的原因 + 下一步，下面只有：
  - 「粘贴朋友给的算力链接（最快，不用装东西）」输入框 + 「用这条」→ 认出来后出 `ShareAccept`（接受算力分享，同一链接只问一次）；
  - 折叠的「我自己的 API Key」→「去设置 › 模型」。
- 日常使用中模型失效时保留顶部单条恢复条（`variant="chat"`），不再换掉输入框。

本轮（计划 §2.4 / 冻结 §3.4）把判据收紧成：`installable === true` → 主推 `<EngineInstall />`，下方可展开「使用朋友的算力链接 / 填我自己的 API Key」；`installable === false` → 给清晰获取 Key / 索要算力链接指引（高配机不锁死、低配机零多余弹窗，D5 / D10）。

## A.7 算力链接的落地

| 场景 | 用户看到的 | 代码路径 |
|---|---|---|
| 在首屏粘贴算力链接（电脑） | 「算力链接已记下，装好 Familiar 后自动接上」 | `rememberFrom` + `savePendingCode`；连上后 `models.share_known` 问一次「这条链接是不是已经加过」，没加过才弹确认框 |
| 在首屏粘贴算力链接（手机） | 「这是算力链接，请在电脑上打开 Familiar 后再用。」 | 不消费、不暂存 |
| 进了主聊天、模型闸门里粘贴 | 输入框下方的「用这条」→ 接受确认框（谁分享的、多少额度） | `ModelGate` → `ShareAccept` → `models.share_redeem` / `share_add` |
| 打开朋友给的 `/s#…` 页面（手机） | 只读页：复制链接，回电脑打开（手机不消费算力） | `site/public/s.html` |
| 分享出去 | 设置 › 模型 ›「分享我的算力」→「生成一条算力链接」→「复制链接」 | `share.create` 默认 `max_members=1`、默认 30 天（可「长期有效」）、返回 `share_url` |

术语：算力分享这条线一律叫 **「算力链接」**（分享出去的整体叫「算力」，见 [glossary.md](glossary.md) §6）；它与「让一台设备加入你的 Familiar 的一次性码」**不是一回事**，别混用。

## A.8 引擎自动发现（用户不用选）

- **探测**：Core 自己探本机端口（在跑的 → 停着的 systemd / docker），`lan=true` 时再扫所在 /24 的常见引擎端口；读 `/v1/models`（Ollama 读 `/api/tags`）确认是引擎，按 `owned_by` 认 `kind`。
- **登记**：`models.adopt`（走 `models.set`，三项真实请求通过才保存）；同地址同模型已有来源就更新那条。
- **自动接上**：`models.autosetup` 在没有可用来源时才动；本机在跑的引擎直接登记（自己的机器，不问），局域网里找到的只列出来让用户点「接上」。触发点：Core 启动后、`models.list` 发现没有可用来源时（后台、30 秒一次）、端上显式调用。
- **一键安装**：`models.engine_install` / `models.engine_progress`（与就绪页「安装推理引擎」同一个实现），估算和进度的话由 Core 写好，端上只显示。

RPC 一览（都在 `model/engines.py` / `model/model_sources.py` 已注册）：

| 方法 | 参数 | 返回要点 |
|---|---|---|
| `models.discover` | `{lan?}` | `{engines:[{kind,name,base_url,where,state,models,model,registered,source_id,n_ctx}], machine, scanned_lan, ms}` |
| `models.adopt` | `{base_url, model?}` | `{saved,id,name,model,checks,error?}` + `models.list` 的字段 |
| `models.autosetup` | `{lan?}` | `{status: already/ok/choose/none/failed, adopted?, candidates, reason}` |
| `models.engine_plan` | `{}` | `{ok,label,download_gb,minutes,disk_need_gb,gpu,vram_gb,reason,fail_code,fail_text,progress}` |
| `models.list` | `{}` | 来源列表 + `usable` + `autosetup:{state,last}` |

## A.9 「我有 Linux 服务器 ›」这条路

- 点进去**直接开始**，不用先点一下：Core（或中继）这边出接入码 → 显示一条 `bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)"` 命令（带码）→ 等服务器上线（通常 1 分钟内）→ 自动进主界面；刷新过就接着等原来那条接入码（`FirstOpen.tsx` 的 `OwnMachineSetup`）。
- 也可以**服务器先动手**：在服务器上跑不带参数的那条 `bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)"`，脚本自己向中继要接入码、注册、启动，结尾打印二维码和 `familiar://join#…` 链接（1 天、一次性）；把链接粘进「粘贴终端里的加入链接」框即可。
- 这条一次性码由 Familiar 在线生成，只用来让服务器接上这台设备，不带用户数据；卡片上写「加入码还能用 N 分钟」（端上文案原文，`FirstOpen.tsx:148`）。**它与「算力链接」是两回事**：那条码是配对凭证，算力链接是分享出去的算力，任何文案都不许把两者互换。
- 没有自己的机器也不想租：页面上还有「买云主机」（站点 `/hosting`）。

## A.10 与代码 / 其它文档对不上的地方（本轮只记不改，实现 Worker 依计划改）

| 位置 | 现象 | 判定 |
|---|---|---|
| `web/src/components/FirstOpen.tsx:140`、`web/src/i18n/en.ts:2752` | 仍有「在你的机器（Mac / Linux）终端里运行：」 | **计划 D6 要删**（WP-2；计划原文写的行号是 `141` / `2613`，本轮实查为 `140` / `2752`） |
| `web/src/pages/Devices.tsx:214` | 「添加手机或电脑」步骤 2 的文案还写「选『已有 Familiar，添加这台设备』」，这个选项在首屏已经不存在 | **代码文案过期**（WP-2 范围） |
| `web/src/pages/Devices.tsx:202` | 注释写「30 分钟、用一次」，实际是 1 天 | **注释过期** |
| `proto/CONTRACT.md`「扫码加入」段 | 仍写「`expires_in:300`、5 分钟」 | **契约过期**（WP-1 范围） |
| `core/src/pam/agent_ingest/__init__.py:57` | `START_DELAY_S = 20` 仍在首拍前生效（计划要求冷启动去掉首次 20 秒干等，只留给全量回填） | **待 WP-1 改**（计划原文行号 `:52`，实查 `:57`）；`sources.py` 里也还没有 `dsh` 源 |
| `docs/design/permission-onboarding.md`、`phone-permission-onboarding.md` | 讲 Android 权限中心与手机配对，与本文无冲突（术语「加入码」在那里指配对凭证，正确） | **保留不改** |
| `docs/design/first-run.md` | 讲首启时序与测量，其「引导最多一屏」是历史口径 | **保留不改**（不是导览文档） |
| 旧「Mac / Android SSH 表单」「选引擎 → 测试 → 登记」界面 | 现行代码里已不存在（首屏只剩安装 / 扫码 / 粘贴 / 服务器命令） | **已由本附录取代** |
| 旧 `docs/design/first-run-guide.md`（5 屏引导） | 已整份废止，改为 3 步 Spotlight 页面跳转导览 | **见 [first-run-guide.md](first-run-guide.md)、本文 §9** |

## A.11 复验命令（只读）

```bash
cd /Users/yoligehude/fg-onb/integ   # 集成分支 feat/onboarding-1plusn；主仓 /Users/yoligehude/Documents/Familiar147 只读

# 首屏只有「安装并开始 / 扫码」+ 万能粘贴框 + 我有 Linux 服务器（改前现状；本轮 WP-2 会改）
rg -n '在这台电脑上安装并开始|已有链接？直接粘贴在这里|我有 Linux 服务器|扫码' web/src/components/FirstOpen.tsx
rg -n 'fo_scan_btn|fo_own_server|fo_welcome_desc' android/app/src/main/res/values/strings_first_open.xml

# 三种链接的识别
rg -n 'function parseEntryInput' -A 12 web/src/lib/engineSetup.ts
rg -n 'const RE =' -A 2 web/src/lib/join.ts

# H5 #join= 擦 hash + 种 Cookie
rg -n 'takeHashJoinLink|replaceState' web/src/lib/join.ts
rg -n 'plantDeviceCookie' web/src/lib/join.ts web/src/lib/client.ts

# 称呼拦屏已删、改成静默一次
rg -n 'silentNaming' web/src/App.tsx web/src/components/Naming.tsx
rg -n 'NamingGate|namingGate' web/src core/src     # 预期无命中

# 模型硬闸门
rg -n 'ModelGate|needsModel' web/src/pages/Chat.tsx web/src/components/NoModelEntry.tsx
rg -n 'models.engine_plan|models.autosetup' core/src/pam/model/engines.py web/src/components/NoModelEntry.tsx

# 1 天 TTL 文案
rg -n 'JOIN_LINK_MAX_MIN|joinLinkTtlText' web/src/lib/installHint.ts
```

## A.12 没验证的

- 没在真机 / 真浏览器里走完首屏四条路（本附录只读代码与文案）：安装并开始、扫码、粘贴加入链接、粘贴算力链接。
- 没跑 `web` 前端单测（`bash web/test/run_all.sh`）与 Android 单测；相关用例（`firstOpenFailures`、`joinLinkTtl`、`deviceSecret`、`localInstall`）以代码为据。
- 没对线上站点 / 中继发请求：`/install` 命令里用的地址、`/s` 页面的现行文案未核实。
