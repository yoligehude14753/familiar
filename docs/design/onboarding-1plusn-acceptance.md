# onboarding 1+N 验收单（D1–D10 + 真机闭环）

> **口径**：计划 `familiar_onboarding_dev_plan.md` 第五节（死路径 D1–D10 与已提出问题全覆盖核对表）+ 第六节（同步文档 + 4 项真机闭环实测）；导览与状态机的逐字事实见 [first-run-guide.md](first-run-guide.md) 与 [onboarding.md](onboarding.md)，接口见 [CONTRACT-1plusn.md](../../../CONTRACT-1plusn.md) §3。
> **用法**：每条都给「怎么复现 → 期望现象 → 失败判据」，`- [ ]` 勾选表示**已在本轮基线（`432fc966` 起）真机/真命令上验证通过**。没跑过的留空，并在报告里写「未验证 + 原因」，不许先勾后补。
> **记录头**：执行人 `______`｜日期 `______`｜分支 / 提交 `______`｜设备 `______`

---

## A. D1–D10 对照表（计划第五节）

| 勾 | 编号 | 问题 | 归属 WP |
| :- | :-- | :-- | :-- |
| - [ ] | **D1** | 手机纯新 / 拿到算力链接无闭环 | WP-5 |
| - [ ] | **D2** | 浏览器带算力下载后跨 origin 丢码 | WP-2 |
| - [ ] | **D3** | Win 壳首屏缺剪贴板识别 + 隐瞒算力链接 | WP-2 |
| - [ ] | **D4** | 弹窗盖死 `ModelGate` + 无效选项 + 二次确认 | WP-1 / WP-3 / WP-5 |
| - [ ] | **D5** | 高配机 `ModelGate` 锁死只给装 Strata | WP-2 / WP-5 |
| - [ ] | **D6** | 第二页残留「Mac / Linux 终端」 | WP-2 |
| - [ ] | **D7** | 旧审批卡死页 & 清盘重装 `WrongCoreError` | WP-0 / WP-2 |
| - [ ] | **D8** | Mac 拖废纸篓留僵尸 `launchd` | WP-4 |
| - [ ] | **D9** | 纯本机核 `no_reachable_entry` 卡住出码 | WP-2 / WP-5 |
| - [ ] | **D10** | 空手低配机无 Key 无算力停在闸门 | WP-2 |

### A.1 D1 — 手机纯新 / 拿到算力链接无闭环（WP-5）

- **怎么复现**：全新安卓机装包（或清数据），首屏不填任何东西；再拿一条别人给的算力链接（`https://familiar.yoliyoli.uk/s#FAMILIAR-…`）粘进手机的粘贴框。
- **期望现象**：手机首屏有两条出口 —— ①「一键复制下载页 + 算力链接发给电脑」；②「部署云主机」；文案不再出现「我有 Linux 服务器」。手机端**不消费**算力链接，提示回电脑打开。
- **失败判据**：两条出口缺一条；或手机上把算力链接当加入链接去连；或仍出现「我有 Linux 服务器」。

### A.2 D2 — 浏览器带算力下载后跨 origin 丢码（WP-2）

- **怎么复现**：桌面浏览器带算力链接打开站点下载页（`site/public/s.html`）→ 点下载 → 打开装好的桌面 App。
- **期望现象**：点下载时算力链接被**强制写入系统剪贴板**并给出明确提示；桌面 App 首屏自动续接（亮出算力欢迎卡 / 主按钮变「安装并自动接上算力」），无需再手贴。
- **失败判据**：剪贴板里没有算力链接；或 App 首屏没续接、要用户重贴；或跨 origin 后链接丢失无提示。

### A.3 D3 — Win 壳首屏缺剪贴板识别 + 隐瞒算力链接（WP-2）

- **怎么复现**：`llmini`（Windows 低配主机）。A 路径：先复制一条算力链接到剪贴板，再冷启 Familiar Windows 壳。B 路径：首屏粘贴算力链接。
- **期望现象**：挂载时调 `clipboard.share_code`（+ `share.check`）自动亮出算力欢迎卡，主按钮切成「安装并自动接上算力」；装完自动兑算力，不再要求第二条链接。
- **失败判据**：剪贴板里有码但首屏无所表示；或装完还要用户手贴一次算力链接。

### A.4 D4 — 弹窗盖死 `ModelGate` + 无效选项 + 二次确认（WP-1 / WP-3 / WP-5）

- **怎么复现**：`llmini` 全新数据目录 → 装本机核 → 观察进聊前看到什么；配好模型（本机引擎或算力链接）后进主界面，观察导览。
- **期望现象**：装完 Core **直见 `ModelGate`**，没有任何配置弹窗压在上面；配好模型进主界面后出现 **3 步 Spotlight 页面跳转 + 页内预制效果导览**（`设置 › 数据源` → `目标` → `主要聊天`），第 3 步点「开始使用」后弹扫码加手机轻卡；退出后 `数据源` / `目标` / `主聊天` **各页均为干净空态**。
- **失败判据**：出现旧 5 屏（naming / connect / model / permissions / try）任一屏；或导览盖住 `ModelGate`；或退出后任一页残留示例记录（数据源多出一行、目标多出一行、聊天里有示例消息）。

### A.5 D5 — 高配机 `ModelGate` 锁死只给装 Strata（WP-2 / WP-5）

- **怎么复现**：高配 Mac（或高配 Windows），`models.list.usable === false` 时进主聊天。
- **期望现象**：`models.engine_plan.installable === true` → 主推「安装推理引擎」；下方**可展开**切换到「使用朋友给的算力链接 / 填我自己的 API Key」，两条路都能走通。
- **失败判据**：只有安装按钮、没有其它入口；或展开区点了无反应。

### A.6 D6 — 第二页残留「Mac / Linux 终端」（WP-2）

- **怎么复现**：`rg -n "Mac / Linux" web site windows android macos --glob '!*.md'`；并在 Windows 壳 / 浏览器首屏第二页肉眼确认。
- **期望现象**：命中数为 **0**（历史文档 / 日志除外）。
- **失败判据**：仍命中用户可见代码（本轮实查基线里 `web/src/components/FirstOpen.tsx:140` 与 `web/src/i18n/en.ts:2752` 命中，属待修项）。

### A.7 D7 — 旧审批卡死页 & 清盘重装 `WrongCoreError`（WP-0 / WP-2）

- **怎么复现**：① 用本轮基线（`432fc966` 起）打出的包冷启全新设备；② 把主机 Core 彻底清盘重装（新 `host_id`），旧手机的 `N` 再连。
- **期望现象**：① 不再出现旧 6 位审批码「这台设备没有被允许」卡死页；② 旧 `N` 撞 `WrongCoreError` 时有一键「扫码 / 粘贴新加入链接」重连入口，点完能恢复。
- **失败判据**：出现旧审批卡死页；或 `WrongCoreError` 页只有报错没有脱困按钮。

### A.8 D8 — Mac 拖废纸篓留僵尸 `launchd`（WP-4）

- **怎么复现**：Mac 上把 Familiar.app 拖进废纸篓（不卸载）→ 重装同一版本 → 打开。
- **期望现象**：重装时检测到指向失效路径的 `launchd` plist 并**自动修复**，Core 正常起来并连上。
- **失败判据**：重装后 Core 起不来 / 连不上，`launchctl list` 里仍指着废纸篓路径。

### A.9 D9 — 纯本机核 `no_reachable_entry` 卡住出码（WP-2 / WP-5）

- **怎么复现**：只有本机核（名册里只有回环，没有公网 / 中继入口）的机器，打开设置 › 设备 › 添加手机或电脑。
- **期望现象**：页内直接给一键「打开通道 / 开启局域网远程通道」开关；开启成功（`network.updated`）后**自动刷出二维码**，不需要用户退出重进。
- **失败判据**：只显示 `no_reachable_entry` 错误；或开了通道仍不出码、要手动刷新页面。

### A.10 D10 — 空手低配机无 Key 无算力停在闸门（WP-2）

- **怎么复现**：低配机（`installable === false`，例如带不动 Strata 的旧机），没有任何 API Key、没有算力链接，进主聊天。
- **期望现象**：`ModelGate` 给**清晰指引**：怎么获取 API Key（哪个入口、填在哪）、怎么向朋友索要算力链接；一句话说明为什么这台机器装不了本机模型。
- **失败判据**：停在死页（只有原因没有下一步）；或原因文案重复（如「这台机器跑不动 Strata 这台机器跑不了 Strata」）。

---

## B. 第五节其余三条（同一张表，别漏）

| 勾 | 编号 | 问题 | 归属 WP | 期望现象 | 失败判据 |
| :- | :-- | :-- | :-- | :-- | :-- |
| - [ ] | **6.1-④** | Strata 文案重复 +「加入码」+ 误弹「模型都连不上」 | WP-1 / WP-2 | `llmini` 上：无重复句子；算力分享语境不出现「加入码」（统一「算力链接」）；全新未配模型的核不弹「模型都连不上」主动卡（交给 `ModelGate`） | 复现任一旧现象；或 `rg "加入码" web core/src macos android --glob '!*.md'` 不为 0（用户可见处） |
| - [ ] | **6.2** | 设置 › 模型「+ 添加模型来源」缺「本地算力」 | WP-2 / WP-5 | Web 与 Android 的「+ 添加模型来源」列表里，API 服务商之后**可见「本地算力」**；点选后联动 `models.engine_plan`（可装 → `<EngineInstall />`；不可装 → 原因）与 `models.discover`（已有引擎一键接上） | 列表里没有「本地算力」；或点了没联动 |
| - [ ] | **≤1 次链接** | Join 载荷可选自带 `share_code`（`s`） | WP-1 / WP-2 / WP-4 / WP-5 | 带 `s` 的 Join 链接在两端**一次配对同时挂载算力**，全流程没有第二次粘贴 | 需要再贴第二条链接；或 `s` 被忽略、配对后仍停在 `ModelGate` |

---

## C. 真机闭环实测（计划第六节 4 项）

### C.1 `llmini` Windows 低配主机（算力链接冷启 + 无误报卡 + 3 步导览 + 扫码装手机卡）

- **怎么复现**：
  1. `llmini` 全新数据目录，冷启 Familiar（Windows 壳）。
  2. 开壳前把一条可用算力链接放系统剪贴板。
  3. 走完装本机核 → `ModelGate`（用算力链接接上）。
  4. 进主界面，看导览三步，第 3 步点「开始使用」。
  5. 再点进 `数据源` / `目标`，再回 `主聊天`。
- **期望现象**：
  - 首屏自动亮算力欢迎卡，主按钮为「安装并自动接上算力」；
  - 装完**直见 `ModelGate`**，无配置弹窗、无「模型都连不上」误报卡、无 Strata 文案重复；
  - 导览严格 3 步（`1/3` `2/3` `3/3`），路由依次为 `#/settings?p=data-sources` → `#/goals?v=handoff` → `#/chat`，页内数字与文案逐字同 [first-run-guide.md](first-run-guide.md) §3；
  - 「开始使用」后：干净空 `#/chat` + 顶部「把 Familiar 装到手机上」轻卡（标题 / 正文 / 两按钮逐字），点「扫码装到手机」直接出二维码弹窗；
  - 之后 `数据源` / `目标` 都是真实空态。
- **失败判据**：任何一条不符；尤其：导览前先弹配置窗、导览中途出现第 4 步、退出后任一页有示例残留、「跳过」或 `Esc` 也弹了手机卡。

### C.2 高配 Mac（Strata 与算力 / Key 双可选 + 设置 › 模型「本地算力」）

- **怎么复现**：高配 Mac 全新安装 → 停在 `ModelGate`（不选任何东西，观察选项）→ 分别走「安装本机引擎」与「算力链接 / API Key」两条路各一次 → 进 设置 › 模型 ›「+ 添加模型来源」。
- **期望现象**：`plan.ok === true` 时安装是主推，下方可展开切换算力链接 / API Key，两条都能通；设置 › 模型 里 API 服务商之后有「本地算力」，点选联动安装计划与引擎发现（已跑的 Ollama / LM Studio 可一键接上）。
- **失败判据**：高配机被锁死只能用安装；或「本地算力」项缺失；或接上后 `models.list.usable` 仍为 false。

### C.3 Android 扫码 + iPhone Safari `#join=`（含附带 `share_code` 一次配对）

- **怎么复现**：
  1. 电脑上 设置 › 设备 › 添加手机或电脑 → 生成二维码（带 `s` 的算力场景：目标 Core 未配模型时由分享方生成带 `share_code` 的加入链接）。
  2. Android 用相机扫该码；iPhone Safari 打开 `#join=<b64u>` 链接。
  3. 配对完成后检查：是否还要再贴一条算力链接 / 还停在 `ModelGate`。
- **期望现象**：两端都是**一次配对直接可用**：Android 扫完进主界面；iPhone Safari 打开即进（地址栏 hash 被擦掉、Cookie 种下）。带上 `s` 时自动挂载算力，**全流程只有一次输入**。
- **失败判据**：需要第二次粘贴；或 `#join=` 后 hash 仍留在地址栏；或配对成功但 `ModelGate` 仍拦着；或出现 `node_taken` 无「换设备标识重试」。

### C.4 OTA 覆盖升级与 5 种重装（不卡死、不重弹导览）

逐条勾：

- [ ] **OTA 覆盖升级**：保留壳配置 + `.pam-solo` / `.pam-own`（Mac `renew-core`、Win `core-keeper`、Linux `install_core.sh --update`、Android 保留 `device_secret`）→ 期望**直进主聊天页，不进首屏、不重弹导览**；失败判据：升级后落到首屏，或导览重新出现。
- [ ] **清壳配置、留 `.pam-solo` 重装**：点主按钮检测到已有 Core → 期望**跳过重装直接接回**；失败判据：重复装一遍 Core 或要求重新配对。
- [ ] **彻底清盘重装 `1`**：期望生成新 `host_id`，旧 `N` 撞 `WrongCoreError` 时一键脱困重连（见 A.7）；失败判据：旧设备永久卡死、无脱困入口。
- [ ] **重装 `N` / 清 Safari 缓存**：Android / 桌面回首屏、iPhone H5 落 `ReconnectGate` → 期望重扫 / 重贴 **1 次** Join 链接即恢复；`node_taken` 时给「换设备标识重试」；失败判据：需要多次输入，或无 `node_taken` 出口。
- [ ] **Mac 拖废纸篓残留 `launchd`**：期望重装自动修复失效 plist（见 A.8）；失败判据：Core 起不来。

---

## D. 导览与状态机自身的验收（本轮新增，必须一起勾）

- [ ] **门禁四条**：`usable === false` / 无 Core / 访客页（`#/shared/<tok>`、`#/inspiration-public`）/ `completed === true` 四种情况各测一次 → **导览都不出现**；失败判据：任一情况出现覆盖层。
- [ ] **v2 回包**：`onboarding.state` 回 `{version:2, answered, completed, completed_at}`；`answered` 只含 `data_sources` / `goals`；失败判据：出现 `version:1`、出现 `chat` 或旧屏 id。
- [ ] **老用户不强弹**：v1 已 `completed_at` 的库、或已有历史聊天的库，升级后进主界面 → 无导览；失败判据：弹出导览。
- [ ] **零脏写**：导览期间 `数据源` / `目标` / 聊天全程只读（开关禁用、输入框不发消息），退出后 Core 侧 `ingest.*` / `goals.*` / `sessions.*` 无新增演示记录；失败判据：任一 RPC 写入、或任一页残留示例。
- [ ] **退出三路**：`开始使用` / `跳过` / `Esc` 各测一次 → 都停在干净空 `#/chat`；仅「开始使用」出手机卡；失败判据：三路行为不一致，或残留覆盖层。
- [ ] **重新看一遍**：设置 ›「重新看一遍引导」→ `onboarding.reopen`（`completed_at` 清空、`answered` 保留）→ 从 `1/3` 重新开始；失败判据：点了没反应，或从中间某步开始。
- [ ] **多端收起**：Web 挂着导览时在另一端点「开始使用」→ 本端收到 `onboarding.updated` 后立即收起；失败判据：本端仍继续讲。
- [ ] **Web / Android 逐字一致**：同一批步序、进度、气泡正文、按钮文案逐字比对（含 zh / en：`示例` ↔ `Sample`）；失败判据：任何一处不一致，或 Android 仍显示 `第 %1$d/5 步`。

---

## E. 验收命令（真跑，输出贴进报告）

```bash
# Core（串行跑，被锁挡住就换 --lock 重试）
ops/run_core_pytest.sh --quick-gate tests/test_device_pairing.py tests/test_engine_win.py tests/test_proactive.py tests/test_b6_rpc_contract.py
ops/run_core_pytest.sh --quick-gate tests/test_onboarding_guide.py

# Web
cd web && bash test/run_all.sh firstRunGuide onboarding tourPreview && npm run check:i18n && npm run build:zh && npm run build:en

# Windows 壳
cd windows && npm test

# macOS
bash macos/scripts/test_first_open.sh && bash macos/scripts/test_install_progress.sh

# Android（需 JAVA_HOME / ANDROID_HOME；跑不了就写「未验证 + 原因」）
cd android && ./gradlew testCnDebugUnitTest

# 全局拒绝项
rg "Mac / Linux" web site windows android macos --glob '!*.md'      # 预期 0
rg "加入码" web core/src macos android --glob '!*.md'                # 预期 0（用户可见处）
rg "第 %1\$d/5 步" android/app/src/main/res                          # 预期 0
```

---

## F. 汇总

| 区块 | 条数 | 已过 | 未过 | 未验证 |
| :-- | :- | :- | :- | :- |
| A. D1–D10 | 10 | | | |
| B. 附加三条 | 3 | | | |
| C. 真机闭环 | 4（C.4 内含 5 小条） | | | |
| D. 导览 / 状态机自身 | 8 | | | |

**结论**：`______`（完成 / 部分完成 + 哪几条没做完、为什么）
