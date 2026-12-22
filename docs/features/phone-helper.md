# 手机 shell 助手（一页纸）

> 给没看过代码的人：用户问“shell 助手是什么、是不是产品内的、为什么会没有”，答案都在这页。
> 写于 11-13 的基线；2026-11-22 核对：下面标过“待并入”的选屏策略与前台核对已在本线（`hands/ScreenPolicy.kt`、`hands/ForegroundGuard.kt`）；`ops/` 已移出本仓库，运维脚本一行不再在这里列。

## 一句话

shell 助手是 **Familiar 自己 APK 里的一个特权小进程**（产品内的，不是外部工具）：它以 **shell 身份（uid 2000）**——和电脑上敲 `adb shell` 同一个权限级别——在手机后台单独运行，负责“**动手**”：建后台屏（副屏）、把 App 开到副屏、往副屏注入点按和输入、替 Familiar 开系统授权。它**不读屏**；读屏是无障碍服务的事。

- 进程名：`<包名>:helper`，例如治理版 `dev.yoli.pam.gov:helper`，日常包 `dev.yoli.pam:helper`（`HelperHandoff.processName`，`android/app/src/main/java/dev/yoli/pam/hands/shell/HelperHandoff.kt`）。
- 怎么起：`CLASSPATH=<base.apk> app_process /system/bin --nice-name=<包名>:helper dev.yoli.pam.shell.HelperMain <包名> <Familiar 的 uid> <签名指纹>`，一次性口令从标准输入读一行（`HelperHandoff.command`）。入口 `android/app/src/main/java/dev/yoli/pam/shell/HelperMain.kt` 只转调 `HelperProcess.main`；特权逻辑全在 `ShellService.kt`。
- 父进程是 init，和 App 进程互相独立；助手把 Binder 经 content provider（`<包名>.helper`，`android/app/src/main/java/dev/yoli/pam/shell/HelperHandoffProvider.kt`）交回 Familiar，口令一次性、核对 shell 身份与签名指纹（`HelperHandoff.kt`、`HelperHub.kt`）。

## 能力清单（以 `ShellService.kt` 为准）

| 类别 | 方法 | 说明 |
|---|---|---|
| 副屏 | `createDisplay` / `releaseDisplay` / `releaseAll` | 建 / 释放虚拟屏（`pam-agent`）。只设置自己建的屏，不改主屏（`setFullscreenWindowingMode`） |
| 启动 | `startApp` / `startLink` | 在指定副屏启动 App / 链接。**该 App 此刻在主屏有可见任务时拒绝启动**（返回 `START_IN_USE_ON_MAIN`），看不清主屏状态也不启动（宁可不动也不打扰用户） |
| 任务 | `displayOfTask` / `packageOfTask` / `topTaskId` / `moveTask` / `moveTaskToFront` | 查任务在哪个屏、挪任务（交给用户时把副屏上的界面挪到主屏前台） |
| 输入 | `injectTap` / `injectStroke` / `injectKey` / `typeText` | 向**指定屏**注入点按、滑动、按键、打字（打字不行时走粘贴） |
| 命令 | `runCommand` | 以 shell 身份跑 `sh -c`：单条 ≤4000 字符、10 秒超时、输出 ≤64 KB。用途：`pm grant`、`appops set`、通知使用权、电池白名单、MIUI 私有项、解冻 Familiar（`ShellGrants.kt`、`FreezeGuard`） |
| 自愈 | `setRestoreWish` | Familiar 把“被杀后要不要拉我回来”的心愿交给助手；Familiar 进程没了，助手按 `HelperRestorePolicy` 决定拉不拉（`HelperRestore.kt`） |
| 其它 | `identity` / `destroy` | 报告自己的 uid、pid；退出 |

## 和无障碍服务的分工

| | 无障碍服务（`PamAccessibilityService`，Familiar 进程内） | shell 助手（独立进程，shell 身份） |
|---|---|---|
| 干什么 | **读**：节点树、文字、按钮；也能在**主屏**点、滑 | **动手**：建副屏、把 App 开到副屏、往副屏注入点按和输入、改系统授权 |
| 看得到的屏 | 主要是用户当前在用的主屏窗口 | 能操作任何 display，包括虚拟屏 |
| 没有它会怎样 | 看不见屏幕内容（手机任务做不了） | 没有副屏：手机任务只能在主屏前台做（抢用户的屏） |

两者配合：助手把 App 开在副屏并注入输入，读屏结果仍来自读屏通路（副屏读屏走节点树/截图，见 [phone-on-its-own.md](../design/phone-on-its-own.md)）。代码：`android/app/src/main/java/dev/yoli/pam/accessibility/PamAccessibilityService.kt`、`android/app/src/main/java/dev/yoli/pam/hands/mika/ScreenReader.kt`。

## 三种拉起方式

1. **无线调试配对（日常主路径）**：用户在 Familiar 里点“去配对”，用 6 位配对码和手机自己的无线调试配一次对（无障碍已开时由 Familiar 读码、替点，见 `android/app/src/main/java/dev/yoli/pam/hands/shell/PairingFlow.kt`、`PairInput.kt`）。之后 Familiar 用 adb 协议连本机 adbd 的 TLS 端口（`android/app/src/main/java/dev/yoli/pam/adb/AdbConnection.kt`），经 `exec:` 服务起助手，助手交接回来（`ShellChannel.ensure`）。
2. **用电脑启动（USB）**：`adb shell sh /sdcard/Android/data/<包名>/files/usb-start.sh`。`usb-start.sh` **不在仓库里**，是 Familiar 运行时自己写到外部文件目录的（`android/app/src/main/java/dev/yoli/pam/hands/shell/UsbStartScript.kt`）：助手不在时脚本里带一次性口令；助手连着时换成不含口令的说明。起的是同一个助手，同一套交接。
3. **自愈**：
   - 助手还在、Familiar 被杀 → 助手 8 秒后把 Familiar 拉起来（10 分钟内最多 3 次，`HelperRestorePolicy`）。
   - Familiar 在、助手掉了 → **只有“配对过”才会自己重连**，按 0/2/4/8/16 秒退避重连（`ShellChannel.recover`，退避表 `ShellRecovery.backoffMs`）；后台服务每分钟再看一次。
   - 开机 `BOOT_COMPLETED` 和覆盖安装 `MY_PACKAGE_REPLACED`：`BootReceiver` 调 `ShellChannel.restoreAfterBoot`（`android/app/src/main/java/dev/yoli/pam/service/Receivers.kt`）。
   - 升级后留下的旧助手（跑旧 APK）交接时被 `Reject.StaleApk` 拒绝，Familiar 借它仍有的 shell 身份让它重起一个跑新 APK 的助手（`HelperHub.kt`）。

## “paired”标记是什么

`shared_prefs/builtin_shell.xml` 里的 `paired=true`（`ShellChannel.paired()`，`ShellChannel.kt`）表示：**Familiar 手里有一把被手机认可的 adb 钥匙，可以自己连本机 adbd、自己重启助手**。自动重连、自动打开无线调试、被杀后拉起、断 Wi-Fi 提示、`PermGuide` 的“配对已完成”判断，都以它为前提。

写入点有两处（以代码为准）：
- 配对成功后（`ShellChannel.kt` 配对函数末尾，约 443 行）；
- `ensure` 里“没记配对过但手里有钥匙、无线调试开着”时试一次真连接，连上了补记（日志 `paired flag restored: the stored key connected`，约 258 行）。

USB 起的助手**不产生也不依赖**这个标记。

## 为什么会“没有”助手

| 原因 | 说明 |
|---|---|
| adbd 重启带走了助手 | 助手是 adbd 的子进程。拔插 USB、开关 USB 调试、换 USB 模式会让 init 重启 adbd，整个进程组（含 shell 身份的助手）一起没了 |
| USB 起的、没配对 | 没有配对钥匙，Familiar 自己连不上 adbd，**拉不回来**，只能再接电脑跑 `usb-start.sh` 或让用户配对一次 |
| 从未配对成功 | `builtin_shell.xml` 是空 map、`paired` 没写过：手机任务只能在主屏前台做（`PhoneTaskCommands.kt` 的 `channel = "foreground"`） |
| 关了无线调试且没连 Wi-Fi | 连接那一步只会白等，Familiar 如实写原因（`ShellChannel.offWifiStatus`），连上 Wi-Fi 后再连 |
| 升级 | **不是**原因：升级由 `StaleApk` 流程无缝换新助手（11-19 取证：升 3 次都接上了） |

实例（BRIEF 11-19，治理版手机）：手机 08:34 起 USB 物理断联，约 10:38 重新插上，adbd 随之重启，USB 起的助手被带走；该手机治理版从未配对成功，所以没人把助手拉回来。10:49 用 `usb-start.sh` 重新拉起后，副屏验证通过（`pam-agent` 屏上跑设置，主屏全程是 Familiar 自己）。

## 与守护脚本、选屏策略、前台核对的关系

| 东西 | 作用 | 现状 |
|---|---|---|
| 选屏策略 `ScreenPolicy` | 任务落副屏还是主屏的**单一纯函数**；没有同意只有“灭屏 + 非付款”才可落主屏；同意门只在“2 分钟内碰过屏”才问 | 已并入：`android/app/src/main/java/dev/yoli/pam/hands/ScreenPolicy.kt` |
| 前台核对 | 换引擎前和截图引擎（S1）每步前核对“前台包 == 目标包”，不符就停下交回 | 已并入：`android/app/src/main/java/dev/yoli/pam/hands/ForegroundGuard.kt`（见其头注） |

关系：**助手是前提，选屏策略是“有助手时用副屏、没有时怎么办”，前台核对是“不管在哪屏都不能操作错 App”，守护是“助手掉了谁来拉”**。没有助手 → 选屏策略就只剩主屏；主屏上更需要前台核对。

## 关键文件

| 文件 | 作用 |
|---|---|
| `android/app/src/main/java/dev/yoli/pam/hands/shell/ShellService.kt` | 助手的全部特权能力（上表） |
| `android/app/src/main/java/dev/yoli/pam/hands/shell/HelperProcess.kt` | 助手进程入口与交接 |
| `android/app/src/main/java/dev/yoli/pam/shell/HelperMain.kt` | 启动命令里写的类名（发布后不改） |
| `android/app/src/main/java/dev/yoli/pam/hands/shell/HelperHandoff.kt` | 启动命令、一次性口令、签名核对、`usb-start.sh` 命令 |
| `android/app/src/main/java/dev/yoli/pam/hands/shell/HelperHub.kt` | Familiar 侧收助手交接、认旧助手 |
| `android/app/src/main/java/dev/yoli/pam/hands/shell/ShellChannel.kt` | 配对、`ensure`、`recover`、`paired`、状态 |
| `android/app/src/main/java/dev/yoli/pam/hands/shell/UsbStartScript.kt` | 运行时写 `usb-start.sh` |
| `android/app/src/main/java/dev/yoli/pam/hands/shell/HelperRestore.kt` | 助手拉起 Familiar 的规则、`FreezeGuard`（MIUI 冻结） |
| `android/app/src/main/java/dev/yoli/pam/hands/shell/ShellGrants.kt` | 配对后用 shell 一次开齐授权 |
| `android/app/src/main/java/dev/yoli/pam/hands/display/AgentDisplay.kt` | 副屏的建立与使用（Familiar 侧） |
| `android/app/src/main/java/dev/yoli/pam/hands/PhoneTaskCommands.kt` | 手机任务落副屏还是前台、`shellReady` |
| `android/app/src/main/java/dev/yoli/pam/service/Receivers.kt` | 开机/升级后拉助手 |
| `android/app/src/test/java/dev/yoli/pam/hands/shell/HelperHandoffTest.kt` | 交接规则测试 |
| `android/app/src/test/java/dev/yoli/pam/hands/shell/HelperRestoreTest.kt` | 拉起 / 退避规则测试 |
| `docs/design/phone-on-its-own.md` | 设计：手机操作只靠手机自己 + Core，配对流程与自愈表 |

只读核对命令（不碰屏幕）见 [phone-on-its-own.md](../design/phone-on-its-own.md)“只读核对”一节（`run-as … cat shared_prefs/builtin_shell.xml` 看 `paired`，`logcat | grep PamHelperHub` 看交接）。
