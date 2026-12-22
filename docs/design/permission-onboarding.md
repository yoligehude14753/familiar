# 手机授权：一屏引导、自动打勾（权限中心）

范围：Android 上 Familiar 要的全部系统授权，怎么让一个**从没开过开发者模式的新用户**最快开齐。功能描述，不写时间估算；界面上不加解释 / 同意类文案（只有固定控件文字和系统页上要点哪一句）。

结论先说：**主路径早就是 Mika 的做法**（无线调试配对一次 → 拿到 shell 身份 → 一次开齐 20 多项）。用户已拍板的定稿结论（§6）落在这一版：**不做机型匹配**，所有手机走同一个通用流程；小米 / 红米只多列三个开关；配对一页自动打勾并放 3 个图标；无障碍出现但默认可跳过；通知权限第一次打开就问；自动开无线调试加用户开关；引导文案不教用户开「开发者模式」。

## 1. Mika 怎么做（带证据）

参考代码在 `<WORKDIR>`（commit `7172c91`，Apache-2.0；仓库内摘录和对照在 `third_party/mika/shell-grant-all.md`、`docs/design/phone-on-its-own.md`）。

| 问题 | Mika 的答案 | 证据 |
|---|---|---|
| 要不要 Shizuku / Device Owner / Work Profile | **都没有**。全仓搜 `Shizuku`、`DeviceOwner`、`ProfileOwner`、`DevicePolicy` 零命中 | `rg -n "Shizuku\|DeviceOwner\|ProfileOwner\|DevicePolicy" <WORKDIR>` 无输出 |
| 怎么拿到 shell（uid 2000） | **应用内自己做无线调试配对**：用户在系统「使用配对码配对设备」里看到 6 位码 → 填在 Mika 的通知（RemoteInput）里，或无障碍开着时 Mika 直接读屏幕上的码；之后 Mika 用 adb 协议连本机，起内置助手 | `app/.../cap/phone/setup/PairingCoordinator.kt`、`PairingNotifier.kt`、`PairingCodeReader.kt`、`BuiltinShellManager.kt`；`core/.../shell/BuiltinShellEngine.kt` |
| 要不要开发者模式 | **要**（连点版本号 7 次、打开 USB 调试、打开无线调试）。Mika 自己的文档写明安卓绕不过去 | `docs/setup-guide.md` 第 1、2、4 步 |
| 引导长什么样 | 六步清单（开发者选项 / USB 调试 / 无障碍 / 无线调试 / 配对码 / 自动连接），**每步读系统开关自动打勾**，读不到的给「我已经打开了，下一步」，失败时指出最可能该回哪一步 | `core/.../shell/PhoneSetupFlow.kt`（`SetupInputs`、`view()`、`SetupSuspect`）、`app/.../ui/PhoneSetupScreen.kt` |
| 拿到 shell 后怎么授权 | 连接一可用就跑 `pm grant <包> WRITE_SECURE_SETTINGS`、`cmd deviceidle whitelist +<包>`、`settings put secure enabled_accessibility_services …` + `accessibility_enabled 1`；记 `applied` / `declined`，只补「要且没开过」的 | `core/.../shell/RecoveryPermissions.kt:67-86`、`BuiltinShellRecovery.start()`（`permissions.applyWhenRunning`） |
| 其余权限（麦克风、照片…） | **不预先要**，清单只声明通知、麦克风、照片等几项，用到时逐个弹系统框；手机上的事都经 shell 身份的助手做，不靠 App 自己的权限 | `app/src/main/AndroidManifest.xml`（`uses-permission` 只有十来条）；`third_party/mika/shell-grant-all.md` 第一节 |
| 厂商页（自启动 / 后台弹出 / 锁屏显示 / 省电） | **没有任何厂商页**。小米 / 华为 / OPPO / vivo / 三星的字样只出现在翻译文案和一个测试里 | `rg -il "miui\|hyperos\|oppo\|vivo\|huawei\|samsung\|autostart" <WORKDIR>` 只命中 `strings_*.xml`、`docs/dev/architecture.md`、一个测试，没有 Intent 代码 |
| 安卓版本 | 内置助手 `MIN_SDK = S`（安卓 12）；文档写「安卓 11 能装但不能操作 App」 | `BuiltinShellManager.kt:236`、`docs/setup-guide.md` 开头 |
| 没有无线调试的手机 | 退到电脑 USB 启动同一个助手（`usb-start.sh`） | `docs/setup-guide.md`「另一种办法」、`setup/UsbStartScript.kt` |

一句话：Mika 的「几乎不用授权」= **App 自己只要很少的权限，其余全由 shell 助手代做**；shell 的来源就是新手机上连点版本号后在手机上自己配对，不要电脑。

## 2. 我们和它的差距

| 项 | Mika | Familiar（本版之前） | 本版 |
|---|---|---|---|
| 无线调试配对（不要电脑） | 有 | 有，且更省：不要 USB 调试；开发者选项一开自己跳无线调试页；无障碍开着时替点（`PairingNav`） | 同 |
| 配对页自动检测、打勾 | 有（六步） | **没有**：编号文字，用户自己判断做到哪 | 有：`PermGuide.pairMarks` 每秒读开关，做完打 ✓、下一步亮起 |
| shell 开权限的范围 | 4 项 | 全部 20 多项（运行时权限、通知使用权、使用情况、电池白名单、小米私有 appop、小米不冻结名单）并回读核对 | 同 |
| 厂商页 | 无 | 只有小米（专有权限页 + 自启动）；其它厂商只在权限页一行盲跳、首次引导里没有 | 华为 / 荣耀 / OPPO / vivo / 三星 / 魅族补进首次引导（`VendorPerms`），按这台手机真有的页列 |
| 受限制的设置（从网页装的包，安卓 13+） | 建议跳过无障碍，配对后自己开 | 同，且逐行写解锁步骤 | 同 |
| 安卓 11 | 不支持 | 不支持（`ShellChannel.MIN_SDK = 31`） | 不变，列为待拍板 |
| 失败后回到哪一步 | `SetupSuspect` 指出最可能的一步 | 小米「USB 调试（安全设置）」单独一页重试，其余进逐项引导 | 不变 |

## 3. 完整授权清单

本表的「无 shell」列是无限制模式下不配对时的引导。受限模式（默认）首次打开只要通知和后台运行（小米另加自启动），不推无线调试配对；表里其余能弹框的项改为节点命令第一次用到时问一次，问过就不再主动问（`node/PermGuide.kt` 文件头）。

「无 shell」= 用户不配对、一项项手动开；「有 shell」= 配对成功后 `ShellGrants`（`hands/shell/ShellGrants.kt`）代开。触点数按代码里的引导路径数（点一下算 1 次），未计时，仅用来比较。

| 授权项（权限页 key） | 系统怎么开 | 无 shell：现在怎么引导 | 触点（无 shell） | 有 shell | 要开发者模式？ |
|---|---|---|---|---|---|
| 通知 `notifications`（安卓 13+） | 系统授权框 | 首次打开批量申请 | 1 | `pm grant` | 否 |
| 短信读取 `sms`、发送 `sms_send` | 系统授权框（同一组） | 批量申请，「始终允许」由用户在框里选 | 1 | `pm grant` | 否 |
| 通讯录 `contacts`、日历 `calendar` / `calendar_write`、通话记录 `call_log`、打电话 `phone_call` | 系统授权框 | 批量申请 | 各 1 | `pm grant` | 否 |
| 麦克风 `microphone` | 系统授权框 | 批量申请 | 1 | `pm grant` | 否 |
| 相册和视频 `photos`、录音 `recordings` | 系统授权框 | 批量申请；只给了图片的补问视频 | 1–2 | `pm grant`（含媒体位置） | 否 |
| 位置 `location` | 系统授权框（精确 + 使用时） | 批量申请 | 2 | `pm grant` | 否 |
| 后台位置 `location_always` | 应用信息 › 权限 › 位置 › 始终允许 | 权限页一行，跳应用信息页 | 4 | `pm grant ACCESS_BACKGROUND_LOCATION` | 否 |
| 健康 `health` | Health Connect 授权页 | 权限页一行；安卓 14 以前要先装 Health Connect | 3+ | `pm grant android.permission.health.*` | 否 |
| 通知使用权 `notifications_access` | 设置 › 通知使用权 › 开 Familiar | 引导页逐项跳 | 3–4（受限制的设置再 +4–5） | `cmd notification allow_listener` | 否 |
| 使用情况访问 `usage_access` | 设置 › 使用情况访问 › Familiar | 引导页逐项跳 | 3 | `appops set GET_USAGE_STATS allow` | 否 |
| 忽略电池优化 `background` | 系统确认框 | 引导页逐项跳 | 1 | `cmd deviceidle whitelist +` | 否 |
| 无障碍 `accessibility` | 设置 › 无障碍 › 已下载的应用 › Familiar | 引导页逐项跳；有 `WRITE_SECURE_SETTINGS` 时 Familiar 自己开 | 4–5（受限制的设置再 +4–5） | 自己开（`A11yGrant`） | 否（但 `WRITE_SECURE_SETTINGS` 本身要 shell 授） |
| 安装未知应用（App 内升级） | 系统「允许此来源」框 | 第一次升级时系统弹 | 2 | `appops set REQUEST_INSTALL_PACKAGES allow` | 否 |
| 悬浮窗 | — | **不需要**：清单没有 `SYSTEM_ALERT_WINDOW`，代码不画悬浮窗（右上角防冻小点用无障碍浮层） | — | — | — |
| **手机助手 `phone_shell`**（后台屏上替你点 App） | 无线调试配对 | 引导页第一页「开启无线调试并配对」 | 见 §4 | — | **是**（唯一必须） |
| 小米：通知类短信 / 锁屏显示 / 后台弹出界面 | 安全中心应用权限页（HyperOS 在「其他权限」里） | 引导页一项「小米专有权限」，三个开关各自显示开没开 | 约 10 | `appops set <包> 10018 / 10020 / 10021 allow`，要小米「USB 调试（安全设置）」 | 否（手动）；shell 路径要 |
| 小米：自启动 | 安全中心自启动页 | 同页链接「打开自启动设置」 | 3 | `appops set <包> 10008 allow` | 否（手动） |
| 小米：锁屏通知 / 悬浮通知 | 本应用通知设置 | 只在权限页一行（shell 也开不了，存在系统界面自己的库里） | 4 | **开不了** | 否 |
| 小米：不被冻结 | 电量管理名单 | 无手动路径（右上角小点兜底） | — | `MIUI_NO_FREEZE` 名单 | 要（只有 shell 能写） |
| **其它厂商：自启动 / 后台运行** | 各家手机管家页 | 本版新增，引导页两项（见 §5） | 各 3 | 不能（无公开命令） | 否 |

要点：

- **只有「手机助手」必须开发者模式**；其余每一项都有不需要开发者模式的手动路径，只是触点多、要逐页跳（无 shell 时合计约 40 次触点，分散在十几个系统页）。
- 开发者模式带来的是「**一次配对 → 其余 20 多项零触点**」，所以对新用户更快的路径恰恰是先过开发者模式这一关。
- 不愿意开发者模式的用户：引导页「不配对，逐项手动开」走原来的逐项引导，手机操作退回只用无障碍、占用前台屏（`phone-on-its-own.md`「各类用户」）。

## 4. 对「没开过开发者模式的新用户」最快的路径

不变的前提：安卓 12+，连着 Wi-Fi，应用从网页装的（受限制的设置会拦无障碍，所以不让用户先去开它）。

用户亲手做的（其余全自动，代码路径见 `PermGuideHost.kt` 的 `OneStepDialog`、`PairingFlow.kt`）：

| # | 用户做 | 自动打勾 | 说明 |
|---|---|---|---|
| 1 | 首次打开 Familiar：先弹一个通知权限的系统框点允许（配对码要填在通知里），再看到引导页，点主按钮「去开启无线调试」 | — | 通知权限在第一次打开时就问，不等点按钮 |
| 2 | 「关于手机」里连点「版本号」7 次（文案只写这一句，不提「开发者模式」） | 第一行 ✓ | 安卓规定；开发者选项一开，Familiar 自己打开无线调试页（拦下时点一下通知或切回 Familiar） |
| 3 | 打开「无线调试」开关；勾「始终允许使用此网络」点「允许」 | 第二行 ✓ | 安卓规定 |
| 4 | 点「无线调试」几个字进去，点「使用配对码配对设备」 | — | 无障碍已开（第二次起）时 Familiar 替点 |
| 5 | 通知里点「填配对码」，输 6 位数字 | 第三、四行 ✓ | 安卓：配对码只给人看；无障碍已开时 Familiar 直接读码，不用填 |
| — | 仅小米 / 红米：页面一开始就列出「USB 调试（安全设置）」「自启动」「后台弹出界面」三行，点一行去对应系统页 | 只有「后台弹出界面」读得到才打勾 | 要登录小米账号并插着 SIM；不开则 shell 授权被拒，进「再试一次」页，没有账号 / SIM 的在那一页改用电脑启动 |
| — | 无障碍：一行「无障碍（可跳过）」，不点也往下走 | 开了打勾 | 配对成功后 Familiar 自己也会开 |

配对成功后页面自动变成「正在帮你开齐权限… N/M」，跑完回到 Familiar；只对没开成的项进逐项引导。返回键 = 永久不配对（直接进逐项手动引导，之后不再弹这一页，也没有被动入口）。

关于「一屏、不用看说明文字」：

- 做到的：一屏一个主按钮；步骤自动打勾、当前步高亮；配对成功后自动进下一阶段；没有解释 / 同意类文案。
- 做不到的：**系统页上要点哪一句只能写**（「连续点版本号 7 次」「点使用配对码配对设备」）。完全零文字要用无障碍在系统页上替点，但第一次没有无障碍（从网页装的包被「受限制的设置」锁住），这条在 `phone-on-its-own.md` 已逐项论证过；第二次起 Familiar 已经替点。
- 能不能由应用自动化开发者模式本身：**不能**。连点版本号 7 次和开关都在系统设置里，没有公开 API，开发者选项开关是安全边界；唯一能自动化的是第二次起（无障碍已开）替点无线调试与允许框，本来就做了。

## 5. 机型匹配：不做

首版曾按厂商（华为 / 荣耀 / OPPO / vivo / 三星 / 魅族）列「自启动」「后台运行」页并 `resolveActivity` 过滤，**已全部删除**（`VendorPerms.kt`、两个 `VENDOR_*` 项、`<queries>`、5 条文字）：这些类名没有真机逐个验过，维护成本高于收益。所有手机走同一个通用流程；权限页里「自启动」一行仍是原来的盲跳候选循环（`Onboarding.kt`，未改）。小米 / HyperOS 保留已有的 `MiuiPerms` + `ShellGrants`，只是把三个开关一开始就列在配对页上（§6）。

## 6. 定稿结论（`phone-permission-onboarding.md` 0.4 节，头 9740c4c86）与本版实现

定稿由用户确认：开发者模式文案沿用 Mika 的做法（不出现「开发者模式 / 开发者选项」、不解释，只留「打开『关于手机』，连续点『版本号』7 次」）；取消 9c（不转电脑）；通知权限在进入主界面后第一件事问、在一步式页之前。按 0.4 节的顺序实现，每组一次提交：

| 序 | 做什么 | 实现 | 用户可见变化 |
|---|---|---|---|
| 3 | 配对时重连修复 | Core `auth.py`：加入码兑换成功后 60 秒内同一台设备（`node_id` + `platform`）再来算重放，作废上一对令牌、重新签一对，不重复记「加入」事件（常量 `PAIRING_REPLAY_S`，没有环境变量）；`CONTRACT.md` 补一句。手机 `CoreClient`：扫码加入窗口内（`JoinRetry.WINDOW_MS` = 60 秒）连不上 / 握手被掐 / 中继 503、1012 都每 2 秒再试、不走退避、不记失败；一次连接（握手 + hello）上限 20 秒（`JoinRetry.HANDSHAKE_MS`，对齐网页端中继）；`App` 取凭据没挑到入口时也进这个重试（`JoinRetryLater`）。两端日志：手机记每次尝试的入口类别、原因、耗时（不记加入码和链接），Core 记兑换 / 重放命中 / 被拒各一行 | 网络抖一下不再弹「加入失败」；窗口内界面写「网络慢，正在重试…」，60 秒用完才说连不上 |
| 10 | 引导页诊断日志 | 弹出、各阶段、点主按钮、点「不配对」、按返回键、点清单某行、点「我已经打开了」、点「去打开通知」、转逐项的原因都记一行（只有阶段名，不含内容） | 无界面变化 |
| 11 | 无线调试开关变化触发重连 | `CoreService` 注册 `wirelessDebuggingUri` 的观察者，变了且配对过而助手不在就马上 `ShellChannel.kick`（`ShellRecovery.reconnectOnWirelessChange`） | 无界面变化；助手更快恢复 |
| 1 | 带编号的清单 | 一步式页：连点版本号 → Wi-Fi → 打开无线调试 → 配对 / 填码，系统读得到的自动打勾；当前步有「我已经打开了」（读不准时的逃生口，配对一步没有）；做完的步骤点一下回去重做；助手没起来时点出「卡在这一步：…」（`PermGuide.pairMarks` / `pairLines` / `stuckAt`） | 一眼看到做到哪一步、下一步点什么 |
| 2 | 无障碍一步，默认可跳过 | 清单底部「无障碍（可跳过）」一行，开了打勾，不点也往下走（`a11yMark`） | 想开的人能开，不想管的跳过 |
| 7 | 配对前查 Wi-Fi | 清单里「先连上 Wi-Fi」一行，进页面时没连才列，连上自动打勾 | 没 Wi-Fi 时不白走一遍 |
| 4 | 配对一步放 3 个图标 | 点哪行、通知在哪、填码在哪（`PairIcons`） | 配对那一步看得懂 |
| 5 | 清单开头一行通用提示 | 「手机设置里如果有『USB 调试（安全设置）』『自启动』『后台弹出界面』这几项，也一起打开。」不分机型、不写品牌；小米手机的版本号一步改写成「OS 版本 / MIUI 版本」（取自 `claude/phone-onboarding-perms-checklist` 的措辞，去掉了「开发者」字样） | 小米类手机少走「配对完才被告知」的弯路 |
| 6 | 通知权限在进主界面第一件事问 | 一步式页出现之前先问（`notifFirst`）；点「去开启无线调试」不再先冒系统框（去掉原来的兜底） | 少一步 |
| 8 | 配对码通知没人填时 8 / 20 / 40 秒再响；「配对」频道被关给提示和修复按钮 | `PairingFlow.remindersDue`；`channelBlocked` + 清单里一行提示和「去打开通知」（频道设置页 / App 通知页）；配对的 6 位数字在页面里也能直接填 | 通知没看到时有人提醒、被关有出路 |
| 9 | 设置里「自动开无线调试」开关 | `hands/shell/AutoOnSwitch.kt`，默认开，上限 `MAX_WRITES` = 3 不变（上一提交已做） | 不想让 Familiar 改系统设置的人能关 |

明确不做（与定稿一致）：返回键仍等于永久不配对且无被动入口、「用电脑启动」兜底（含上一提交里为小米加的那张电脑卡，已删）、Shizuku、机型匹配和品牌说明、通知栏常驻「第几步」、聊天里的「去设置」、「一键开齐」被动入口（`claude/phone-onboarding-perms-checklist` 里的清单页没有并入）。

测试（备用服务器）：见本分支提交说明与最后汇报；Core `test_device_pairing.py` 新增重放窗口三条；Android 新增 `CoreClientTest` 加入重试三条、`PermGuideTest`（清单、「我已经打开了」、卡在哪、无障碍行、文案不教开发者模式）、`PairingManualEntryTest`（提醒 8 / 20 / 40 秒、频道被关）、`HelperRestoreTest`（开关变化重连）。

## 7. 真机验证

**NOT RUN**：测试手机没连、测试手机 被占用，按规则都没碰。未在真机上看过的：清单每步打勾的实际读数、三个图标的观感、「配对」频道被关时的修复按钮、通知再提醒的响铃、扫码配对时碰上电脑到中继断线的重试（定稿 I4 第 3 条）、`USB 调试（安全设置）` 在小米上的位置。测试手机 是安卓 11，一步式页本来就不出现（`MIN_SDK = 31`），只能验扫码重试。

## 8. 代码位置

- 首次引导：`ui/PermGuideHost.kt`、`node/PermGuide.kt`；权限页：`ui/PermissionsScreen.kt`（`SYS_ROWS`、「自动开无线调试」开关）。
- 配对与 shell：`hands/shell/PairingFlow.kt`、`PairingScreen.kt`、`ShellChannel.kt`、`ShellGrants.kt`、`DeveloperSettings.kt`、`AutoOnSwitch.kt`；服务里的开关观察者在 `service/CoreService.kt`。
- 扫码加入：`net/CoreClient.kt`（`beginJoin` / `endJoin` / `joinWindowOpen`）、`net/JoinLink.kt`（`JoinRetry`）、`App.kt`；Core 侧 `core/src/pam/identity/auth.py`（`redeem_pairing`）。
- Mika 对照：`third_party/mika/shell-grant-all.md`、`docs/design/phone-on-its-own.md`。

## 9. 新手机装上后第一次打开会看到什么（安卓 12+）

下面 1–5 是无限制模式。受限模式（默认）：主界面出来约半秒后只弹「允许通知」系统框和一页「后台运行」（小米多一行「自启动」），没有无线调试配对页；日历、通讯录、照片、位置等在第一次用到时才问。

1. 主界面出来约半秒后，先弹系统的「允许通知」框（已允许则跳过）。
2. 全屏「只差一步：开启无线调试并配对」：最上面一行通用提示；下面是带编号、自动打勾的几步（连点版本号 7 次 →（没 Wi-Fi 时）连上 Wi-Fi → 打开无线调试 → 点「使用配对码配对设备」→ 通知里填 6 位数字），当前步下面有「我已经打开了」，做完的行右边有「重做」；三个图标；「无障碍（可跳过）」一行。通知被关时多一行提示和「去打开通知」。主按钮「去开启无线调试」，次按钮「不配对，逐项手动开」；返回键等于后者且之后不再弹。
3. 配对成功后变成「正在帮你开齐权限… N/M」；跑完只对没开成的项走逐项引导；小米被「USB 调试（安全设置）」挡住时进「再试一次」页（不转电脑）。
4. 设置 › 权限里有「自动开无线调试」开关（默认开）。
5. 扫码加入电脑时碰上网络抖动，界面写「网络慢，正在重试…」，60 秒内自己重试。

## 10. 并行分支

`claude/phone-onboarding-perms-checklist`（`PermChecklist` / `PermLinks` / `PermChecklistHost`）做的是「一键开齐」被动入口，与定稿「不加被动入口」冲突，没有并入；只取了小米版本号文案和诊断日志的思路。
