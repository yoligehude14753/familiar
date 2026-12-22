# Mika → Puse：拿到 shell 后一次开齐系统授权（0.3.9.7 批）

来源：https://github.com/wangzan101/mika ，commit `7172c91311b2b9142bc395b0f2af4571f4c39c51`，Apache-2.0（本目录 `LICENSE`、`NOTICE`）。

## Mika 怎么做到「几乎不用授权」

1. 清单里只声明通知、麦克风、照片这几项运行时权限（`app/src/main/AndroidManifest.xml`）；手机上的事都经 shell 身份（uid 2000）的内置助手做，不靠 App 自己的权限。
2. shell 身份来自一次无线调试配对（`app/…/cap/phone/setup/PairingCoordinator.kt`、`BuiltinShellManager.kt`、`core/…/core/shell/BuiltinShellEngine.kt`）；测试机上电脑 adb 跑启动脚本起的是同一个助手（`setup/UsbStartScript.kt`）。
3. 连接一可用，就用 shell 命令给自己开（`core/…/core/shell/RecoveryPermissions.kt`）：`pm grant <包名> android.permission.WRITE_SECURE_SETTINGS`、`cmd deviceidle whitelist +<包名>`、`settings put secure enabled_accessibility_services …` + `accessibility_enabled 1`。`BuiltinShellRecovery.start()` 看着助手状态，每次变成运行中就 `applyPending()`。
4. 记两样东西（`RecoveryConsent`）：`applied`（已替用户开过）和 `declined`（用户亲手关掉）。只补「要、且还没开过」的；命令结果看退出码（`PermissionCommands.checked`），失败的记在 `autoFailed`，只在设置页那一项下面说一句。

## Puse 照做的部分

| Puse 文件 | Mika 来源 | 方式 |
|---|---|---|
| `android/app/src/main/java/dev/yoli/pam/hands/shell/ShellGrants.kt` | `core/…/core/shell/RecoveryPermissions.kt`（`PermissionCommands`、`RecoveryConsent.pending`、`applyPending`、`autoFailed`） | 自写，借结构和命令写法：连接可用时只补没开过的；每项记成功 / 失败；失败的留给权限页那一行 |
| `…/hands/shell/ShellChannel.kt`（`grantSelf` 之后调 `ShellGrants.run`、`dropShortcut`） | `app/…/cap/phone/setup/BuiltinShellRecovery.kt` 的 `start()`（助手变成运行中就补） | 自写，同一时机 |
| `…/ui/PermissionsScreen.kt`（有 shell 时点一行由 Puse 自己开；没开成的在那一行写原因） | `app/…/settings/` 里恢复开关的失败提示 | 自写 |

清单从 Mika 的 4 项能力换成 Puse 声明的全部：运行时权限（含后台定位、照片视频、媒体位置、短信、通话记录、联系人、日历、麦克风、通知、健康连接 11 项）`pm grant`；通知使用权 `cmd notification allow_listener`；使用情况访问、安装未知应用 `appops set`；电池白名单 `cmd deviceidle whitelist +`；小米 / HyperOS 私有 appop：通知类短信 10018、锁屏显示 10020、后台弹出界面 10021、读取应用列表 10022、自启动 10008。

## 和 Mika 不同、删掉的

- **不收回**：Mika 解除配对时 `revokeAll()` 把开过的都收回（它的授权只为手机操作服务）；Puse 的权限是数据采集和通知要长期用的，解除配对不动。`pm revoke`、`whitelist -` 两条命令没搬。
- **不设逐项开关**：Mika 设置页每项能力一个开关（`RecoverySettings.kt`、`declined`）；Puse 没有这层，开过之后又关着的一律当作用户自己关的，不再自动开，用户在权限页点那一行才再开。无障碍沿用已有的 `A11yGrant.declined`。
- **多一步回读**：Mika 只看退出码；`appops set` 写不进去时也回 0（真机上 `SYSTEM_ALERT_WINDOW` 就是这样），所以 Puse 每项跑完再读一次系统状态，读得到且没开就算失败。
- **悬浮窗不授**：Puse 清单没有 `SYSTEM_ALERT_WINDOW`，代码里也不画悬浮窗，不在清单里。
- **shell 也开不了的**：小米「锁屏通知 / 悬浮通知」两个开关存在系统界面自己的库里，没有 shell 命令能写，仍由用户在通知设置里开。

## 第二步：引导改成「配对一步」+ 被清理 / 强停后自己回来

### 引导（参照 `app/src/main/res/values-zh/strings_phone.xml`、`setup/PhoneSetupFlow` 的六步）

| Mika 的步骤 | Puse（`ui/PermGuideHost.kt` 的 `OneStepDialog`） |
|---|---|
| DeveloperOptions（`phone_step_dev_body`：连点版本号 7 次） | 一页里的第 1 条，开发者选项已开就不显示 |
| UsbDebugging | 删掉：Puse 只走无线调试，用不到 USB 调试 |
| Accessibility（可跳过） | 删掉：配对后 Puse 自己开无障碍 |
| WirelessDebugging（`phone_step_wireless_body`：打开、勾「始终允许使用此网络」） | 第 2 条，文案照搬 |
| PairingCode（`phone_step_pair_body`：点「使用配对码配对设备」，在通知里填码） | 第 3、4 条；填码通知沿用已有的 `PairingFlow` |
| Connect | 不单列：配对成功后页面变成「正在帮你开齐权限… N/M」 |
| `phone_need_notif`（配对码填在通知里，先要通知权限） | 点主按钮时没有通知权限就先弹这一个系统框 |

Mika 分六页、每页一个按钮；Puse 并成一页一个主按钮「去开启无线调试」，次按钮「不配对，逐项手动开」走原来的逐项引导。
跑完只对确实没开成的项走原来的两步（弹框 + 设置清单）。小米上被「USB 调试（安全设置）」挡住时多一页提示，开了再试一次（Mika 没有这页，只在失败原因里写）。
已经走过旧引导的老用户不再弹这一页（每项只引导一次的老规则），在 设置 › 权限 的「手机操作」行配对。

### 恢复（规则在 `hands/shell/HelperRestore.kt`，数字全部照 Mika）

| Mika | Puse | 说明 |
|---|---|---|
| `core/shell/RecoveryPolicy.kt`：助手不在时 0/2/4/8/16 秒退避重连 5 次，要用户出手的不试 | `ShellChannel.recover`、`ShellRecovery` | 照搬退避；启动时和助手掉线时触发。Mika 的 Wait/Try 状态机缩成一个循环 |
| `setup/BootRestoreHandler.kt`：开机打开无线调试再重连（50 秒预算） | `BootReceiver` 拉起进程 → `ShellChannel.start` → `turnOnWirelessDebugging` + 上面的退避（共约 30 秒加每次连接的时间） | 没单独做接收器；开机后 Wi-Fi 还没连上时接着试 |
| `core/shell/HelperRestore.kt` + `HelperProcess.maybeRestore/restoreAccessibility` + `IMikaShell.setRestoreWish = 37`：App 死后 8 秒没回来，助手写回无障碍、拿 provider 把进程拉起来，10 分钟最多 3 次 | `HelperRestorePolicy`、`HelperProcess.maybeRestore`、`IPamShell.setRestoreWish = 37`、`ShellChannel.sendRestoreWish` | 照搬。Mika 只在「胶囊一直显示或有任务在跑」时才要拉；Puse 常驻采集，一直要。拉起来后 `App` 在助手交接回来时补起前台服务 |
| `core/shell/AccessibilityRepair.kt`：服务没连着时等 3 秒、去掉再加回（间隔 1/2 秒）、等 8 秒连上，最多 2 次、中间退避 5 秒 | `A11yGrant.repairIfUnbound`、`A11yRepair` | 数字照搬。Mika 一直盯着三路状态；Puse 只在 App 启动和助手交接回来时各查一次 |
| `RecoveryConsent` applied/declined | 沿用 `A11yGrant.declined`、`ShellGrants.applied` | 没搬逐项开关 |

删掉没搬的：`HelperRestoreReport`（设置页显示上次拉起时间）、`A11yStartCheck`/`A11yLossRecord`（诊断记录）、`AccessibilityRepair.awaitService`（要用服务的一方多等修复）、`RestoreOutcome`（开机恢复结果显示）。
