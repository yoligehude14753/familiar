# 大传输饿死心跳（手机每分钟重连）

## 现象与根因
手机和 Core 之间只有一条 Noise WebSocket，聊天、ping/pong、HTTP-in-Noise 隧道（上传 / 下载）全走它。
OkHttp 的发送队列是 FIFO，旧隧道一次往里塞最多 4 MB 上传数据，ping 和聊天只能排在后面。
公网路由上行 100–200 KB/s 时这是 20–40 s，而端上的判死条件是「首包 6 s + 探测 3 s」「ping 3–5 s 没回」，于是误判死路、换路、重连，重连后上传又重来，周而复始。
证据：备用服务器 上用限速 100 KB/s 的 TCP 代理复现（`UploadStarvationTest`）：旧代码上传期间 6 s 内 Core 收到 0 个 ping；修复后 4 个，相邻间隔 < 2 s。真机日志没有拿到，真机上是否就是这条路径是推断。

## 做法
1. 大块出站（隧道 BODY/END）进 Noise 层自己的队列，由泵线程按「自适应窗口」喂给 OkHttp：窗口 = 实测排空速率 × 0.4 s，夹在 32 KB–1 MB，起步 64 KB，分片 16 KB。控制帧（ping、聊天、RPC）直接进 OkHttp，前面最多排一个窗口。（`Noise.kt`）
2. 存活判据改成「有没有入站字节」：每收到一块入站数据（`onRx`）和每个隧道流帧都刷新 `lastPong` / `lastRxAt`；出站排空进度不算证据（内核发送缓冲让它不可靠）。忙时 pong 超时 60 s → 30 s。
3. 断线日志分层（`DropReport.kt`）：谁发起（本端 / 对端 / 网络 / 未知）、连了多久、最近入站字节距今、断线时有没有大传输（上传中、在途流数、上传排队、发送队列）、走的入口。
4. Web / Mac（共用页面）：`UploadPacer`（同一套窗口算法）替换 4 MB 高水位，`NoiseSocket.onrx` 接到存活检测。

## 已做（M54）：大文件在能直连时走独立 https 连接
文件达到 `client.toml [media] bulk_min_mb`（默认 8）且有直连入口时，上传 / 下载用独立的 HTTP 连接（请求头 `X-Pam-Bulk: 1`，拦截器 / Service Worker / `TunnelURLProtocol` 放行），完全不占聊天那条 Noise 连接。
- 入口按名册 `kind` 选：当前就在局域网 / tailnet 用它；否则 `kind=public` 的 https 入口；中继不转 HTTP，不算；不写死任何域名。令牌在 `Authorization` 头里，不进地址。
- 上传一律是续传会话（`POST /v1/uploads` → `PUT ?offset=`），整传 `POST /v1/files` 已删；下载一律带 `Range` + `If-Range`。
- 直连失败（超时 / TLS 立刻、其余连续两次）在同一个会话里换回隧道，偏移不归零（Android `BulkRoute.Failover`、web `BulkFailover`、macOS `BulkRoute.Failover`）。
- 隧道 RES 帧带 `length`（Core `tunnel.py` 去掉 `HOP` 里的 content-length），端上补成 `Content-Length`，隧道里的下载也有总数、进度可显示。
- 没有 https 入口时大文件仍走隧道（已知缺口，X41 补第二条连接）。

## 残留
Core→手机方向：每条流 1 MB 窗口的 DATA 仍可能挤在 Core 发出的控制帧前面，但手机把流帧也当作存活证据，不会误判死；响应延迟的上限尚未收敛。
