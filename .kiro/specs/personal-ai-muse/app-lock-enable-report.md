# 应用锁启用报告

原报告日期：2026-11-08；模块门控复核：2026-11-09

原报告基准：personal-ai-muse（main，758d1b56…）；门控复核基准：529b65f4
任务依据：specs/app-lock.md（10-31 版，E11 对齐）

---

## 0 结论

应用锁的 macOS（LocalAuthentication）与 Android（BiometricPrompt）实现已在 main；下表是源码核查，不代表真机逐项验收。**Core 的 `app_lock` 模块默认关闭，Android `ROW_MODULE` 与 Web `rowOn` 因此隐藏设置入口；只有用户另行决定启用模块后，才能在设置页开启本机锁。模块开关与本机锁开关是两件事：本机锁也默认关闭；关闭模块只隐藏入口，不解除已有锁。**

第 3、4 节保留原报告记录的编译结果，本次整理未重跑这两条命令，不据此声称当前构建或 Touch ID / 生物识别已验收。本次未修改注册表、启用任何模块或发版。

---

## 1 实现位置

| 端 | 文件 | 大小 |
|---|---|---|
| Android 核心逻辑 | `android/app/src/main/java/dev/yoli/pam/AppLock.kt` | 215 行 |
| Android 锁屏 + 设置 UI | `android/app/src/main/java/dev/yoli/pam/ui/AppLockScreen.kt` | 219 行 |
| Android 辅助窗口（对话框/底部弹层锁屏时隐藏） | `android/app/src/main/java/dev/yoli/pam/SecondaryWindows.kt` | — |
| Android Manifest 权限 | `android/app/src/main/AndroidManifest.xml:50` | `USE_BIOMETRIC` |
| macOS 核心逻辑 | `macos/Sources/PamMac/AppLock.swift` | 237 行 |
| macOS 锁屏 SwiftUI 视图 | `macos/Sources/PamMac/AppLockView.swift` | 58 行 |
| macOS 桥接（WebView → AppLock） | `macos/Sources/PamMac/WebView.swift:657–662` | 3 条消息 |
| Web 应用锁页 | `web/src/pages/AppLock.tsx`（由 Settings.tsx:99 挂载） | — |
| Web bridge 接口 | `web/src/lib/bridge.ts:223–226` | — |
| Web 锁图标 | `web/src/components/Icon.tsx:85` | lock / house-keyhole |
| Web 模块注册（默认关） | `web/src/lib/modules.ts:68` | DEFAULT_OFF 集合 |
| Core 模块注册 | `core/src/pam/modules/REGISTRY.toml:365–373` | `default = false` |

---

## 2 功能覆盖核查（spec §3 逐项）

| 条 | 描述 | 状态 |
|---|---|---|
| §3.1 | 设置列表「应用锁」行，第二组，图标+名称+箭头 | 源码已实现；Android `SettingsScreen.kt` 的 `ROW_MODULE`、Web `Settings.tsx` 的 `rowOn` 要求模块启用，macOS 另需 `hasAppLock()` |
| §3.2 | 应用锁子页，进页不验证 | ✅ `AppLockPage()`，无 verify 前置 |
| §3.3 | 开关，默认关，开/关都先验证；没录入生物特征去系统录入页 | ✅ `openEnroll()` + 两次 `authenticate()` |
| §3.4 | 锁定时间：立即/1/5/15 分钟，默认 15 分钟 | ✅ `AFTER_OPTIONS = [0, 60_000, 300_000, 900_000]`，`AFTER_DEFAULT = 900_000` |
| §3.5 | 锁屏：Puse 图标/应用已锁定/说明/解锁；Blocker.NoPin / Unavailable 专门文案；返回键退后台；无障碍 | ✅ `AppLockScreen.kt` |
| §3.6 | Android：BiometricPrompt 框架层；API 30 起 BIOMETRIC_WEAK\|DEVICE_CREDENTIAL，API 29 只 BIOMETRIC_WEAK。macOS：`evaluatePolicy(.deviceOwnerAuthentication)` | ✅ 两端均实现 |
| §3.7 | 取消不提示；次数过多/设备不能验证用自定文案 | ✅ `Hint.TooMany / .Failed / Blocker.*` |
| §3.8 | Android 去录入页；macOS 弹无密码对话框；之后删了密码 Android 留锁屏、macOS 自动关 | ✅ 各端实现一致 |
| §3.9 | 冷启动必锁；离开计时（旋转/验证中不计）；「立即」当场盖；后台到点就盖（macOS）；睡眠/切换用户 | ✅ 两端均实现 |
| §3.10 | 通知不挂"允许"/"回复"；旧通知在接收端拦截改文字；锁着时不弹节点命令权限框 | ✅ `SecondaryWindows.kt` + `Notifier.kt`（已在 commit 4b12444e 合入） |
| §3.11 | 两值本地存储，不进 Core | ✅ `pam_plain` / `UserDefaults` |
| §3.12 | Android 13+ `setRecentsScreenshotEnabled(false)` | ✅ `AppLock.kt:93` |
| §3.13 | macOS 桥消息 get/set/verify；`capabilities` 含 `app_lock`；锁屏覆盖主+设置窗口；发布版关网页检查器 | ✅ `WebView.swift:214,657–662` |
| §4 文案表 | 中英两套 `strings.xml` / `Localizable.strings` / `en.ts` | ✅ 已写入 |

---

## 3 macOS 编译验证

```
bash macos/scripts/test_typecheck_app.sh
→ App typecheck 通过（45 个文件）  exit 0
```

LocalAuthentication 在 `AppLock.swift:10` 正确 import，`evaluatePolicy` 调用链编译无误。  
`AppLockView.swift` 与 `AppLock.swift` 分文件隔离（避免 `_LocalAuthentication_SwiftUI` 跨模块问题）。

---

## 4 Android 编译验证

命令：`JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home ./gradlew assembleCnDebug`  
环境：本机 JDK 17.0.17，Android SDK 34/36，Gradle slot 脚本（`gradle_slot.sh`）。

**BUILD SUCCESSFUL in 8m 10s，exit 0。APK：`android/app/build/outputs/apk/cn/debug/app-cn-debug.apk`**

- 25 个任务执行，14 个来自缓存，39 个可操作任务，无 error。
- AppLock.kt 及所有关联 class（Purpose、Hint、Blocker、authenticate callback）编译通过。
- `android.hardware.biometrics.BiometricPrompt` 框架层 API（minSdk 29），无需额外依赖。
- `USE_BIOMETRIC` 权限已在 Manifest 第 50 行。
- 模块默认关，`app_lock_enabled = false`，首次启动不弹验证。
- 仅有 deprecation 警告（`EncryptedSharedPreferences`、`LocalLifecycleOwner` 等，均为项目其他模块既有问题，与应用锁无关）。

---

## 5 如何在端上启用测试

### Android
1. 仅在用户决定开启此功能后：设置 → 关于连续点版本 7 次 → 开发者选项 → 功能模块 → 开启应用锁模块；本报告未执行此操作
2. 设置 → 第二组 → 应用锁（需设备已录指纹/面容，否则跳系统录入页）
3. 打开开关后弹「解锁 Puse」验证，成功后开关变蓝
4. 按 Home 离开 App，等设定时长后再回来，验证锁屏出现并弹 BiometricPrompt

### macOS
1. 使用已有原生 App；仅在用户决定启用后，在开发者选项 → 功能模块开启应用锁模块，本报告未执行此操作
2. 打开 App → 设置 → 应用锁（只在原生壳且模块启用时显示）
3. 开关打开 → 弹「是否允许 Puse 使用触控 ID 或 Mac 登录密码」验证
4. 切换其他应用超过 15 分钟（或设「立即」），回到 App 验证锁屏

---

## 6 已知限制与后续

| 项 | 说明 |
|---|---|
| 模块与本机锁均默认关 | MVP 收缩（commit 35eb66c1）使模块默认关闭并隐藏设置入口；只有用户另行决定启用模块后才能设置本机锁。模块关闭不解除已设锁，见 REGISTRY.toml 的 summary |
| macOS 真机 Touch ID 测试 | 原报告仅记录 typecheck 通过，未做真实 Touch ID 交互；本次文档整理未重跑构建 |
| Android 真机生物识别测试 | 原报告未做真机生物识别验证；模拟器可覆盖的路径取决于 API 版本和已配置凭据，不能代替真实设备验收 |
| web（浏览器直开） | 按 spec 不显示「应用锁」行（`hasAppLock()` 返回 false），符合设计 |
| Core | 应用锁是纯端上功能，Core 不改，CONTRACT.md 不变 |

---

*生成：Claude Opus 5.5，2026-11-08，任务：app-lock-enable*
