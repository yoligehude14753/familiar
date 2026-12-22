# nanoMuse → PUSE（C0-9 手机操作器）

来源：`~/Documents/nanoMuse-src`，commit `f86708a`，GPL-3.0-or-later。以下文件由 android-hands 包（`claude/fx-android-hands`）从 nanoMuse 搬入，本包逐字节复用同一份（两边合入时内容一致），出处以那份文件首行为准。

| PUSE 文件 | nanoMuse 来源 |
|---|---|
| `android/app/src/main/java/dev/yoli/pam/accessibility/PamAccessibilityService.kt` | `android/src/android/app/src/main/java/com/openminis/app/accessibility/MinisAccessibilityService.kt` |
| `…/accessibility/NodeRegistry.kt` | `…/com/openminis/app/accessibility/NodeRegistry.kt` |
| `…/accessibility/AccessibilityRecovery.kt` | `…/com/openminis/app/accessibility/AccessibilityRecoveryManager.kt` |
| `…/accessibility/RestrictedSettings.kt` | `…/com/openminis/app/accessibility/RestrictedSettingsManager.kt` |
| `…/node/hands/TapWords.kt`（M62 起只留输入框属性的脱敏判断 `secretField` / `identityField` / `entersSend`；付款 / 删除 / 发送 / 注册按钮词表已删） | `…/io/github/nanomuse/guard/TapWords.kt` |
| `android/app/src/main/java/dev/yoli/pam/hands/PhoneGuard.kt` 的 `MikaLoopWatch` | 借 `hands/HandsLoopWatch.kt` 的结构与阈值（3 次提醒、6 次停），按节点树指纹自写 |
