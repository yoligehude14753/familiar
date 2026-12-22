# Mika → PUSE：shell 身份 + 副屏的手机操作通道（0.3.9.5）

来源：https://github.com/wangzan101/mika ，commit `7172c91311b2b9142bc395b0f2af4571f4c39c51`，Apache-2.0（Copyright 2026 wangzan101；本目录 `LICENSE`、`NOTICE` 原样保留）。
许可证允许复用，所以协议层、助手、副屏直接搬代码，每个文件第一行写出处和改动；`ShellContext` 里取自 scrcpy 的做法（Apache-2.0）沿用原文件里的声明。

## Mika 的通道

1. **配对**：App 内自带 ADB 协议实现。用户在「无线调试」点「使用配对码配对设备」，App 用 mDNS（`_adb-tls-pairing._tcp`）在本机找到配对端口，配对码填在 App 发的通知输入框里（无障碍开着时直接从配对窗口读码），按 SPAKE2 + TLS 完成配对，设备记下 App 的 RSA 公钥（私钥用 Keystore 包装）。
2. **连接**：找本机 adbd 的 TLS 连接端口，按顺序试：上次连上的、系统属性 `service.adb.tls.port`、mDNS `_adb-tls-connect._tcp`、扫本机端口、用户手填。
3. **拉起 shell 助手**：经 adbd 的 `exec:` 跑 `app_process`，类路径是 App 自己的 APK，进程身份是 shell（uid 2000）；一次性口令走标准输入。测试机上 adb 已授权时，电脑跑 `adb shell sh /sdcard/Android/data/<包名>/files/usb-start.sh` 起的是同一个助手，不用配对。
4. **交接**：助手用 `getContentProviderExternal` 把自己的 Binder 交给 App 的 exported provider（要求 `INTERACT_ACROSS_USERS_FULL`，普通 App 没有），App 核对调用方是 uid 2000、pid 一致、跑的是当前 APK、口令对、签名指纹对。助手常驻：App 进程死了它放掉副屏，等 App 回来重新交接。
5. **建副屏**：助手以 shell 身份 `createVirtualDisplay`（PUBLIC、OWN_CONTENT_ONLY、SUPPORTS_TOUCH、DESTROY_CONTENT_ON_REMOVAL；Android 13+ 加 TRUSTED、OWN_DISPLAY_GROUP、ALWAYS_UNLOCKED；14+ 加 OWN_FOCUS），画面输出到 App 进程的 ImageReader，截图不靠无障碍。
6. **启动 App**：`IActivityTaskManager.startActivityAsUser`，调用方包名是 `com.android.shell`，`ActivityOptions.setLaunchDisplayId` 指到副屏。启动方是 shell，不经过厂商对普通 App 的「后台弹出界面 / 关联启动」限制。
7. **读屏**：App 自己的无障碍服务读 `windowsOnAllDisplays[副屏]` 的节点树；无障碍由 shell 授 `WRITE_SECURE_SETTINGS` 后 App 自己写系统设置打开。
8. **注入**：`InputManager.injectInputEvent` + `setDisplayId`，按键有白名单，只发到自己建的屏。
9. **收尾**：`AppsAfterTaskEnd` 按规则留或关副屏上的 App 后放掉屏；`DeviceStateWatcher` 看锁屏、熄屏和任务被用户挪到主屏；`TaskEnvironment` 持有一件任务的副屏等状态；用户接管 = `moveRootTaskToDisplay(taskId, 0)`。

## PUSE 的实现

| PUSE 文件（`android/app/src/main/…`） | Mika 来源 | 方式 |
|---|---|---|
| `java/dev/yoli/pam/adb/*.kt`（10 个） | `core/src/main/kotlin/com/wangzan101/mika/core/adb/` | 复制，改包名，证书 CN 改 Puse |
| `aidl/dev/yoli/pam/shell/IPamShell.aidl` | `app/src/main/aidl/…/shell/IMikaShell.aidl` | 只留用到的 14 个方法，事务号不变 |
| `hands/shell/ShellService.kt` | `app/…/cap/phone/shell/ShellService.kt` | 精简：建屏 / 放屏、启动、任务查询与挪屏、按键 / 点按 / 划动、shell 命令 |
| `hands/shell/{HelperProcess,HelperHandoff,HelperHub,ShellContext,DisplayAwake,AndroidAdb,NsdAdbServiceFinder,DeveloperSettings,UsbStartScript,PairingScreen}.kt` | `app/…/cap/phone/shell/`、`core/…/core/shell/`、`app/…/setup/` 同名文件 | 复制，改包名和文案，去掉「助手拉起 App」「重启后自动恢复」 |
| `shell/{HelperMain,HelperHandoffProvider}.kt` | `app/…/shell/` 同名 | 稳定入口名 |
| `hands/display/{AgentDisplay,DisplayFrame,DisplayFrameGeometry,LazyDisplay}.kt` | `app/…/cap/phone/display/` | 复制，改包名 |
| `hands/shell/ShellChannel.kt` | `setup/BuiltinShellManager.kt`、`core/shell/BuiltinShellEngine.kt` | 自写，同流程缩成一条直线：配对 → 连接 → 起助手 → 自授权 |
| `hands/shell/PairingFlow.kt` | `setup/{PairingCoordinator,PairingNotifier,PairingCodeReader}.kt` | 自写，同流程同通知文案 |
| `hands/display/AgentScreen.kt` | `cap/phone/TaskEnvironment.kt`、`a11y/AndroidScreen.kt` | 自写：一件任务一块副屏，结束放屏；要用户接手时把任务挪到主屏 |
| `hands/mika/MikaScreen.kt` | `a11y/AndroidScreen.kt` | 加副屏一支：shell 启动、读副屏窗口、shell 注入 |

单测：`android/app/src/test/java/dev/yoli/pam/adb/`、`…/hands/shell/`（Mika 的 Crypto / LocalPortScan / AdbConnectPort / HelperHandoff / PairingScreen / DisplayFlags / InjectMode / DisplayAwake 测试搬来，另加 `ShellChannelTest`）。

启动后的等待和空屏（照 Mika 补回）：`open_app` 发出后先问 shell 这块屏最上面的任务是不是它（`AndroidScreen.awaitOpened`），到了再等界面安静（`waitStable`：连续 500 ms 没有无障碍事件，最多 2 s）才读屏；副屏上还没有 App 窗口时是空屏，不算「节点树读不全」（`TreeQuality.ofTree`），并告诉模型先 `open_app`（`feedback/tools.md` 的 `empty_screen`）；截图引擎取副屏的帧时最多等 2 s 第一帧（`AndroidSelfCheck.awaitFrame`）。

不走副屏的 App（和 Mika 不同的第二处）：微信在虚拟屏上会把整个窗口设成防截屏，副屏的帧全黑、节点树也读不全。Mika 没有「这个 App 不走副屏」的名单，对这种屏只提示模型等一下、按一次返回、再不行 `hand_to_user`（`feedback/tools.md` 的 `protected` / `unreadable_window`，`ScreenDiagnosis.classify`）。PUSE 用一个很短的包名名单（`hands/PhoneEngines.kt` 的 `ForegroundApps`，现在只有 `com.tencent.mm`）：任务的 `app_hint` 或 `goal` 里出现名单里的 App 时不建副屏，整件任务在用户的主屏上用无障碍做（nanoMuse / Tapilot 的做法，和没有 shell 时同一条路），结果 `channel=foreground`、`notices` 里写原因。付款密码这类真正的受保护页面不受影响，照旧交给用户。

没搬：分身用户、任务结束后按规则留 App（PUSE 一律随屏关闭）、`DeviceStateWatcher`、静音、剪贴板粘贴、屏方向纠正、助手拉起 App、开机自动恢复（手机重启后第一次手机任务时重新连接；无线调试被系统关掉时，有 `WRITE_SECURE_SETTINGS` 就自己打开）。
和 Mika 不同的一处：要操作的 App 正开在用户的主屏前台时，Mika 不启动；PUSE 把那个任务挪到副屏接着做（用户点名让它操作这个 App，登录后「接着做」也走这条）。

## 和其它做法的对照

- **nanoMuse**（gitee `claude/fx-android-hands`，PUSE 的 S1 截图引擎来源）：只用无障碍，在用户的主屏上一步一截图。它的 `VirtualDisplay` 只给内置的离屏 WebView 用；Shizuku / wadb 后端在它的清单里是「推迟到 1.5」。所以它在小米上同样会撞「后台弹出界面 / 关联启动」。
- **Tapilot**（`phone-agent-reverse/src-tapilot`）：明说日常不需要 ADB / Shizuku / root，也是无障碍 + 主屏。
- **Mika**：唯一用 shell 身份 + 副屏的，也是唯一不占用户屏幕、不受厂商后台启动限制的。PUSE 这次整段换成它。

## 删掉的补丁

- `hands/mika/LauncherFind.kt` 和 `MikaScreen` 里的 `launcherTap` / `launcherSearch` / 进文件夹找图标（打开 App 被小米拦下后回桌面翻页、搜索、逐个文件夹找）：约 130 行 + 测试，删除。
- 「Puse 想要打开 X」确认框的等待与交给用户（`LaunchConfirm`）、「后台弹出界面」引导项：降为没有 shell 时的兜底，保留。
