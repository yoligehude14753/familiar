# nanoMuse → PUSE：android-1 包（Android 保活、崩溃安全模式、落盘日志、明文规则、长文字）

来源 nanoMuse commit f86708a，GPL-3.0-or-later。路径相对 nanoMuse 的 `android/src/android/app/src/main/java/`，PUSE 路径相对 `android/app/src/main/java/dev/yoli/pam/`。

| PUSE 文件 | nanoMuse 原文件 | 改了什么 |
|---|---|---|
| `diag/AppLog.kt` | `com/openminis/app/logging/AppLogger.kt` | 只留按天落盘 + 15 天清理 + 单日 4 MB 上限；去掉设置里的开关（常开，不记聊天内容）；新增 `bundle` / `pickForReport`，给「数据与隐私 → 问题报告」附手机日志 |
| `diag/LogcatTailer.kt` | `com/openminis/app/logging/LogcatTailer.kt` | 仅 debug 包启用；跳过 `Puse.` 自身标签避免回灌 |
| `diag/EnvBanner.kt` | `com/openminis/app/diagnostics/EnvironmentBanner.kt`、`MemorySnapshot.kt` | 合成一个对象；只记机型 / 系统 / ROM / 版本 / 内存（VmRSS、VmHWM），不记账号和地址 |
| `diag/CrashGuard.kt` | `com/openminis/app/crash/CrashFrequencyDetector.kt` | 1 小时内 2 次崩溃进安全模式；升级后的首次启动和用户点「继续打开」之前的崩溃不计；去掉 24 小时抑制和强制回首页（PUSE 启动本来就落主聊天） |
| `diag/SafeModeScreen.kt` | （无对应，界面按 PUSE 设计系统新写） | 安全模式页：分享崩溃记录 / 继续打开 |
| `service/WakeHold.kt` | `com/openminis/app/service/AgentForegroundService.kt`（acquireWakeLock） | 不在服务存活期常持锁，改为只在节点调用、上传、下载期间持 PARTIAL_WAKE_LOCK，计数 0→1 拿、1→0 放，单次最长 30 分钟 |
| `service/CoreService.kt`（onTaskRemoved） | `AgentForegroundService.kt`（onTaskRemoved） | 划掉任务后按当前连接状态重新 startForeground，并立刻排一次 KeepAliveWorker 兜底 |
| `SafeStart.kt` | `com/openminis/app/share/ShareHandoffPolicy.kt` | 只留「主 Intent 失败 → 去掉 CLEAR_TOP/SINGLE_TOP 重试 → 再失败只记日志」阶梯，用于快捷对话拉起主界面 |
| `net/LanOnly.kt` | `io/github/nanomuse/net/LanOnly.kt` | 加 ws:// 判断、100.64/10、IPv6 ULA / 链路本地、`.ts.net` 等本地后缀；新增 OkHttp 拦截器（带令牌的明文公网请求直接拒绝，排在 Noise 隧道拦截器之后） |
| `net/OkHttpAwait.kt` | `io/github/nanomuse/net/OkHttpAwait.kt` | 改成 `await { response -> … }`，在回调线程里读完响应体并关闭；协程取消即取消请求 |
| `ui/LongText.kt` | `ui/chat/PastedTextBuffer.kt`、`share/ShareReceiverActivity.kt`、`ui/chat/LargeContentGuard.kt`（思路） | 超过 15000 字的粘贴 / 分享转成 txt 附件；超过 32000 字的已完成消息先渲染开头约 8000 字，切在换行处、不切断代理对 |
| `ui/Reactions.kt`（copyMarkdown）、`ui/MessageActions.kt` | `ui/chat/MarkdownClipboard.kt`（思路） | 长按菜单在「复制」（去记号）之外加「复制 Markdown」，只去掉内部引用标记和分段标记 |
