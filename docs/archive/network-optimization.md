> 已过期，按 2026-11-18 时的目录结构写成；这是 2026-10-28 的测量记录，仅供查历史，现行选路、超时、退避、保活见 [network-policy.md](../network-policy.md)。

# 网络与互联优化（端 ↔ Core ↔ 模型）

> 这是 2026-10-28 的测量记录。现行的选路、超时、退避、保活和监控以 [network-policy.md](../network-policy.md) 为准，本文参数如有出入按那份。

2026-10-28。每条按「瓶颈 → 测量 → 改法 → 结果」写。数据来自 `core/scripts/bench_net.py`，原始结果在 `docs/bench/net-*.json`。

## 0. 参考材料与思路

本机找到的材料：Qoder 任务 `~/Documents/Qoder/2026-10-28/79060180/accel-nic/xfer/`（`xferd.py`、`protocol.py`、`mdns.py`），这是「加速网卡」方案里盒子端的传输守护进程，用的都是公开技术。WorkBuddy 会话「逆向 Instant 360 传输提速原理」在本机没找到：`mdfind`、`~/WorkBuddy*`、`~/.workbuddy-ai/projects` 里只有一份 2026-10-16 的会话提到 Insta360，内容是宣传片调研，与传输无关。`bench`、`probe`、`demo`、`deploy` 四个目录都是空的，所以没有现成测量数据可以引用。

`xferd.py` 文件头列的几条原则里，有四条能搬到 Muse 上，都是公开、成熟的做法，不涉及逆向：

| accel-nic 原则 | 在 Muse 上的对应 |
|---|---|
| proxy-first：先给缩略图 / 代理文件，用户 1 s 内能看到东西，原片按需再拉 | 长任务先推阶段进度 `job.progress`，不让用户对着转圈；动态页预取 |
| resumable：8 MiB 分块 + 校验，断线只丢一块 | 本来就有 `last_seq` 续推，这次把「发现断线」和「重连」的等待压到秒级 |
| parallel：开 N 条独立 TCP 流 | 模型链路走多路径：同一模型的隧道和直连并发探测，选通的、快的那条，坏路秒切 |
| observable：`/api/stats` 报每条流的速率，分清瓶颈在无线还是在代码 | `bench_net.py`：每项改动都用前后数据说明 |

没有采用的：FEC、自研拥塞控制、QUIC。链路两头都是 TCP（WS / SSH），Python 侧没有成熟可用的 QUIC 栈。回复流的载荷每轮只有几 KB，瓶颈不在带宽。

## 1. 测量方法

`bench_net.py` 只用本机回环，不改系统网络，不碰 Clash、Tailscale、SSH 隧道。拓扑如下：

```
bench 客户端 ──[损伤中继：附加 RTT / 丢包 / 断开 / 黑洞]──▶ 进程内 Core（真网关 + 真 LLMClient）──[模型链路中继 RTT 20 ms]──▶ 假模型（OpenAI 兼容 SSE）
```

- 假模型：prefill 300 ms，每 token 15 ms（约 66 tok/s），每轮 300 token。每个 token 2 个汉字，按收到的文本长度可以反推 token 序号，再用模型端记录的发出时刻算每 token 推送延迟。
- 损伤中继：Python asyncio TCP 中继。每段（1400 B）按丢包率决定是否「重传」，重传的段要等一个 RTO（max(200 ms, 1.5×RTT+50 ms)）才送达，而且会阻塞后面的数据，模拟 TCP 队头阻塞。建连多算一个 RTT。kill = 两头 RST；blackhole = 已有连接的数据静默丢弃、连接不断，新连接正常，模拟 Wi-Fi→4G 切换后旧路径的状态。
- 客户端协商 permessage-deflate，和浏览器、OkHttp 的默认行为一致。字节数在中继上计，是压缩后的线上字节。
- 「前」的客户端重连策略照三端旧代码模拟（`POLICIES`）：web 每 10 s 发 ping、不检查 pong，断后 1 s 起退避；Android 30 s ping、15 s 无 pong 判死，1 s 起退避。「后」= 三端改后的统一策略。
- 每个条件跑 3 轮取中位数。机器上同时有其他会话在跑，负载 11–17，单次结果有几百 ms 的抖动，所以「回复流」表用 3 次独立运行的平均值（前：`net-baseline` + `net-coalesce0-rerun1/2`，后：`net-after` + `net-after-rerun1/2`）。

复现命令：`cd core && uv run --with msgpack --with cbor2 python scripts/bench_net.py --label <名字> [--coalesce-ms 0] [--only turns,fault,model,multipath]`。

## 2. 端 ↔ Core 传输

### 2.1 编码：保持 JSON + permessage-deflate，不换 msgpack / CBOR

- 瓶颈判断：一开始怀疑 JSON 文本帧太胖。实测发现 Core（aiohttp `compress=True`）和浏览器、OkHttp 早就协商了 deflate，线上已经是压缩过的。
- 测量（同一轮回复的全部事件帧，单位字节）：

| 帧 | 帧数 | JSON | JSON+deflate（线上实际） | msgpack | msgpack+deflate |
|---|---|---|---|---|---|
| 改前（逐 token） | 304 | 52421 | 5084 | 37800 | 4189 |
| 改后（40 ms 合并） | 132 | 24041 | 3083 | 17677 | 2653 |

- 结论：换成 msgpack 再压缩，每轮只省约 430–900 B（14–18%），JSON 解码每帧 1–4 µs，也不是瓶颈。代价是三端都要引入二进制编解码，抓包和调试也变难。不换编码。Core 侧把 `compress=True` 写明，`tests/test_net.py::test_ws_negotiates_deflate` 覆盖。真正有效的是减少帧数（2.2）。

### 2.2 delta 合并（`core/src/pam/base/stream.py`）

- 瓶颈：每个模型 chunk 都发一次 `delta.text_append`，每次要写一行 SQLite events 表、唤醒一次 pump、发一个 WS 帧。300 token 的回复就是 304 帧、304 行。手机端每帧都要唤醒一次 JS / Compose 重组。
- 改法：`DeltaCoalescer` 在前沿立即推：距上次推送超过窗口，就马上推出去，所以首块和慢速输出不加延迟。其余在后沿定时推：窗口到期或攒满 512 字就推。模型调用结束、出现伪工具调用、取消 / 出错时都先 flush，保证顺序和完整。窗口由 `[net] delta_coalesce_ms` 配置，默认 40，设 0 回到旧行为。
- 结果（3 次平均，前 → 后）：

| 附加 RTT / 丢包 | TTFT (ms) | 每 token 推送延迟 p50 (ms) | p95 (ms) | 整轮 (ms) | WS 帧/轮 | 线上下行字节/轮 | events 写入行/轮 | 文本完整 |
|---|---|---|---|---|---|---|---|---|
| 0 ms / 0% | 353 → 348 | 12 → 34 | 14 → 55 | 5031 → 5253 | 304 → 125 | 6215 → 3041 | 304 → 125 | 是 |
| 100 ms / 0% | 446 → 437 | 62 → 83 | 64 → 102 | 5101 → 5149 | 304 → 122 | 6259 → 3004 | 304 → 122 | 是 |
| 0 ms / 2% | 344 → 336 | 12 → 37 | 173 → 144 | 5019 → 5188 | 304 → 123 | 6226 → 3107 | 304 → 123 | 是 |
| 100 ms / 2% | 454 → 446 | 62 → 88 | 221 → 168 | 5147 → 5520 | 304 → 126 | 6261 → 3112 | 304 → 126 | 是 |

- 帧数、events 写入、线上字节都降约 50–60%。TTFT 不变，因为首块立即推。
- 代价：每 token 推送延迟 p50 多约 22–26 ms，大约是半个窗口。逐字显示时人眼分辨不出 25 帧/s 和 66 帧/s 的差别。
- 2% 丢包下 p95 低了 29–53 ms：帧少了，被一次重传拖住的 token 也少。
- 整轮耗时：在 3 次之间的抖动范围内。单次 0 ms / 0% 的整轮分别是前 4966–5074 ms、后 5007–5639 ms，有重叠。最后一个 token 最多晚一个窗口，即 40 ms。
- 窗口取值的对比（0 / 0%，单次）：0 ms 是 304 帧、p50 12 ms；25 ms 是 189 帧、p50 25 ms；40 ms 是 130 帧、p50 36 ms。采用 40 ms，以更多的帧数节省换十几毫秒的延迟。

### 2.3 心跳与断线检测

- 瓶颈：web 每 10 s 发 ping，但从不检查 pong。手机从 Wi-Fi 切到 4G 后，旧 socket 在本端看来还是好的，于是一直等，回复卡死。Android 是 30 s ping + 15 s 超时，最坏 45 s 才发现。Core 侧没有协议层心跳，半开连接一直占着节点通道。
- 改法（三端同一套参数，web `web/src/lib/net.ts`，Android `CoreClient.kt`，macOS `CoreClient.swift`）：
  - 任何入站帧都算存活。
  - 空闲每 25 s 发一次 ping，3 s 内没有任何入站帧就判死，直接断开（不等关闭握手）。
  - 回复进行中（`chat.stream` 已发、还没收到该会话的 `turn_done`），2 s 没收到帧就补发一次 ping。
  - 网络变化、回到前台时立即探一次：web 监听 `online` / `visibilitychange`；Android 在 `onStart` 调 `probeNow()`，默认网络换了直接 `forceReconnect()`；macOS 用 `NWPathMonitor` 和唤醒通知。
  - Core：aiohttp `heartbeat=20`（`[net] ws_heartbeat_s`），半开连接最多约 30 s 被关掉，节点通道随之释放。
  - 2026-11-11 修订（手机老断线，`core/src/pam/mesh/ws_liveness.py`、Android `net/Liveness.kt`、web `lib/net.ts`、macOS `EntryHealth.swift`）：
    - 3 s 等回音太紧：公网入口一次握手 2–4 s，回音晚 3 s 很常见，没坏的连接被端自己掐断，再连回要几秒到几十秒。现在空闲心跳等 10 s、急探 5 s、慢链路按回音时延放宽到 15 s。
    - 进程 / 页面被系统挂起（HyperOS 退后台 3 秒冻结进程、Mac 合盖、主线程被大命令占住）：端上按「计时的一拍晚到 1.5 s 以上」识别，挂起的那段不算没回音；Core 对 android / ios / macos 收不到 PONG 时不关连接、记成睡眠（当离线看），醒了同一条连接接着用，最长留 `ws_sleep_max_s`（1800 s）。Core 不再用 aiohttp 的 heartbeat（它等回音固定是间隔的一半，且只会关连接）。
    - 连上之后断的第一次重连直接连回原入口，不先探名册（省一个来回）。
  - 2026-11-12 修订（一台很忙的 Mac 一天被判睡几十次，`docs/design/presence.md`）：Core 判「没响应」的门槛按平台取、可热改（`policies/presence.toml`）：Mac 连着 3 次没回音才算，在途命令留着等结果；手机照旧 1 次。没响应的设备连接还在，要用它时先补发一次 PING 等回音，有回音照常发命令，没回音照实说「没响应」，和真断开的「不在线」分开。
    - 界面：断开 5 s 内不显示连接条（原 3 s）；30 s 或连续 5 次失败才说「暂时连不上」（原 15 s / 3 次）；「等了多久」在回前台 / 网络恢复 / 点重试时重新起算。启动时从没连上过的整页状态不变（15 s / 3 次）。
- 结果（回复进行中注入故障，100 ms / 2%）：

| 故障 | 前：web | 前：Android | 后（三端） |
|---|---|---|---|
| 黑洞（切网后旧路径），判死 | >60 s 未检出，回复一直卡住 | 43.1 s | 5.1 s |
| 黑洞，用户看到的停顿（故障前最后一个字 → 恢复后第一个字） | 未恢复 | 44.5 s | 5.4 s |
| 黑洞，恢复后文本完整、无重复 | 否 | 是 | 是 |

  Android 改后在系统报告默认网络变化时直接重连，不等探测，停顿约等于一次重连的时间（见 2.4，约 0.3 s）。bench 测的 5.4 s 是系统没报网络变化时的兜底。Android 单测 `stalledTurnProbesAndReconnectsFast`、`forceReconnectResumesFromLastSeq` 覆盖这两条路径。

### 2.4 断线后续推（last_seq）与重连节奏

- 瓶颈：续推本身是对的，Core 从 events 表按 `last_seq` 补推，旧 e2e 第 7 条已验证。问题在每次闪断都至少停 1 s：三端退避都从 1 s 起步。
- 改法：断开后第一次立即重连，之后 0.5、1、2、4、8、15 s（Android `Backoff` 默认改成 0 → 500 ms → ×2 → 15 s，web `net.ts` 的 `backoffMs`，macOS `AppState`）。
- 结果（回复进行中两头 RST）：

| 条件 | 前：重新 hello_ok | 前：用户看到的停顿 | 后：重新 hello_ok | 后：停顿 | 文本完整 |
|---|---|---|---|---|---|
| 0 ms / 0% | 1.01 s | 1.01–1.02 s | 0.01 s | 0.06 s | 是 |
| 100 ms / 2% | 1.31–1.41 s | 1.33–1.41 s | 0.31 s | 0.33 s | 是 |

改后剩下的 0.31 s 是新建连接的 TCP + WS 升级 + hello 往返，在 100 ms RTT 下就是三个 RTT。

### 2.5 HTTP/2 SSE 回退通道：没做

当前所有端都在 tailnet / LAN 内直连 Core，没有遇到过 WS 被阻断的环境。aiohttp 也不支持 HTTP/2，要做就得在 Core 前面再加一个 HTTP/2 代理。等真遇到 WS 被拦的网络（比如公司代理）再加，届时可以复用同一套 `events` 表和 `last_seq`，做成 `GET /v1/events?last_seq=` 的 SSE 端点。

## 3. 回复体验

### 3.1 模型首块尽快转发

- 检查结果：`LLMClient._once` 用 `aiter_lines()`，按到达的网络块切行，每行立即解析、回调，没有缓冲。`DeltaCoalescer` 的首块立即推。所以 TTFT 等于 prefill 加链路 RTT。bench 中 0 ms 条件下 TTFT 约 350 ms，其中假模型 prefill 300 ms、模型链路 20 ms、建连约 20 ms。
- 会造成首块延迟的只剩一处，是旧有的 `MetaFilter`：回复以英文开头时，它要攒到能判断这句是不是元叙述才放行。中文回复不受影响。这次没动它。

### 3.2 长任务分阶段进度 `job.progress`

- 瓶颈：Feed 生成约 72 s、点子约 55 s（实测数据由用户提供），端上只显示「生成中…」转圈。用户分不清是在干活还是卡住了。
- 改法：
  - Core（`core/src/pam/jobs/progress.py`）：feed / ideas 管线（`pipeline.Workflow`）在开始、每个模型步骤开始前、每步完成、结束或失败时各发一条 `job.progress`。payload 是 `{job_id, workflow, stage, label, done, total, eta_ms, status}`。浏览器 agent 每一步发一条（total = 步数上限）。总步数和预计剩余按该 workflow 最近 5 次成功运行的中位数估算，没有历史时按已完成步的平均耗时外推。
  - 每小时跑的 memory、proactive 等后台管线不发，免得刷屏。
  - 管线抛异常时由 `fail_running()` 收尾，发 failed，端上会收起进度条。
  - 端上：web `components/JobProgress.tsx`（动态页横幅、点子页顶部），Android `ui/JobProgressRow.kt`（动态页、点子页）。显示「撰写 · 4/7 · 约 30 秒」加进度条。定时生成也会显示。阶段名由 Core 按语言下发，其余文案先用中文，标了 TODO i18n，没碰字符串资源。macOS 走 web 层。
- 结果：从点下刷新到看到第一条阶段信息，原来要等整个生成结束（约 72 s），现在只需一次事件推送，即 `Workflow` 构造时发出的 `start`。`tests/test_net.py::test_feed_job_progress_stages` 验证了阶段顺序、done 单调不减、第二次运行有 `eta_ms`；`test_ideas_job_progress_failed` 验证失败收尾。
- 真实 72 s 的耗时分布没测：本机 `~/.pam` 没有 feed / ideas 的成功运行记录，heyi 上的 Core 在沙箱里连不上。

### 3.3 预测性预取

- web：`lib/jobs.ts` 在连上、feed 出新一期（`edition_created`）时后台拉 `feed.list` 放进缓存。`useQuery` 改成先显示缓存再刷新（stale-while-revalidate），切页回来也不再闪骨架屏。
- Android：`net/Jobs.kt` 在连上、新一期、回到前台（`MainActivity.onStart`）时预取。`FeedScreen` 先用缓存。
- 没测打开动态页的首屏时间。预取后首屏不需要网络往返，省掉的是一次 `feed.list` 的 RTT 加 Core 查询时间。

### 3.4 乐观 UI（只检查，没改）

- web `lib/chat.ts`：发送后本地消息立即显示。失败时标 `error`，保留原文可重试，不删除。一键选项失败时回滚选中态和本地消息。
- Android `ChatViewModel`：本地消息立即显示，失败时标 `failed` 可重试。
- macOS 走 web 层，和 web 一样。
- 三端都已到位。

## 4. 互联：Core → 模型

### 4.1 HTTP 连接复用（`core/src/pam/model/llm.py`）

- 瓶颈：每次调模型都新建一个 `httpx.AsyncClient`，用完就关，每次都要重新建立 TCP 和 SSH channel。改成共享连接池以后，bench 仍然 10 次调用建了 10 个连接。查下来是 SSE 读到 `[DONE]` 就 `break`，chunked 结尾没读完，httpx 只能把连接关掉。
- 改法：按事件循环共享一个连接池（keep-alive 60 s，最多保留 8 条空闲连接）。读到 `[DONE]` 后把剩余的 chunked 结尾读完（最多等 2 s）再退出。
- 结果（模型链路 RTT 40 ms，连续 10 次短调用，就是 agent 工具循环那种一步一调的模式）：新建 TCP 连接 10 → 1；平均每次调用 174 → 121 ms，每次省掉约一个 RTT 的建连时间。走 SSH 隧道时，新建 channel 还要再多一个往返，省得更多。

### 4.2 多路径：并发探测 + 坏路秒切

- 瓶颈：默认配置里，同一个 Qwen 有两条路：隧道 `127.0.0.1:18792` 和 model-relay `18790`。隧道端口还在、但 heyi 上游断了的时候（SSH「Connection closed」），请求会被 accept 后立刻断开（`RemoteProtocolError`）。旧代码把这当成可重试错误，在坏路上按 1 s、2 s 退避重试 3 次，才轮到下一条路。上游卡住不回的情况更糟，每次要等 `read_timeout`。
- 改法：
  - 同一模型有 ≥2 个 provider 时，并发探测各自的 `GET /models`（超时 `probe_timeout_s` = 2 s），按延迟以 50 ms 为一档排序，档内保持配置顺序，避免几毫秒的抖动导致来回换路。探测不通的进冷却。结果有效期 `probe_ttl_s` = 30 s，过期后在后台刷新，不挡请求。
  - chat 请求遇到路径级故障（`TransportError` / 超时）且还有别的路时：断开类错误立即重试一次（可能只是连接池里的旧连接被对端关了），再失败就冷却 60 s 并切路；超时类直接切。
  - 只有一条路时保留原来的退避重试。
- 结果（两条路，坏路在前，bench 里 `read_timeout` 设 10 s）：

| 坏路类型 | 前：第 1 次调用 | 前：第 2 次 | 后：第 1 次 | 后：第 2 次 |
|---|---|---|---|---|
| 端口在、上游断开（reset） | 4050 ms | 3853 ms | 91 ms | 77 ms |
| 上游不回（hang） | 34179 ms | 34901 ms | 2090 ms（等一次探测超时） | 76 ms |

  旧代码的第 2 次和第 1 次一样慢，因为 `RemoteProtocolError` 不会触发冷却。线上的 `read_timeout` 是 120 s，hang 的旧耗时会是约 6 分钟。

### 4.3 Mac→heyi 隧道保活与自动重连

- 瓶颈：现有 LaunchAgent `uk.yoliyoli.strata-heyi-tunnel` 是 `ServerAliveInterval=30`、`CountMax=3`，链路断了要 90 s 才发现，之后靠 launchd 拉起。按约束不改它。
- 改法：新增 `ops/heyi_model_tunnel.sh`，生成独立单元 `uk.yoliyoli.pam-model-tunnel`，监听 `127.0.0.1:18794`（18793 已被本机另一条隧道占用） → heyi `127.0.0.1:18099`。参数是 `ServerAliveInterval=5`、`CountMax=3`（15 s 判死），加 `TCPKeepAlive`、`ExitOnForwardFailure`，外层 `while` 循环让 ssh 退出后 1 s 重连，launchd 的 `KeepAlive` 兜底这个循环本身。脚本默认只打印，`--apply` 才安装，`--uninstall` 卸载。装好后在 Core 的 `config.toml` 里给同一个模型加第二个 provider（脚本会打印配置片段），4.2 的多路径就会在 18792 / 18794 / relay 之间选通的那条。
- 状态：没安装、没实测。沙箱里 ssh 被拒，这一步要在终端面板里运行。

## 5. 没做 / 没测

- HTTP/2 SSE 回退（2.5）。
- 真实链路（手机 4G → tailnet → heyi）上的前后对比。本文所有数字都来自本机损伤中继。
- macOS 原生层的 `URLSessionWebSocketTask` 不支持 permessage-deflate。不过原生层只走节点命令和通知，聊天走 WKWebView 自己的 WS，有压缩。
- `MetaFilter` 对英文开头回复的首块缓冲（3.1）。
