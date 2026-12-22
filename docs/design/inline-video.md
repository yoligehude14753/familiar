# 视频成果原地播放（inline-video）

> 起因：「打开视频播放应该是直接在同一个页面播放，并且把视频直接带过来，而不是还要点击、还要打开、还要下载，然后在一个新的页面里看」。
> 分支 `claude/inline-video`（基于集成线 `claude/next-merge-1113` @ c61543f73）。本页写现状、改法、各端差异、风险；实现与测试结果见文末「验收」。

## 1. 现状（已核实，代码位置）

| 场景 | 现在怎么样 | 代码 |
|---|---|---|
| 主动出口卡（`proactive_card`）里的视频，如「卡点成片 24 秒」 | 卡上只有文字三行 + 主按钮〔打开〕；点了 `openArtifact()` 切到产物预览页（`#a=<id>`），到那里才有 `<video>` | `web/src/components/ProactiveCard.tsx` → `DiscoveryWindow.openFirst` → `pages/ArtifactView.tsx MediaView` |
| 聊天里的视频文件卡（`file`，mp4） | 一张文件卡：灰块 + 播放图标（只是图标，不是播放器），点了进预览页；mp4、json、md、jpg、docx… 每个文件各一张卡，成片淹没在过程文件里 | `web/src/components/FileCard.tsx`（`g === 'video'` 那块 `.file-video`）、`pages/Chat.tsx piecesOf` |
| 预览页里的视频 | 原生 `<video controls preload="metadata" src=/v1/artifacts/{id}/file?inline=1>`，已按 f4b58bfd7 居中不出界 | `ArtifactView.tsx MediaView`、`styles.css .ap-media` |
| Android | 文件卡上方是 16:9 灰块 + 播放钮（`VideoPlaceholder`），点了进预览页，预览页用系统 `VideoView` 先整份下载到缓存再播 | `ui/FileCard.kt`、`ui/ArtifactPreview.kt`（MFR-02） |
| Mac / Windows 壳 | 内嵌同一份 web 前端（`macos/Sources/PamMac/WebView.swift`、`windows/`），没有自己的聊天渲染 | — |

**Core 的下载接口已经支持流式 Range，不需要改协议**：`GET /v1/artifacts/{id}/file[?inline=1]` 用 aiohttp `web.FileResponse`（`core/src/pam/entry/gateway.py` `_artifact_file`），自带 `Accept-Ranges: bytes`、`Range` → 206、`If-Range`、HEAD；`?inline=1` 给 `Content-Disposition: inline`。鉴权是 Bearer 头或 `?access_token=`（`<video src>` 带不了头，所以走查询参数，与预览页、音频条一致）。附件走 `/v1/files/{id}`，规则同。

## 2. 要达到的样子

1. **视频类成果在卡片 / 消息里原地播放**：出现视频产物时直接内嵌播放器——海报帧 + 播放键；点播放就在原位播，不换页、不先下载；边下边播（浏览器 / 系统播放器按 Range 取）。
2. **保持比例居中、不超出可视区**（同 f4b58bfd7 的预览居中修法）：竖屏 1080×1920 在聊天里高度封顶、宽度按比例算，水平居中；横屏撑满气泡宽度。
3. **一堆文件卡里突出成片**：同一条消息里有视频成片时，视频内嵌；其余文件卡（scan.json、plan、verify、署名、README、接触表 jpg、docx…）折叠成一行「过程文件 N 个」，点开才展开成原来的文件卡。
4. 用户可见文案遵守 `docs/design/glossary.md`；不加解释、不加隐私文案。

## 3. 改法

### 3.1 web（Mac 壳、Windows 壳同用）

新组件 `components/InlineVideo.tsx`（纯前端，不碰 Core）：

- 一个定高上限的舞台：`width = min(100%, H × 宽高比)`、`aspect-ratio` 同比例、`H = min(60vh, 460px)`、水平居中、黑底圆角。宽高比在 `loadedmetadata` 后取真实值，之前按 16:9 占位。
- `<video preload="metadata" playsInline src=…/file?inline=1&v=<mtime>#t=0.001>`：只取 moov / 首帧（Range 小段），显示首帧当海报；元素进入视口（IntersectionObserver，提前 300px）才设 src，所以长对话里不会一次性发一串请求。
- 播放键是真 `<button>`（`aria-label` 复用已有文案「播放 {0}」）；点了 `play()`，播放后换原生 `controls`（进度、全屏、音量都有）。同一时间只播一条（开始播另一条时暂停前一条，同音频条的做法）。
- 失败（解码不了 / 网络断）：舞台上一行「没播放出来 · 重试」+「下载」（复用已有文案），重试换 `&r=n` 重载。
- 只对浏览器 / WebView 能播的后缀内嵌：`mp4 m4v mov webm`。`mkv avi` 等维持原来的文件卡（点开进预览页 / 下载）。

接入点：

| 位置 | 改动 |
|---|---|
| `FileCard.tsx` `ArtifactFile` | 视频分组：把原来的灰块 + 播放图标换成 `InlineVideo`；下面的标题行与 ⋯ 菜单不变（⋯ 里仍有「预览」「下载」…） |
| `ProactiveCard.tsx` `ItemBody` | 条目的 `file` 是可内嵌视频、且主按钮是 `open`：卡上内嵌播放器，**不再出〔打开〕按钮**（播放器就是打开）；第一次点播放时在后台发一次 `proactive.card.act(open)` 记「已处理」（失败不挡播放，同原来 `openFirst` 的“早开后记”）；「不要」照旧 |
| `pages/Chat.tsx` `piecesOf` | 新增 `fold` 块：消息里有可内嵌视频时，其余 `file` 卡（含 viewer=image 的接触表 jpg）不再各占一张卡 / 并成图片网格，改收进一个「过程文件 N 个」行，插在最后一个视频后面；点开展开成原来的文件卡（仍能预览 / 下载 / 删除）。纯 `image` 卡（模型画的图）不折叠。选项卡始终在最底的规则不变 |
| `styles.css` | `.iv*`（播放器）、`.proc-fold*`（折叠行） |
| `i18n/en.ts` | 「过程文件 {0} 个」等英文 |

**折叠的判定是「消息里有视频」这一条，不去猜文件名**（scan.json / plan / verify / README…各 skill 命名不一，猜名字会漏）：有成片的那条消息里，除成片外的文件卡都算过程文件。已知取舍：同一条消息里既有成片又有一份用户真想要的 docx，它也会收进折叠行（一点即展开，不丢）。

### 3.2 Android（Compose，不是 WebView）

项目里没有 Media3 / ExoPlayer（`ArtifactPreview.kt` 头注释明确“不加 ExoPlayer，自定”），已有的播放组件是系统 `VideoView`（预览页）和 `MediaPlayer`（音频条，带 `Authorization` 头直接流式播，`FilePackages.kt AudioBar`）。沿用这两个，不引新依赖：

- 新 `ui/InlineVideo.kt`：`InlineVideo(info)`。海报帧用 `MediaMetadataRetriever.setDataSource(url, headers)` 在 IO 线程取首帧（只拉需要的字节，走 Range），取不到就留灰块；点播放键后在原位换成 `AndroidView { VideoView }`，`setVideoURI(uri, mapOf("Authorization" to "Bearer …"))`，系统播放器按 Range 流式播，不先整份下载；`MediaController` 给进度 / 暂停；同一时间只播一条。尺寸：`aspectRatio(真实比例)` + 高度上限 `min(屏高×0.6, 460dp)`，居中。
  - **实现时的调整（以此为准）**：系统 `VideoView` / `MediaPlayer.setDataSource(uri)` 的取流不经 `Graph.http`，绕过 Noise 隧道和只许局域网明文的拦截（只连着中继的手机会播不了）。所以改为 `net/OkHttpMediaSource`（`MediaDataSource`，每 2 MiB 一块用 Range 经 `Graph.http` 取，留最近 2 块，moov 在尾的 mp4 也能起播）+ `TextureView` + `MediaPlayer`，自带播放 / 暂停、进度条、时间；海报帧和真实比例用 `MediaMetadataRetriever.setDataSource(MediaDataSource)` 取（8 秒超时，取不到就黑底 + 播放键）。同时只播一个（`OneVideo`，音频条开播也会让视频收回海报）；卡片滑出组合即停。折叠规则在 `InlineVideoLogic`（Kotlin 单测 `InlineVideoLogicTest`），主动卡里 `ExitItemBody` 内嵌并在第一次播放时静默提交 `proactive.card.act`。

- `FileCard.kt`：视频分组的 `VideoPlaceholder` 换成 `InlineVideo`。
- `ProactiveDiscovery.kt` `ExitItemBody`：条目 `file` 是视频且主按钮是 `open` → 卡上内嵌播放器，不出〔打开〕，首次播放后台记「已处理」（同 web）。
- `ChatMessage.kt` `piecesOf`：同 web 的 `fold` 规则，新增 `Piece.Fold`，一行「过程文件 N 个」可展开。
- 文案进 `strings.xml`（中英）。

### 3.3 Mac / Windows

不改原生代码。Mac `WKWebView`、Windows 壳内嵌的是同一份 `web/dist`，只要 web 过了，两端行为一致；差异只在解码器——WKWebView 播 H.264 / HEVC，WebView2（Chromium）播 H.264、不保证 HEVC，播不了时走上面的「没播放出来 · 重试 / 下载」。Mac Swift 部分这次没有改动，`macos.yml` CI 照常编。

### 3.4 Core

不改接口。补一条回归测试固定“流式播放所依赖的契约”：`/v1/artifacts/{id}/file?inline=1` 对 mp4 支持 `Range: bytes=a-b` → 206 + `Content-Range`、`Accept-Ranges: bytes`，且 `Content-Disposition: inline`（`core/tests/test_file_cards.py` 里已有 Range 用例；若缺则补断言）。

## 4. 各端用户可见变化

| 端 | 之前 | 之后 |
|---|---|---|
| web / Mac / Windows 主动卡 | 文字 + 〔打开〕→ 换页看视频 | 文字 + 内嵌播放器（首帧 + 播放键），点播放原地播；没有〔打开〕 |
| web / Mac / Windows 聊天里的成片 | 一串文件卡，视频只是灰块图标，点开换页 | 成片内嵌播放器；其余文件收成「过程文件 N 个」，点开展开 |
| Android 主动卡 / 聊天 | 灰块 + 播放钮，点了进预览页（先下载缓存） | 首帧海报，点播放原位流式播；过程文件折叠 |
| 预览页 | 不变（⋯ → 预览、点标题仍可进，用于大屏看 / 下载 / 历史版本） | 不变 |

## 5. 风险与处理

| 风险 | 处理 |
|---|---|
| 长对话里很多视频卡同时取元数据，浪费流量 | 进入视口才设 `src`；`preload="metadata"` 只发 Range 小段；同一时间只播一条 |
| mp4 的 moov 在文件尾（没做 faststart）：首帧 / 起播要先 Range 取文件尾 | Range 已支持，多一次 206；Core 剪辑产出走 ffmpeg 的话建议带 `-movflags +faststart`（Core 侧产出方的事，不在本次范围，记在未验证项） |
| 宽高比未知时先 16:9 占位，加载后重排（竖屏会变高） | 只在 `loadedmetadata`（首批 Range 回来）后发生一次；与 `ImageCell` 同策略；聊天已有按底部锚定的处理 |
| 令牌在 `<video src>` 查询参数里 | 与预览页、音频条、图片同一做法（`?access_token=`，只经 Core 自己的地址）；不新增暴露面 |
| 浏览器 / 系统解不了编码（HEVC 等） | 失败态「没播放出来 · 重试」+「下载」，不空白、不卡死 |
| 折叠误伤用户想要的非视频文件 | 只在“消息里有视频”时折叠，点开即展开，文件卡原样（可预览 / 下载 / 删除）；不按文件名猜 |
| 隐藏〔打开〕后「已处理」状态怎么来 | 首次播放后台发原来的 act；没播过的卡仍是 new，可「不要」 |
| Android `MediaMetadataRetriever` 取首帧对远程 URL 偶发失败 / 慢 | 失败留灰块 + 播放键，不影响播放；超时 8 秒放弃 |
| Mac Swift 本机无法完整编译 | 这次不碰 Swift；web 产物经 `build_app.sh` 进壳，靠 CI `macos` job |

## 6. 不在范围

不做：Core 生成海报 / 转码、倍速 / 画中画等播放器功能、DiscoveryWindow（目标页「主动发现」三栏）里的内嵌（那里是列表行，点开进预览页保持不变）、音频改动。

## 7. 验收（完成条件）

- 真浏览器（备用服务器，Chromium + H.264 竖屏 1080×1920 24 秒）：主动卡内出现 `<video>`；点播放后 `currentTime` 前进；`location.hash` 没变（没换页）；网络上 `/file` 的请求是 `Range` → **206**，没有 200 整文件先下完；视频在 1024×680 / 390×844 下完整落在可视区内且居中；聊天里一串文件卡时视频内嵌、过程文件折叠行可展开。
- web 单测：折叠分组逻辑、可内嵌判定；`i18nCoverage` 通过；`build:zh` / `build:en` 通过。
- Core：`remote_test.sh core` 通过（含 Range 用例）。
- Android：`daheng_android.sh` 编译两渠道 + cn 单测通过。
- 未验证：Android 真机、Mac 壳真机。

## 8. 实测结果（备用服务器，2026-11-16）

- web：`remote_test.sh core web`（test_file_cards / glossary pytest、web 单测含 `inlineVideo` / `i18nCoverage`、`build:zh` / `build:en`）全过。
- 真浏览器（`e2e/proactive/inline_video_browser.py`，H.264 竖屏 1080x1920 视频，三个视口 1200x800 / 1024x680 / 390x844）：36/36。卡内出现 `<video>` + 播放键、没有〔打开〕；点播放 currentTime 前进，URL 不变、没开新页、没有下载；视频请求全是 Range → 206（首个 `bytes=0-` → `bytes 0-N/N`）；重进页面卡仍是播放器；聊天成片内嵌 + 「过程文件 7 个」，展开 8 张文件卡、收起回 1 张；对照消息（只有文档、横屏 webm）行为对。截图：`web/screenshots/inline-video/{before,after}`（before 是同一脚本跑在改前构建上，只截图）。
- Android：`daheng_android.sh`（cn+global Kotlin 编译 + cn 单测 1478 项）全过。`PayCardContractTest` 曾因同步范围没带 `proto/fixtures` 读不到契约夹具而失败（集成线基线 e72e48527 同样失败），补上 `SYNC_PATHS` 后通过，与本改动无关。
- 未验证：Android 真机（TextureView + MediaPlayer 的实际起播、Noise 隧道下的 Range 取流）、Mac 壳（Swift 靠 CI；前端同一份 web）、Windows 真壳（WebView2 对 HEVC）。
