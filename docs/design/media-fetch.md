# 产物下载：断点续传 + 视频后台预取（media-fetch）

起因（2026-11-16，测试手机 Pro 录屏，office Wi-Fi，Familiar 0.3.9.81）：点主动卡上的〔打开〕看视频，24 s / 33.9 MB 的先显示「正在下载」约 50 s 才播，
15 s / 20.7 MB 的先「没加载出来 · 重试」、再「正在下载 0%」，用户放弃，备用服务器 要到 16:14:53 才把整份 20.7 MB 发完。服务端文件和 Range 都没问题（curl 206）。

## 1. 原因（证据与置信度）

| 现象 | 原因 | 置信度 |
|---|---|---|
| 下载慢 | 手机走 `route=public`（edge / cloudflare + noise）。`FileTransfer` 的 bulk 地址（`AuthApi.bulkBases`，Cloudflare 优先）会被 `Tunnel.interceptor` 拦下——它拦所有已知 Core 主机——所以大文件和聊天共用同一条 Noise WebSocket 和同一条线路。公网线路实测 0.2–0.7 MB/s。 | 高（备用服务器 隧道日志 + 两个文件的耗时） |
| 「没加载出来」 | 预览页 `artifacts.get` RPC 恰好撞上重连窗口失败 → `PState.Error`，要用户自己点重试；另外 `withFile` 没 join，预取（若有）会被当成连点忽略。 | 中（应用日志已轮转，没能直接看到那一次失败；与重连时间对得上） |
| 下载「从 0% 再来」 | 旧 `download()` 最多 4 次、不退避、每次不管有没有进展都扣一次，每次从头；隧道一断，在途的流全部 RESET。 | 高（读代码 + 两次都是整份 200，Range 从未用上） |
| 每分钟重连 | 判断依据：手机自己的大上传（`ingest/media` 约 9.6 MB PCM，走同一条 Noise WS）把 ping/pong 挤住，加上慢线路上 `firstReplyWatch` / `abandonDeadPath` 的阈值，触发「判死 → 换路 → 重连」约 12 s 一轮；活动停了之后稳定 35 分钟。 | 中（相关性强，端上应用日志不可读，没抓到直接触发点） |

`claude/conn-parallel-handshake` 已在手机这个版本里（只改握手 / 入口竞速），对这个问题没有帮助。

## 2. 断点续传（`net/ResumableDownload.kt`，`FileTransfer.download()` 用它）

- 已下的字节在 `<文件>.part`，旁边 `.part.v` 记服务端给的校验值（Last-Modified 优先：aiohttp 的 `If-Range` 只认 HTTP 日期，ETag 形式的会被当成没带）。接着下带 `Range: bytes=<已有>-` + `If-Range`。
- 回 200（服务端不认 Range、或文件变了）→ 丢掉 `.part` 从头写；回 206 → 追加；416 → `.part` 已满就收尾，否则丢掉重下。
- 一次尝试只要多收了字节就算有进展，失败计数清零；没进展才计数、指数退避（0.5 s 起封顶 8 s），连续 6 次没进展或总共 30 分钟才放弃。每次尝试换一条路由（`bases[i % n]`）。
- 隧道回应不带 `Content-Length`（`tunnel.py` 的 HOP 头被剥掉），所以「该有多少」取 `Content-Range` 总数，没有就取卡片 `size`：少了是「断了」（接着下），多了或对不上才是「大小不对」（丢掉 `.part`，外层从头来一次，再不对报 `Size`）。
- 状态：`FileTransfer.Progress.Running(percent, done, total, retrying)`，`retrying=true` 表示上一段断了、正在接着下，不是失败。

## 3. 后台预取（`net/MediaPrefetch.kt`）

- 触发：`delta.presentation`（file / proactive_card / proactive_work 里的 file），`bot_message` 后补扫最近 6 条，卡片画出来时再补一次（`MediaPrefetchLine`）。
- 条件：视频、有 size 且 ≤ 上限（默认 200 MB）、Wi-Fi 且不计流量、Core 没关、没缓存。一次一个；有用户自己的下载在跑、隧道在上传、没连着都先等（最多 10 分钟）。
- 预取失败静默（不进 `Failed` 状态，卡上没有红字）。用户点开时 `FileTransfer.fetch` 把这次请求并进正在跑的预取（`prefetching` 集合 → `promote`），预览页看到的是同一个进度。
- 热配置（`policies/client.toml [media]`，不是环境变量，所以不进 `config_table`）：`prefetch_max_mb`（0 = 端上默认 200）、`prefetch_off`（true = 不预取，点开才下，下载仍续传）。

## 4. 预览页失败 → 自动续传

- `MediaView`：下载失败后，网络 / 令牌类连着时 2 s 后自动再来（不限次数，续传不重下），大小不对 / 其他最多自动 3 次，之后才出「重试」。页面上写「重新连接，接着下载 NN%」，进度条从 `.part` 已有的字节起画。
- `ArtifactPreview` 的 `artifacts.get` 失败（`PState.Error`）自己再取 3 次（1.5 / 3 / 4.5 s），再不行才出「重试」。
- `withFile(quiet = true)` 用 `join = true`：页面重建 / 预取在下同一个文件时，等同一次下载的结果。

## 5. 给 `claude/inline-video`（0d049922f，worker c0d67f2f）的接口

没有改 `InlineVideo.kt` / `OkHttpMediaSource.kt`。接法：

1. 起播前问 `FileTransfer.cached(app, info)`：有就 `MediaPlayer.setDataSource(file.path)`，不走网络（预取命中时秒开）。
2. 没缓存且预取正在跑（`FileTransfer.isRunning(id)`）：别再开第二条下载拉同一份，先展示预取进度（`FileTransfer.state[id]`），下完后按 1 播；想边下边播就走 `OkHttpMediaSource`。
3. `OkHttpMediaSource` 的 Range 分块失败时，用 `ResumableDownload` 的同一套规则：连续无进展才放弃、有进展不扣次数、`If-Range` 防拼错。
4. 内联播放前不需要自己 offer 预取；卡片画出来时 `MediaPrefetchLine` 已经补过。

## 6. 没做的 / 需要真机验证

- 大文件（≥ `bulk_min_mb`，默认 8 MB）有 https / 局域网入口时已走独立 HTTP 直连（`X-Pam-Bulk: 1`，`BulkRoute`，见 `ws-starvation.md`「已做（M54）」），不占聊天 WS，直连失败同会话换回隧道、偏移保留；没有 https 入口时仍走隧道，等 X41 第二条连接。
- 重连的直接触发点要在手机上抓一次应用日志（`AppLog` 在内部存储，非 debuggable 取不到）才能定论；本次只做了 备用服务器 日志 + 代码 + logcat 的判断。
- 真机验证项：Wi-Fi 下收到视频卡后预取、点开秒开；模拟断网（关 Wi-Fi 几秒）后预览页接着下；流量下不预取。
