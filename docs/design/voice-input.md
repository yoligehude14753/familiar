# 语音输入（voice_input）

用户 11-05 晚定：语音输入只做 ASR（语音转文字）。点输入栏的麦克风 → 识别 → 文字流式填进输入框 → 用户可以改，再自己点发送。

引擎顺序（11-17 14:51 用户定；web 一列按下表选，`web/src/lib/dictation.ts pickEngine`）：

| 在哪里 | 顺序 |
|---|---|
| Mac 壳（能力含 `dictation`） | 苹果系统识别 `native` → 不可用时交给 Core（`core`） |
| Windows 壳 | 没有系统识别，直接 `core`（不试浏览器内核自带识别） |
| 独立浏览器 | Chrome 自带本机识别 `web` → 不可用时 `core` |
| 手机（Android） | 手机上自己跑模型为主 → 卡 / 配置差时交给 Core（见下文 Android 与「服务器识别与自动切换」） |
| 都不行 | `none`，麦克风不出现 |

桌面壳不内置识别引擎。Core 那份识别模型只在真要用到时才下载（见「Core 自己那份模型：用到时才下」）。

约束：

- 不走云端模型。Core 是用户自己的 Familiar 服务器；录音只在内存里流过、不落盘，识别出的字不进日志。
- 系统自带识别能用就用，不需要下模型。
- 都识别不了时，按钮不出现，或显示不可用和原因。
- 只在输入栏现有的麦克风键上加状态（正在听、不可用、准备进度），不加新界面。

模块：`voice_input`，默认开（`core/src/pam/modules/REGISTRY.toml` 里写了理由：这个模块只在端上运行，音频不出设备，没有作业也没有提示块，麦克风入口本来就在）。关掉以后输入栏不放麦克风，空输入时显示灰掉的发送键。已经给过的系统权限不动。

## 以前为什么下掉

`git log` 里没有真正做过识别的提交。web #115 照 参考产品 放了麦克风入口（R17.3），点了只提示「语音输入还没开通」。Core `pam/voice/` 只有 Protocol、MockASR 和 HTTP 后端，没有接真后端。voice-gate（`claude/voice-gate`）按 Core `hello_ok.voice.dictation` 在没开通时隐藏麦克风。本分支建在 voice-gate 之上，规则不变：没开通就不显示。只是「开通」改成看端上的本机识别引擎，因为音频不上传 Core，Core 有没有配 ASR 和这里无关。

## 显示规则（合并会话 11-06 定，统一在 web `lib/voice.ts` 的 `micState`）

麦克风是发送键左边单独的 32 点击区按钮（Figma 490:138，voice-gate）。发送键常在。

| 情况 | 麦克风 |
|---|---|
| 模块关着，或这台设备没有可用的识别引擎（系统识别不可用且 Core 也不能识别、壳没声明 `mic`、非安全上下文即 http 的局域网地址） | 不渲染，不留空位 |
| 回复中 | 照常显示、照常能用（T-390，docs/design/chat-queue.md）：说的字进输入框不自动发，按发送进排队列表；键的顺序 + 输入框 麦克风 发送 停止。Android 框里有字也保留麦克风（不再和发送共用一个位置） |
| 有引擎但用不了（没给麦克风或语音识别权限、没有麦克风） | 灰掉（0.45），title 写原因，点了在上方提示 |
| 能用 | 正常 |
| 正在听 | 浅 accent 圆底 + accent 图标，图标透明度 1↔0.45 循环 1.2 秒 |
| 识别中（点了停、等最后一段，≤2 秒） | 同底，图标 0.45 不闪，不可点 |
| 正在准备（浏览器在装这种语言的本机识别包；或 Core 在下识别模型，title 显示百分比） | 同「识别中」的样子，但可点：再点取消；空输入占位「正在准备…」 |

### 三端一致的开始与收尾（T-391、T-392，以 Android 现有做法为准）

- 开始途中（Mac 等麦克风 / 语音识别权限框，浏览器装语言包）点麦克风、离开页面、切会话 = 取消：等完权限框或语言包也不开录音。Mac 原生 `dictation.start` 这时回 `{error: "cancelled"}`，页面不报错；旧壳不认取消、仍回了 `session` 时页面立刻再发一次 `dictation.cancel`。
- 停止后最终结果最多等：本机识别（Mac `DictationRun.finalWait`）2 秒；Core 识别 8 秒（契约「听写收尾」，web `FINAL_WAIT_MS`、Android `ServerDictationEngine` 的 finish 超时同值，Core 收尾要跑最后一段解码）。到点按已写进框的中间结果收尾，不卡在「识别中」。
- 一次最长 120 秒（三端），到点自动停，字留着。
- 边听边按发送：先取消听写再发，后面的识别结果不再写回已清空的输入框。
- 离开即停，已识别的字留在框里（照系统输入法）：
  - Web：标签页隐藏 / 窗口最小化（`visibilitychange`）。
  - Mac 壳：另加 App 切走、锁屏、屏幕睡眠、系统睡眠、切换用户（`DictationRun` 里列的通知）。
  - Android：`ON_STOP`（切后台、锁屏）；API 31+ 音频模式变成响铃 / 电话 / 网络通话（`VoiceInput.callInterrupts`）；正在通话时不开始，提示麦克风被占用。
- 浏览器语言包装失败报「本机识别的语言包没下载成功，检查网络后再试」（`install_failed`，下次还能点），不再说「不支持这种语言」；`available()` 明确回 `unavailable` 才说不支持。

## 调研结论（11-06，asr-desktop）

| 方案 | 本机？ | 中文 | 结论 |
|---|---|---|---|
| macOS `SFSpeechRecognizer` + `requiresOnDeviceRecognition = true` | 是。系统保证不联网，不支持时报错，不会回退到服务器 | 本机实测 zh-CN、en-US 的 `supportsOnDeviceRecognition = true`；zh-TW、zh-HK、ja-JP 是 false | **Mac App 用这个** |
| macOS 26 `SpeechAnalyzer` / `SpeechTranscriber` | 是。模型由系统托管（AssetInventory），不占 App 体积 | 支持的语言要运行时查 `supportedLocales` | 更好，但要 macOS 26 SDK。本机只有 CLT 15.2 SDK 编不了。以后升 SDK 再加，`#available(macOS 26)` 优先用它，否则退回 SF |
| WKWebView 里的 `webkitSpeechRecognition` | 不保证。Safari 的实现走 Apple 听写服务器，网页没法要求本机 | — | 不用。壳里一律走原生桥 |
| Safari | 同上 | — | 显示不可用（「这个浏览器不支持本机语音识别…」） |
| Chrome 默认 Web Speech | 否。音频发到 Google 服务器 | — | 不用 |
| Chrome Web Speech `processLocally: true` + `SpeechRecognition.available()/install()`（W3C 草案，Chrome 新版） | 是。规范要求「MUST be performed locally」 | 由浏览器决定，运行时用 `available({langs:['zh-CN'], processLocally:true})` 查 | **纯 Web 用这个**，查到 `unavailable` 就显示不可用 |
| whisper.cpp wasm | 是 | tiny 约 78 MB（q5_1 量化 32 MB），base 约 148 MB（q5_1 60 MB）。tiny/base 的中文准确率差，而且不是流式 | 不做。首次要下几十 MB，非流式，体验不如上面两种 |
| sherpa-onnx wasm（流式 zipformer 中英双语、paraformer、SenseVoice） | 是 | 有中英双语模型，有官方 HF Space 演示。发布包：small-bilingual 流式 458 MB（含 fp32/int8 和测试音频），SenseVoice int8 163 MB | 不做默认兜底。体积太大，占内存和 CPU，和「禁止本机高算力」冲突。以后要做离线 Web 时可以考虑它 |

竞品逆向（本机 /Applications，`otool -L`、`strings`）：

- **参考产品**（Mac）：链接了 `Speech.framework`，Info.plist 里有 `NSSpeechRecognitionUsageDescription`（用来「transcribe your voice messages」）。但输入栏听写走自家后端：`DictationBackend`、`VMNoiseDictationBackend`、`VoyagerDuplexDictationBackend`，接口是 `/api/voice/dictation?sample_rate_hz=`，模型 id 来自 `endo_alo_dictation_model_id`。也就是说，输入栏听写在云端。
- **微信 Mac**：语音转文字走 CGI `voicetrans`（reqid 381），在服务器端完成。包里有本机 OCR 模型（`text_rec_zh*.xnet`），没有 ASR 模型，也没有链接 Speech.framework。
- **Today**：本机没有安装 Mac 版，只有 Android 截图。由 asr-android 看。

这两家都把听写放在云端，所以照搬不了；我们要求本机识别，只能用系统能力。

## Mac App（WKWebView 壳）

- 原生：`macos/Sources/PamMac/Dictation.swift`。`AVAudioEngine` 输入 tap → `SFSpeechAudioBufferRecognitionRequest`（`requiresOnDeviceRecognition`、`taskHint = .dictation`、`addsPunctuation`、`shouldReportPartialResults`）。一次最长 120 秒，到时自动停。换页或重载时作废这一次。
- 桥（`WebView.swift`）：`__PAM_NATIVE__.capabilities` 含 `dictation`。
  - 页面 → 原生：`dictation.status {lang}` → `{available, reason?, locale, on_device}`，不弹权限框；`dictation.start {lang}` → `{session, locale}` 或 `{error}`，第一次会弹麦克风和语音识别两个系统框；`dictation.stop`；`dictation.cancel`。
  - 原生 → 页面：`window.pamNative.dictation({session, kind: partial|final|end|error, text?, reason?})`。`text` 是这一次说到现在的全文，不是增量。
- 不可用原因代码：`unsupported_locale`、`no_on_device`、`mic_denied`、`speech_denied`、`restricted`、`no_input`、`busy`、`failed`、`no_speech`。文案在 web `lib/dictation.ts reasonText`，中英两版都有。
- 权限文案（`Info.plist` 和两份 `InfoPlist.strings`）：
  - 麦克风：「语音输入时，Familiar 用麦克风听你说话。」/ "For voice input, Familiar Global listens through the microphone."
  - 语音识别：「语音输入把你说的话转成文字。」/ "Voice input turns what you say into text."
  - 识别顺序是「苹果系统识别 → 不可用时交给 Core」，交给 Core 时录音会发到用户自己的 Familiar 服务器，所以两句都不写「只用本机识别」。
  - 注意：macOS 的语音识别授权框自带一段系统文字，大意是来自这个 App 的语音数据会发给 Apple 处理请求。我们没法去掉它。
- 自检：`bash macos/scripts/test_dictation.sh`。用 `say` 生成中英文音频写到文件，按同样设置强制本机识别，检查结果里有关键字。不开麦克风，也不外放。要在终端或 App 第一次运行时允许「语音识别」。

## Web（浏览器、Mac 壳、Windows 壳里的界面）

`web/src/lib/dictation.ts`（引擎）、`pcm.ts`（音频处理）、`micCapture.ts`（取样）：

- 引擎三个：`native`（Mac 壳系统识别）、`web`（浏览器 `SpeechRecognition` 且带 `processLocally` 和 `available()`；`available` 返回 `downloadable` 时点击后调 `install()`）、`core`（交给 Core）。顺序见文首的表；壳里的界面不用浏览器内核自带识别。
- **`core` 可用 =** 页面是安全上下文（`window.isSecureContext`，https 或 localhost）**且** Core 能识别（`hello_ok.voice.server.available` 为真，或 `reason == "no_model"`：有引擎、模型还没下，点了就开始下；`off` / `no_engine` / `engine_failed` 不算）**且**（在壳里时）壳的能力含 `mic`（壳允许网页录音）。握手到达、断线、`voice.model` 事件时重新算一次。旧 Core 没有 `voice.server` 字段 = 不可用，不写专门分支。
- 非安全上下文：`web` 和 `core` 都不可用，`engine = none`，麦克风不出现；壳自己的 `native` 不受影响。
- **回落表**（`dictation.ts` 顶部 `FALLBACK`）：「引擎不可用」类 → 这一次自动改用 `core`：`no_on_device`、`unsupported_locale`、`install_failed`、`failed`、`no_engine`；「用户或硬件」类 → 不回落、直接显示：`denied`（没给权限）、`mic_busy`、`no_mic`、`no_speech`。`core` 也不可用时不回落、照常显示原因。每个原因码都必须有一项和一句文字（`reasonText` 没有 default 分支，TypeScript 穷尽检查）；`insecure_context` 只用于内部判断，不显示文字。
- **`core` 引擎的一次听写**：
  1. `getUserMedia({audio:true})`，错误：`NotAllowedError` / `SecurityError` → `denied`，`NotFoundError` → `no_mic`，`NotReadableError` → `mic_busy`。
  2. `AudioWorklet`（脚本内联成 Blob）取 Float32 采样，按 AudioContext 的实际采样率流式线性插值重采样到 16 kHz，转 16 位有符号小端字节。
  3. `voice.dictation.start {sample_rate_hz: 16000}` → `dictation_id`、`stream_no`。**返回之后**阶段才是 `listening`，之前是 `starting`；这段时间采到的音频先攒着（最多约 10 秒），返回后补发，不在 `starting` 时发音频。
  4. 音频帧 `0x56 | stream_no（uint32 大端）| PCM`，每帧 100 ms，经同一条连接发出（`CoreClient.sendBinary`：Noise 连接走 `NoiseSocket.sendBytes`，标志位 `bit1`，超过分片大小时分片；明文 WebSocket 直接发字节）。
  5. 收 `voice.transcript`（整句，不是增量）：`endpoint: true` 当 final，并自动停；收 `voice.error`（只有 `code`）：`busy` → `server_busy`，`idle_timeout` → `no_speech`，`engine_failed` / `bad_frame` / `not_available` → `server_down`。`server_busy`、`server_down` 的话与 Android `vs_why_busy`、`vs_why_error` 同一句。
  6. 停止 → `voice.dictation.finish`，这个请求自己的超时就是 `FINAL_WAIT_MS`（8 秒，不另设兜底计时器先发 cancel）；超时才发 `voice.dictation.cancel` 并按已写进框的字收尾，finish 回错误码时照第 5 步映射；取消 → `voice.dictation.cancel`。连接断开（`_disconnected`）、页面切到后台、`MAX_MS` 到时都收尾，并停掉麦克风轨道。
- **Core 的模型还没下好**：握手 `server.available = false`、`reason = "no_model"`。点麦克风照常发 `voice.dictation.start`（Core 由此开始下），回 `not_available` 并带 `model{state, have, size}` 时：不置失败，阶段留在 `starting`，麦克风按 `have / size` 显示百分比（复用「正在准备」的样子），停掉麦克风轨道。订阅 `voice.model{state, have, size, error?}` 更新进度；`ready` 后回到空闲、麦克风可用，**不自动开麦**，用户再点一次开始；带 `error` → `server_down`。`dictation.ts` 保存的 `voice.server` 状态随 `voice.model` 更新，不只在握手时取。
- 输入栏（`pages/Chat.tsx` Composer）：
  - 空闲：麦克风。
  - 点一下：开始听。键变成高亮的「停止语音输入」（`aria-pressed`），框是空的时候 placeholder 是「正在听…」，识别出来的文字实时写进框里，接在原有文字后面（中文直接接上，英文单词之间补空格）。
  - 再点一下，或者开始手动改字：停止。结果留在框里，用户自己发送。
  - 有引擎但不可用（没有权限等）：麦克风灰掉（`aria-disabled`，不用 `disabled`，这样还能点出提示），点了在输入栏上方说原因。没听到、识别失败、服务器忙只提示一次，按钮不一直灰着。
  - 窗口回到前台时重新查一次。用户在系统设置里改了权限，回来就能用。
- Safari、Firefox 的独立网页端用同一份代码，不为它们单独写兼容代码（https 入口能用就用；不行不追加工作）。

## Android（asr-android）

> 用户 11-06 先定只用系统本机引擎；后来定「Android 接自带小模型做本机识别（sherpa-onnx 一类），不在 MVP 里，排在 MVP 之后」。
> MVP 之后（需求清单 #37，`cursor/asr-sherpa-android`）接了自带 sherpa-onnx 模型；11-17 用户定：**系统本机识别不再参与**（`OnDeviceDictation` 已删），手机上自己跑模型为主，卡 / 配置差时交给 Core，见下文「自带模型」「服务器识别与自动切换」。
> 下面「调研结论」「验证」里关于系统识别的部分是当时的决策记录，不是现行实现。
> **未验证：** Redmi 国行真机未实测。

### 调研结论

**系统 `SpeechRecognizer` 有两种工厂：**
- `createSpeechRecognizer(ctx)`：交给系统默认识别服务。SDK 文档明说「实现很可能把音频流式发到远端服务器」。`EXTRA_PREFER_OFFLINE` 只是请求，服务可以不理；我们没法确认音频没出手机。**不用**。
- `createOnDeviceSpeechRecognizer(ctx)`（API 31+）：绑定系统的 on-device 识别服务（`config_defaultOnDeviceSpeechRecognitionService`），按定义在本机识别。`isOnDeviceRecognitionAvailable` 为 false 时创建会抛 `UnsupportedOperationException`。API 33+ 有 `checkRecognitionSupport`（列出已装 / 可下载的语言）和 `triggerModelDownload`（下载语言包，可能弹系统确认）。语言没装时 `onError` 报 `ERROR_LANGUAGE_UNAVAILABLE`(13)，不支持报 `ERROR_LANGUAGE_NOT_SUPPORTED`(12)。

**谁提供 on-device 服务：**
- 带 GMS 的机器（Pixel、海外版、模拟器 Google APIs 镜像）：Android System Intelligence `com.google.android.as` 的 `AiAiSpeechRecognitionService`。本机模拟器 ChubV2Shots（API 36）`pm query-services -a android.speech.RecognitionService` 能看到它。中文（zh-CN）离线包要下载一次。
- 小米 / Redmi 国行 HyperOS：没有 GMS、没有 ASI。系统识别服务是小爱（`com.xiaomi.mibrain.speech` 一类），是否声明为 on-device 服务、对第三方是否响应，网上没有可靠资料，本机无法实测。**未验证**。按 Mika（`src-mika/voice/SystemSpeech.kt`）的经验，国产 ROM 常见「系统说有识别服务，请求发过去一个回调都不给」，Mika 为此做了 3 秒无响应判定和换服务重试；它退到的是联网识别，我们不能退。
- 结论：国行机大概率 `isOnDeviceRecognitionAvailable=false` 或不响应，系统路线覆盖不了用户的 Redmi 测试手机 Pro，只能靠自带引擎兜底。

**离线引擎兜底（App 自带模型）：**

| 引擎 / 模型 | 体积（int8） | 速度 | 备注 |
|---|---|---|---|
| sherpa-onnx `streaming-zipformer-multi-zh-hans-2023-12-12` | 约 69 MB（enc 67 + dec 1.2 + joiner 1.0） | RTF 0.088（文档测试机，单线程） | 14k 小时普通话训练，流式，中文首选 |
| sherpa-onnx `streaming-zipformer-zh-int8-2025-06-30` | 约 160 MB | RTF 0.15 | 更新、更大 |
| sherpa-onnx `streaming-zipformer-bilingual-zh-en-2023-02-20` | 约 190 MB | RTF 0.108 | 中英混说 |
| Vosk `vosk-model-small-cn-0.22` | 约 42 MB | 实时 | Kaldi，准确率明显低于 zipformer |

sherpa-onnx 有官方 Android AAR（JNI，arm64-v8a 约 10 MB 原生库），Apache-2.0。模型不打进 APK（会让安装包大 70 MB 以上），首次使用时下载到 App 私有目录，下载前说明大小并让用户确认。RTF 0.1 量级在 Redmi 测试手机 Pro（骁龙 7s Gen 2）上应能实时流式，**未实测**。

**别家怎么做：**
- 参考产品 Android：听写三引擎 `DictationEngineType` = `voyager`（云端 wss）、`android`（`OnDeviceDictationEngine`，系统 `SpeechRecognizer` 端侧）、`vm`（经 VM）（`muse-android-逆向-节点配对通信.md` 语音一行）。端侧那条就是 `createOnDeviceSpeechRecognizer`。
- Mika（`phone-agent-reverse/src-mika/voice/`）：按住说话；系统识别优先 on-device，否则 `createSpeechRecognizer` + `EXTRA_PREFER_OFFLINE`；系统不可用时可选服务商模型或豆包流式 ASR（云端）；按住时一段结束自动重开、各段拼接；「自带识别不响应时照实说，不悄悄改用要花钱的服务商」。
- Tapilot：OkHttp WebSocket 云端转写，不是本机。
- Today、微信 Android：手上没有它们的逆向资料，本期没拉 APK。微信语音转文字公开可见的是腾讯云端识别，不符合本机约束，对方案没有参考价值，所以不再追。**未取证**。

### 方案与取舍

现行实现：**自带 sherpa-onnx 模型为主，卡 / 配置差 / 引擎起不来时交给自己的 Core**；系统 on-device 识别（`createOnDeviceSpeechRecognizer`）不用，`createSpeechRecognizer`、`EXTRA_PREFER_OFFLINE`、联网识别也不用。

1. 能力判断（`VoiceInput.choose`）：模块 `voice_input` 没开 → 不放麦克风；这台设备跑不了自带引擎（不是 arm64 或原生库加载失败过）→ 本机引擎为 `None`，识别方式为「自动」时直接交给 Core。
2. 没给录音权限 → 点麦克风先申请；拒绝且不再询问 → 提示去系统设置开。
3. 自带模型没下好 → 麦克风灰掉，点了在输入栏上方给「下载本机识别模型（约 73 MB）」，用户点了才下载；「自动」时同时可以先交给 Core。
4. 自带模型文件损坏（校验不一致）：删掉、之后重下，这一次交给 Core，原因 `cc_mic_why_model_corrupt`；引擎起不来（原生库或模型加载失败）：这一次交给 Core，原因 `cc_mic_why_engine_failed`。

取舍：系统路线零体积、标点完整，但国行机多半用不了，且无法确认音频没出手机；sherpa-onnx 在 64 位 ARM 机型上都能用，代价是首次下载约 73 MB 和原生库体积，准确率略低、没有自动标点（需另配标点模型，本期没接）。

### 交互（和 web/Mac 同一套样式）

显示规则见上文「显示规则」表。布局差异：Android 主线输入栏还没做 参考产品 对齐 11-05 的「麦克风在发送键左边单独一颗」（web 8dfe81f7 只改了 web），仍是右侧一个圆键在麦克风 / 发送 / 停止之间切换；所以「回复中、没在听」时这个键是停止键，正在听时保留为麦克风（可停），和表里的结果一致。Android 改成单独麦克风键归输入栏对齐那条线，不在本分支。Android 的对应：
- 「有本机引擎」= 这台设备的自带引擎能用（arm64 进程、原生库没加载失败过）。不看系统识别，也不看 Core 的 `hello_ok.voice` 里已不存在的 `dictation` 键。自带引擎用不了时识别方式为「自动」就交给 Core，两边都不行才不放麦克风并说原因。
- 有引擎、缺录音权限 → 麦克风整键 0.45 透明，读屏「语音输入：需要麦克风权限」；点了申请权限，拒绝且不再询问时打开本 App 的系统设置页；回到前台重查。

- 点麦克风开始听：浅 accent 圆底（`accentSoft`）+ accent 麦克风，图标透明度 1 ↔ 0.45 来回 1.2 秒（同 web `.composer-mic.on`，减少动态时不动）；空输入占位改成「正在听…」；读屏「停止语音输入」。
- 中间结果实时写进输入框（接在点麦克风前已有的字后面），最终结果替换中间结果；用户随时可以改。
- 再点一次或说完自动结束 →「识别中」：同一个底，图标 0.45 透明不闪、不可点，等最终结果（最多 2 秒）；结束后键回到麦克风或发送（有字）。
- 出错（没听到、麦克风被占、不支持等）：在输入栏上方出原因一行（输入栏上方那一行），约 2.5 秒后消失。
- 正在听时离开聊天页 / 切会话 / 发送 → 取消识别，已写进去的字留着。

### 实现

- `android/app/src/main/java/dev/yoli/pam/voice/`：`VoiceInput.kt`（引擎选择、能力判断、错误码归类、文字拼接，纯逻辑可单测）、`DictationEngine.kt`（一次听写的接口和回调）、`ServerDictationEngine.kt`（交给 Core）、`AsrRoute.kt`（本机 / 服务器选择，纯逻辑）、`SherpaDictationEngine.kt`（自带模型）、`AsrModel.kt`（模型清单、下载、续传、校验、删除）。
- 输入栏 `ui/ChatComposer.kt` 的 `Slot` 加听写状态，状态逻辑在 `ui/Dictation.kt`；模块判断 `LocalModules.current.isOn("voice_input")`。
- Manifest：`RECORD_AUDIO`。
- 快速对话浮层 `showMic=false` 不变。

### 自带模型（sherpa-onnx，MVP 之后，需求清单 #37）

**引擎选择**（`VoiceInput.choose`，单测 `VoiceInputTest`）：

| 自带原生库能用（64 位 arm64-v8a 进程） | 自带模型 | 结果 |
|---|---|---|
| 否（32 位、x86、原生库加载失败过） | — | 本机引擎 `None`：「自动」交给 Core，两边都不行不放麦克风 |
| 是 | 本机已下好 | 用自带模型 |
| 是 | 托管方有（握手清单）、本机没下完 | 麦克风灰掉，点了出下载行（「自动」时也可先交给 Core） |
| 是 | 还不知道（连不上、还没收到 hello_ok） | 先不放麦克风，回前台再问 |

握手的 `hello_ok.voice.asr_models` 始终带清单，所以「托管方没有」不再出现；Core 自己那份模型的状态只影响「交给 Core」那条路（`server.reason`）。识别时引擎起不来、模型损坏也按「自动」换到 Core，并给 `cc_mic_why_engine_failed` / `cc_mic_why_model_corrupt` 一行原因。

**原生库**：`android/app/libs/sherpa-onnx-2.0.1-arm64.aar`（官方 static-link-onnxruntime 2.0.1 只留 `jni/arm64-v8a`，来源和 sha256 见 `app/libs/README.md`）。Apple 芯片 Mac 上的模拟器也是 arm64-v8a，所以不打 x86_64。`packaging.jniLibs.useLegacyPackaging = true`：原生库压缩进 APK、安装时解出，sherpa 24 MB 原生库在 APK 里占 9.7 MB；mlkit 原来不压缩的 42 MB 原生库也随之压缩，cnDebug APK 从 130.3 MB 变成 117.0 MB（不改打包方式会是约 154.6 MB）。代价是装机后多占解出来的原生库空间。

**模型**：默认 `zh-multi-int8` = sherpa-onnx `streaming-zipformer-multi-zh-hans-int8-2023-12-13`（encoder int8 70.1 MB、decoder 5.2 MB、joiner 1.0 MB、tokens，共 72.8 MB，流式 transducer，无标点）。也支持流式 zipformer2 CTC（清单 `kind: "ctc"`，角色 model + tokens）。

**托管与下载**：

- Core：`GET /v1/app/asr-models/<name>` 读 `<PAM_HOME>/dist/asr/<name>`（平铺文件，文件名字母数字开头、只含 `. _ -`），不存在 404；不鉴权（同安装包 `_dist_guard`：开源模型、不含用户数据）；`FileResponse` 自带 Range。归 voice_input 模块（`REGISTRY.toml` `owns.http`），模块关着回 404 `module_disabled`。Core 只托管文件，不加载、不识别，音频不经 Core。
- 清单 `<id>.json`：`{"id","version","kind":"transducer|ctc","files":[{"role":"encoder|decoder|joiner|tokens|model","name","size","sha256"}]}`。Core 自己放（见下「模型随 Core 放」）或部署侧用 `bash asr_model_stage.sh <模型目录> [id] [PAM_HOME]` 生成：平铺成 `<id>-<role>-<sha256 前 8 位>.onnx` 等，最后写清单。
- **模型清单在握手里常驻下发**（`hello_ok.voice.asr_models`，每个文件带 `urls`），手机直接从公开镜像或 Core 取，不依赖 Core 的状态。Core 自己那份模型用到时才下，没放好时 `hello_ok.voice.server` 回 `available:false`、`reason:"no_model"` 和 `model` 状态。
- **清单随握手下发**：`hello_ok.voice.asr_models` 始终带完整清单（`{id, version, kind, size, files:[{role, name, size, sha256, urls}]}`），`voice_input` 关着时为空。`urls` 按顺序：Core 自己（Core 已有这份模型才列，相对路径，端上拼自己连的入口）→ 公开镜像。端上按 `sha256` 校验；`sha256` 变了静默重下，不提示。不再有 `asr_digests`，也不再取 `<id>.json`。
- 换托管：运维设 `PAM_ASR_MIRRORS` 换公开镜像（Core 下发的清单里就是新地址）；端上没有构建期的托管地址开关（`-PpamAsrModelBase` / `BuildConfig.ASR_MODEL_BASE` 已删）。
- 端上（`AsrModel`）：存 `filesDir/asr/<id>/`；先写 `<name>.part`，断了带 `Range: bytes=<已有>-` 续传（206 追加，200 从头写，416 丢掉重下）；每个文件大小和 sha256 都对上才改名，比清单长或 sha256 不对就删掉报「校验没通过」；全部就位最后写 `manifest.json`，它在 = 已下好（之后启动只核对大小，不再算 sha256）。每个地址轮流试，一个文件最多 4 次。下载在进程级 scope 里跑，离开聊天页不打断；可暂停，暂停后 `.part` 留着下次接着下；下载前看剩余空间（缺的字节 + 8 MB）。单测 `AsrModelTest`（MockWebServer：完整下载、续传、服务端不认 Range、校验失败、过长、404、暂停、换地址重试）。

**识别**（`SherpaDictationEngine`）：先开 `AudioRecord`（16 kHz 单声道，`VOICE_RECOGNITION`，缓冲 3 秒）再加载模型，首次加载期间开口也不丢字；识别器整个进程复用。后台线程每 100 ms 送一块、解码，文字变了就回调中间结果；端点：开口后停顿 1.2 秒，或一直没开口 6 秒，自动结束；一次最长 120 秒。原生库加载失败（`UnsatisfiedLinkError` 等）这次进程里不再用自带引擎。debug 包同样认 `files/voice_test.pcm`。

**界面**（只在现有麦克风和输入栏上方那一行上，不加新界面）：

- 要先下模型：麦克风灰（0.45），点了在输入栏上方出一行「下载本机识别模型（约 73 MB），只下一次，之后在手机上识别，录音不上传」+ 右侧「下载」（accent 文字键）；再点麦克风收起。还没给录音权限时先不要权限，真开始听时再要。
- 下载中「正在下载本机识别模型 12 / 73 MB」+「暂停」；暂停后「本机识别模型还差约 61 MB 没下完」+「继续」；失败（网络 / 校验 / 空间）一句原因 +「重试」；下好「模型已就绪，再点一次麦克风开始说」约 2.5 秒后收起，麦克风恢复正常。
- 设置 › 管理 › 功能开关，模块列表下面：voice_input 开着、本机有模型文件时出一张卡「本机识别模型 / 已下载 73 MB。语音输入用它在这台手机上识别」+ 右侧红字「删除」，确认框后删整个目录。
- 模型清单拿不到（还没连上 Familiar、握手没到）：先不放麦克风，连上后自动出现；Core 那份模型没下好只影响交给 Core 这条路，不再有「托管方没有」的说明卡。
- 这几处样式照现有的原因行和设置卡，没出 Figma，需要视觉验收。

### Core 自己那份模型：用到时才下

- **按需下**（`core/src/pam/voice/asr_dist.py`）：Core 启动、设备连上都不下。触发点只有两个：有端发 `voice.dictation.start` 而 Core 还没有模型；有待转的录音 / 视频而 Core 还没有模型。从官方托管下（先 hf-mirror.com，再 huggingface.co，`PAM_ASR_MIRRORS` 可换），下到 `dist/asr/.part/`、Range 续传、大小和 sha256 都对上才挪进来，清单 `<id>.json` 最后原子替换，再删换版前留下的旧文件。同一时间只跑一次，失败 1 小时后再试。`voice_input` 关着、或 `PAM_ASR_AUTOSTAGE=0`（连按需也不下）时不下。已用 `asr_model_stage.sh` 放好的版本和 sha256 对得上就照认，不重下。
- **没下好时**：`server.available=false`、`reason="no_model"`、`server.model={state: missing|downloading|ready, have, size}`（失败后 `missing` 并带 `error`）。端上仍可发 `voice.dictation.start`：Core 开始下，这一次回 `not_available` 并带 `error.model`，端上显示进度；下载过程中 Core 推事件 `voice.model{state, have, size, error?}`（开始、按 `policies/voice.toml model_event_interval_s` 的进度、`ready`、失败）。下好后不替用户自动开始录音，用户再点一次才开始。
- **各端顺序**：Mac 苹果系统识别 → 不可用交给 Core；浏览器 Chrome 自带识别 → 不可用交给 Core；Windows 直接交给 Core；手机上自己跑模型为主，卡 / 配置差时交给 Core。桌面壳不内置识别引擎。
- **文件名带内容摘要**：换版本时新旧文件名不同，正在下旧版的手机不会拿到被原地覆盖的新内容，而是拿到 404。
- 单测：Core `test_asr_dist.py`（本地假托管、小文件：下载、续传、校验不对不放、换托管、换版本清旧文件、旧命名照认、启动和设备连上不触发下载、按需触发、`voice.model` 事件、握手清单与地址顺序、ops 脚本带摘要命名）。

### 部署模型到 Core（bugs-0.3.9.1 K7）

T-393 之后 Core 会自己放（上一节），下面的手动步骤只在要换成别的模型、或 Core 连不上 hf-mirror.com / huggingface.co 时用。放好后不用重启 Core（下载接口每次现读文件，`hello_ok.voice.asr_models` 每次连接现列目录），手机下次连上就出下载入口。

- 来源：sherpa-onnx 官方 `csukuangfj/sherpa-onnx-streaming-zipformer-multi-zh-hans-int8-2023-12-13`（Apache-2.0），国内用 hf-mirror.com（备用服务器 实测可达），GitHub release 国内不稳。
- 文件（共 76,321,340 字节 = 72.8 MiB；Core 上平铺成 `zh-multi-int8-*` 四个文件 + 清单）：

| 角色 | 上游文件名 | 字节 | sha256 |
|---|---|---|---|
| encoder | `encoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx` | 70,104,213 | `d6380c74c75aaf37a739061a9197440fc5ca3f73ee339e588268eff2e9d3bf84` |
| decoder | `decoder-epoch-20-avg-1-chunk-16-left-128.onnx` | 5,165,084 | `93f0df50c2834fe225bbabd664d59fc2488b15736fbc6acaabddec3188dea9b4` |
| joiner | `joiner-epoch-20-avg-1-chunk-16-left-128.int8.onnx` | 1,033,417 | `7fa442b8b35b1ab217dbceadb57a7da5388ee445c6c722eab576a57071e0dcea` |
| tokens | `tokens.txt` | 18,626 | （非 LFS，清单里由脚本现算） |

- 备用服务器（`ai@<LAN_IP>`，PAM_HOME = `~/.pam`；那里只部署了 core/diary/web，没有 ``，脚本从本机仓库经 ssh 喂过去）：

```bash
# 1. 在 备用服务器 上下载（约 73 MB，-C - 断了可续）
ssh ai@<LAN_IP> 'set -e; D=~/asr-src/sherpa-onnx-streaming-zipformer-multi-zh-hans-int8-2023-12-13; mkdir -p $D && cd $D
  B=https://hf-mirror.com/csukuangfj/sherpa-onnx-streaming-zipformer-multi-zh-hans-int8-2023-12-13/resolve/main
  for f in encoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx decoder-epoch-20-avg-1-chunk-16-left-128.onnx joiner-epoch-20-avg-1-chunk-16-left-128.int8.onnx tokens.txt; do curl -fL -C - -o "$f" "$B/$f"; done
  sha256sum *.onnx'   # 和上表对一遍
# 2. 在本机仓库根目录：平铺进 ~/.pam/dist/asr/ 并写清单（清单最后写，端上看到清单时文件都已就位）
ssh ai@<LAN_IP> bash -s -- '~/asr-src/sherpa-onnx-streaming-zipformer-multi-zh-hans-int8-2023-12-13' zh-multi-int8 /home/user/.pam < asr_model_stage.sh
# 3. 验证：清单 200、Range 206
ssh ai@<LAN_IP> 'curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:18810/v1/app/asr-models/zh-multi-int8.json;
  curl -s -o /dev/null -w "%{http_code}\n" -H "Range: bytes=0-99" http://127.0.0.1:18810/v1/app/asr-models/zh-multi-int8-encoder.onnx'
```

- 以后主备双机（主服务器 重新接手机）时，每台都要放一份；`dist/asr/` 不随 OTA 包更新，换模型版本时重跑第 2 步（清单原子替换）。

### 打进 APK 还是从 Core 按需下载（11-10 评估）

语音输入本来就是本地识别：手机上的 sherpa-onnx 模型，音频不出手机（交给 Core 时只发到自己的服务器）；Core 只托管模型文件，不加载、不识别。问题只在模型怎么到手机上。基准：0.3.9.1 cnDebug APK 117,960,647 字节（约 118 MB，sherpa 原生库已在包里，压缩后占 9.7 MB）。

| | 打进 APK（assets） | 从 Core 按需下载（现行） |
|---|---|---|
| 安装包 | 默认压缩 +59.2 MB（实测 deflate：encoder 70.1→53.7、decoder 5.2→4.8、joiner 1.0→0.7 MB）→ 约 177 MB；为了直接读文件不压缩则 +76.3 MB → 约 194 MB | 不变，118 MB |
| 每次升级 | OTA 是整包，每个版本都多下约 59 MB；发版两个渠道各多约 59 MB 上传（v0.2.0 APK 上传本来就是发版最慢的一步） | 模型只下一次，升级不重下 |
| 手机占用 | APK 常驻；sherpa 要文件路径时还得解出一份到私有目录（再 +76 MB），否则走 AssetManager 整读进内存 | 只在需要的手机上占 73 MB，可在设置里删 |
| 谁用得上 | 所有手机都背 59 MB，不管用不用语音输入 | 只有用语音输入的手机才会提示下载，用户点了才下 |
| 首次可用 | 装好即用，离线也行 | 先连上 Core 下一次（经 Cloudflare 大文件入口，可续传）；之后离线可用 |
| 部署 | 不依赖 Core | 每台 Core 要放一次（K7 就是漏了这步） |

结论：维持按需下载，补上部署（上一节）并在端上如实显示「暂不可用」。如果以后要「装好就能用」，折中是只给 cn 渠道（目标机是国行 HyperOS，没有系统中文识别）打包，global 仍按需；代价是 cn 包到约 177 MB、每次 OTA 多 59 MB。

### 验证

- （以下「验证」是当时的记录；系统识别那条已于 11-17 删除。）模拟器（ChubV2Shots，API 36，Google APIs，11-06 04:08）：入口、权限、识别链路都走通了，**中文没识别出来**。
  - voice_input 开着时麦克风显示「语音输入」；点了弹系统录音权限框（Allow Familiar to record audio?），允许后进入识别。
  - 音频用 debug 钩子 `files/voice_test.pcm`（macOS `say -v Tingting「帮我查一下明天北京的天气」`，16 kHz 单声道）经 `EXTRA_AUDIO_SOURCE` 送进识别器，ASI 日志 `Create input stream from external audio PFD`，链路正确。
  - ASI（SODA）`Initialize Soda [locale: zh-CN]` → `MDD does not support locale: zh-CN` → `error 12`；`checkRecognitionSupport` 只给出 en-US 语言包（soda-en-US-v3072，62 MB）。也就是说**这台模拟器上的系统 on-device 识别不支持中文**，不是没下载。（这一轮是旧规则：点了提示「本机语音识别不支持中文」；按现行规则引擎探测阶段就判为没有，不放麦克风，见截图 1。）
- 模拟器状态截图（11-06 05:2x，`design/qa/asr-android/`）：1 本机引擎不支持中文 → 不放麦克风、灰发送键；2 debug 把识别语言改成 en-US（`files/voice_test.lang`）→ 有引擎、缺权限 → 灰麦克风；3 点了弹系统录音权限框；4 允许后「正在听…」+ 浅 accent 麦克风；5 英文测试音频识别成「What is the weather in Beijing tomorrow」写进输入框，键变发送。debug 音频按实时速度经管道送入，链路和真麦克风一样走 SODA 中间结果 / 最终结果。中文文字仍未识别成功（模拟器没有中文包）。
- 由此修正结论：系统 on-device 路线在模拟器（ASI 无中文包）和国行 HyperOS（无 GMS）上都识别不了中文。要让中文听写真能用，sherpa-onnx 自带引擎不是「兜底下一期」，而是主路线。代价：AAR 全 ABI 47 MB（只留 arm64-v8a 估计 12–15 MB），模型 multi-zh-hans int8 约 69 MB 首次下载，需要找国内可达的托管（GitHub release 国内不稳）。用户 11-06 定暂不接。
- 自带模型（11-07，`cursor/asr-sherpa-android`）：本机临时 Core 的 `dist/asr/` 放真模型（`asr_model_stage.sh`），`/v1/app/asr-models/zh-multi-int8.json` 取到清单，四个文件下载后大小和 sha256 全对；编码器先取前 10 MB 再续传得 206，合起来 sha256 一致；不存在、路径穿越 404。用经 Core 下载的模型文件在 Mac 上（Python sherpa-onnx 1.12.40，同一套流式解码）识别 `say -v Tingting「帮我查一下明天北京的天气」`，结果一字不差。
  - 模拟器（ChubV2Shots，API 36，arm64-v8a，Google APIs；APK 指向本机临时 Core）：系统探测 zh-CN 不支持 → 麦克风灰（读屏「语音输入：需要先下载本机识别模型」）→ 点了出「下载本机识别模型（约 73 MB）…」+「下载」→ 点下载后「正在下载本机识别模型 66 / 73 MB」+「暂停」，Core 日志四个文件经 Noise 隧道 200 → 下完写 `manifest.json`，麦克风恢复 → 点麦克风（debug 音频 `files/voice_test.pcm`，同上那句）「正在听…」→ 中间结果「帮我查一下明天北」→ 最终「帮我查一下明天北京的天气」写进输入框，键变发送。第一轮最后的「气」被吞，收尾前补 0.8 秒静音后完整。设置 › 管理 的功能开关下面出「本机识别模型 / 已下载 73 MB…」+「删除」，确认后目录清空、卡片消失，输入栏回到灰麦克风。
- 真机 Redmi 测试手机 Pro（HyperOS 国行）**未验证**：需要确认 `isOnDeviceRecognitionAvailable` 返回什么、小爱识别服务对第三方是否响应、中文识别效果；预计没有本机引擎，届时应不放麦克风、空输入是灰发送键，要在真机上确认不闪退、探测不卡住（探测有 4 秒超时）。

## 服务器识别与自动切换（11-12，voice-server）

用户 11-12 16:01 定：「走本地和服务器，就是移动端也正常下，正常启用，但是过载了，或者说内存占用比较高，或者起不来，就走服务器，这个就自动切换，然后用户可以在设置里强制使用某一种方式」。

### Core：流式识别（`pam/voice/stream_asr.py`）

- 和手机同一套模型：读 Core 自己托管的 `dist/asr/<id>.json` 清单和文件（就是手机下载的那份），sherpa-onnx Python 包（和 Android AAR 同为 2.0.1），只用 CPU，`num_threads` 默认 1。
- 依赖 `sherpa-onnx==2.0.1` 写进 `core/pyproject.toml`，清华 / 阿里 PyPI 镜像有 mac / Linux / Windows 各架构的 cp312 轮子（每个平台 11–17 MB，不用 numpy）。懒加载：装不上时 `hello_ok.voice.server.reason = "no_engine"`，Core 照常起。
- 协议沿用现有的：`voice.dictation.start` → 二进制帧 `0x56 | stream_no | s16le` 上行 → `voice.transcript{id, status:"partial", text, endpoint?}` 下行 → `voice.dictation.finish` 回最终文字（`backend:"server"`）。Core 判出说完（静音 `endpoint_silence_s`）时在 partial 上带 `endpoint:true`，端上收到就停录、发 finish。接口不带任何 Android 专有字段，iPhone / web 以后照接（CONTRACT「服务器流式识别」）。
- 音频：每块进内存队列、喂给解码器后即丢，不写盘；日志只记音频秒数、解码耗时和字数，不记文字（同 T-199）。
- 路数上限 `max_streams`（默认 2），满了 `voice.dictation.start` 回 `busy`，端上退回本机。解码在一把线程锁下串行（单线程模型够用，见下面实测），模型空闲 `idle_unload_s`（300 秒）后卸掉。一路 `idle_timeout_s`（30 秒）没收到音频就推 `voice.error{code:"timeout"}` 并让出路数，防端上断了没收尾一直占着。
- 总开关：`policies/voice.toml` 的 `[server] enabled`（可在 `<data_dir>/design/policies/voice.toml` 覆盖，按 mtime 热生效）；关掉后新的不收，进行中的在下一块音频处发 `voice.error` 停下，模型卸掉。`voice_input` 模块关着也一样不可用。hotcfg 总开关表合进来后再登记。
- 状态在 `hello_ok.voice.server`：`{available, reason, sample_rate_hz, max_streams, model}`，`reason` ∈ null / off / no_engine / no_model / engine_failed（模型加载失败一次就记着，换了模型再试），`model` 是 Core 自己那份模型的下载状态。

实测（11-12，备用服务器 AMD EPYC 9355，机器负载约 31，`num_threads=1`，CPU）：模型加载 1.18 秒，加载后进程常驻约 210 MB；55 秒音频全速解码 2.16 秒（RTF 0.039，约 25 倍实时）；按实时速度送一路平均占一个核的 4.1%，两路并发合计 8.1%。Mac 上同一句 `say` 音频识别一字不差。

### Android：选哪边（`voice/AsrRoute.kt`，纯逻辑）

识别方式（「语音输入」功能的详情页，组件 `ui/VoiceRecognitionMode.kt` 的 `VoiceRecognitionModeCard`，由设置 IA 的功能详情页按功能 id 接入；管理页只放开关和放主栏，不放这里。每台设备各自存）：

| 方式 | 规则 |
|---|---|
| 自动（默认） | 本机能用就用本机。改走服务器的情况：自带模型没下完、本机没有引擎、本机引擎启动失败过（`retry_local_after_s` 内不再试）、可用内存低于 `min_avail_mem_mb` 或系统报低内存、本机识别跟不上（每块处理耗时 / 音频时长持续 `slow_window_s` 秒超过 `slow_rtf`，判过后 `retry_local_after_s` 内走服务器）。服务器不可用就留在本机；两边都不行，点麦克风说两边各自的原因 |
| 只用这台手机 | 只用本机，录音不出手机；模型照旧点了才下 |
| 只用服务器 | 只用服务器；不用下模型，已下的可以在设置里删掉腾空间（设置卡提示）。服务器不可用时麦克风灰，点了说原因并提示可改成自动 |

- 只在开始听的那一刻选。开始就失败（本机引擎起不来；服务器忙、不可用、没连上）且还没认出字时，「自动」下换另一边接着听；认出字以后不换，中途断了已认出的字留在框里并说一句「服务器识别中断了」。
- 阈值随 `hello_ok.voice.client` 由 Core 下发（`policies/voice.toml [client]`），读不到用端上同值默认：`min_avail_mem_mb=400`、`slow_rtf=1.0`、`slow_window_s=3`、`retry_local_after_s=1800`、`model_auto_download="unmetered"`。
- 「自动」时自带模型在后台下（`model_auto_download`：unmetered 只在不计流量的网络、always、never），下好后本机接手；用户点过「暂停」就不自己再开。
- 走服务器时输入栏麦克风左边一个很轻的「服务器」（caption、三级文字色），读屏「这次由 Familiar 服务器识别」，不说引擎细节。
- Noise 通道的二进制帧（`FLAG_BINARY`）此前 Core 已支持，Android `NoiseWebSocket.send(bytes)` 补上。

测试：Core `tests/test_voice_server.py`（假引擎测协议、路数上限、热关、模块关、不落盘不记字、加载失败；`PAM_TEST_ASR_DIR` 指向真模型时用 `tests/data/voice/zh16k.wav` 跑真识别）；Android `AsrRouteTest`（三种方式、每种切换理由、阈值、跟不上判定、中途不换、后台下载条件）、`ServerDictationEngineTest`（假连接 + 假录音源，虚拟时钟）、`FrameCodecTest`（hello 的 server / client、voice.transcript / voice.error 帧）。

## 待办

- 升到 macOS 26 SDK 后，`Dictation.swift` 优先用 `SpeechAnalyzer` / `SpeechTranscriber`，覆盖更多语言。
- Core `hello_ok.voice.dictation`（voice-gate）只表示「Core 有没有配 ASR 后端」。web 和 Android 都已经不看它。
- 服务器识别：iPhone、web 还没接（Core 接口已通用）；真机上「自动」切换的体验（内存阈值、慢判定）要实测再调 policy。
- Android 中文：已接 sherpa-onnx 自带引擎。还差：模型清单随握手下发、Core 那份用到时才下（国内可达的镜像用 `PAM_ASR_MIRRORS` 换）；Redmi 国行真机实测（速度、准确率、探测不卡住）；没有标点（可再配 sherpa-onnx 标点模型）；下载行和设置卡的视觉验收。
