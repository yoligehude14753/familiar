# WS 1006 同时断开的排查报告

排查日期 2026-11-06。对象：`e2e/REPORT.md`「线上 heyi（2026-10-29）」观察 1——第一次全量 e2e 在第 3 条 `ideas.updated` 之后，两条 WS 同时以 1006 断开（客户端无 close 帧、`Cannot write to closing transport`），当时结论「原因未查明：heyi 的 pam-core 没有日志落盘」。本次只读排查：读代码、读 heyi 的 `~/.pam/logs/core.log`（PR #396 之后才有，覆盖 2026-11-01 09:26 起）、本机用 `core/scripts/ws_broadcast_stress.py` 复现。没有改 gateway 代码，没有碰线上服务。

## 1. 结论先行

| 排序 | 根因候选 | 证据强弱 | 一句话 |
|---|---|---|---|
| 1 | **Core 进程被重启（部署 / `systemctl restart`）**，aiohttp 关停期间丢弃所有入站字节，心跳 10 s 内收不到 pong，把每条 WS 都以 1006 关掉，不发 close 帧 | 机制：强（本机复现 4/4 轮、heyi 日志每次重启前都是同样签名）；10-29 当晚确有重启：中等（当晚 17:38–19:44 合了 v0.1.0 发版与 `claude/deploy-single-heyi` 等 14 个 PR，部署脚本就是 `systemctl --user restart pam-core`；但 10-29 没有服务端日志，拿不到进程启动时间） | REPORT 用「epoch 没变」推出「没重启」不成立：`core.epoch` 是落在 SQLite 的 kv（`app.py:186`），重启不变 |
| 2 | **事件循环被同步工作卡住 ≥ 10 s**，且卡住点恰在心跳 ping 发出之后：pong 到了内核缓冲但循环没机会读，`_pong_not_received` 定时器先触发，所有「ping 在飞」的空闲连接一起 1006 | 机制：强（本机 SIGSTOP 复现）；线上发生概率：弱（要求卡顿从 ping 发出后 RTT 级窗口内开始；10-29 事后探测循环延迟最大 1.4 s；heyi 日志里非重启、跨设备的 No PONG 突发没有找到） | 代码里确有同步阻塞点（`workspace.commit` 的 `git add -A` / `git commit` 走 `subprocess.run`、产物 `read_bytes`、`site_zip`），但 heyi 上实测 `git status` 0.00 s |
| 3 | 客户端侧（跑 e2e 的 Mac 网络抖动 / 两条连接同进程同链路） | 弱 | heyi 日志里非重启的多条同时 1006，几乎全是同一台设备（10.10.100.32 这台 Mac 的多个标签页 + 公网入口），包括一次 Wi-Fi 换 IP（23:22:27 从 .32 变 .179 后 16 s 旧连接全部 No PONG） |

**排除**：广播本身的连带——某条连接写失败 / 读得慢 / 半关闭，不会影响别的连接（代码与压测都证实）；`ideas.updated` 的 payload 只有 id 列表，不大；单帧大小对发送没有上限，512 KB × 10 条广播给 4 条连接无异常。

**建议修法（一句话）**：`serve()` 收到停止信号时先给所有连接发 `close(1001)`（带 `core_restarting` 错误帧）再 `runner.cleanup()`，并把 `AppRunner(shutdown_timeout=…)` 调小；健康接口加进程级标识（`started_at` / pid），e2e 与端上按 1001 / 1006 立即带 `last_seq` 重连。

## 2. 现象（原始记录）

`e2e/REPORT.md` 观察 1：`*-20261029-174124.*` 这次全量跑，第 3 条 `ideas.generate` → `ideas.updated` 到达后，A（macos）与 B（android）两条 WS 同时 1006，客户端异常 `Cannot write to closing transport`，无 close 帧；后续 3–7 条连带失败；`/v1/health` 的 `epoch` 没变。单独复现 3 次（单连接、双连接、健康检查探测事件循环延迟最大 1.4 s）没再出现，第二次全量通过。原始 pytest 日志（`e2e/logs/pytest-20261029-174124.log`）不在仓库里、本机也没有留档，只有 REPORT 的摘要。

客户端 `e2e/conftest.py` 的 `Client`：`ws_connect(..., heartbeat=None)`，后台 `_read()` 任务收帧，aiohttp 默认 `autoping=True` 会在 `receive()` 里自动回 pong；所以只要 pytest 的事件循环在跑（`run()` 期间），客户端不会漏回 pong。

## 3. 代码分析（`core/src/pam/entry/gateway.py`，main `266b9525`，aiohttp 3.13.2）

### 3.1 广播怎么发、会不会连带

- 持久事件（`bus.emit`，含 `ideas.updated`）：唯一来源是 `events` 表。每条连接自己一个 `_pump` 任务，按 seq 从表里拉（`BATCH=500`），`bus.subscribe()` 的队列只当唤醒信号，1 s 兜底轮询。`_pump` 只 `except (ConnectionError, RuntimeError): return`——一条连接写失败只结束它自己的 pump。
- 瞬时事件（`emit_ephemeral`，delta 之类）：`_local_event` 对每条连接 `self.background(conn.send(frame))`，各自独立任务，失败只记一行 `后台任务失败`（heyi 日志里 8 次 `ConnectionError('closed')`，都是 Noise 通道已关）。
- `Conn.send` 有每连接一把 `asyncio.Lock`，`ws.send_str` → aiohttp `WebSocketWriter.send_frame`；写缓冲超过 `writer_limit`（默认 64 KB）就 `await drain()`。所以读得慢的连接只会把**自己的** pump / 自己的后台 send 任务堵在 drain 上；`_local_event` 为它堆的任务会一直增长，直到心跳把它关掉（≤ 1.5 × heartbeat），实践中有界。
- 没有写超时、没有发送侧单帧上限；接收侧 `/v1/ws` `max_msg_size=16 MB`、`/v1/noise` 1 MB。`ideas.updated` 的 payload 是 `{change, created:[id…], deduped, dropped, retired}`（`ideas.py:806`），很小；大的是 `ideas.list` 的 res，而 res 是请求方自己那条连接的。

结论：代码里没有「一条连接出错→关别的连接」的路径；`close_node` / `close_public` 这类主动关连接的只按 node / public 过滤，与广播无关。

### 3.2 心跳（真正把多条连接同时关掉的那把刀）

- `h_ws` / `h_noise`：`WebSocketResponse(heartbeat=cfg.ws_heartbeat_s)`，heyi 配置 20 s → aiohttp 内部 `_pong_heartbeat = heartbeat / 2 = 10 s`（`web_ws.py:102`）。
- ping 定时器 `calculate_timeout_when(now, 20, ceil_threshold=5)` 会 **ceil 到整秒**（`helpers.py:571`），pong 期限 10 s 也 ceil。所以同一秒内建立的连接、以及空闲足够久的连接，ping 在同一个整秒发出、超时也在同一个整秒触发——heyi 日志里成批的 `No PONG` 断开时间戳全是 `…:43,459`、`…:38,459`、`…:30,459`（同一毫秒偏移），就是这个对齐。
- 任何一帧到达都会 `_reset_heartbeat()`（`web_ws.py:546`）：在收发请求的活跃连接几乎不会被 ping，空闲连接每 20 s 被 ping 一次。
- `_pong_not_received` → `_handle_ping_pong_exception` → `_set_code_close_transport(1006)`：**直接关 transport，不发 close 帧**，`ws.exception()` 为 `TimeoutError('No PONG received after 10.0 seconds')`。客户端看到的就是 1006 + 下次写时 `ClientConnectionResetError('Cannot write to closing transport')`——与 REPORT 描述完全一致。
- asyncio `_run_once` 的顺序：先把 select 到的读就绪回调、再把到期定时器都放进 `_ready`，同一轮执行。pong 到达时读回调只是把帧喂进 `WebSocketDataQueue` 并唤醒 `receive()`（`call_soon`，下一轮才跑），而到期的 `_pong_not_received` 就在这一轮执行。所以**循环只要从 ping 发出后到 pong 期限这 10 s 里没转过来，pong 已经在缓冲里也没用**。

### 3.3 事件循环可能被谁卡住

- `workspace.commit`（`workspace.py:149–165`）：`git add -A` + `git commit` 用 `subprocess.run` 同步跑在循环里；调用点有记忆整理（`memory.py` 5 处）、agent 写文件（`tools/file/local.py`）、遗忘、画像等。heyi 工作区 1.2 GB、2072 个文件、354 MiB 松散对象，实测 `git status --porcelain` 0.00 s，日常不慢；但 `git add` 一个几十 MB 的新产物会同步哈希。
- `h_artifact_raw` 的 `p.read_bytes()`、`_artifact_file` 的 `site_zip`、`h_static` 之外的同步文件读；`gateway.core_version()` 里的 `git rev-parse`（只跑一次）。
- SQLite：`bus.emit` 每条事件一次写事务，heyi `pam.db` 106 MB；`_pump` 的 `since` 按 seq 主键取，轻。
- 点子生成本身：`_generate` 全程 `await wf.model(...)`，落库 `_persist` 是几条 INSERT，没有向量化（`memory._embed` 只在配置了 `dedup.embed_model` 时走 HTTP，且是 async）；`wf.end` 一条 UPDATE + 一次 `workflow.updated` emit。**点子生成完成后没有重的同步工作**。

### 3.4 关停路径（候选 1 的机制）

`serve()` 的 `finally`：取消 soul / policy / relay 任务 → `ha.stop()` → 等调度器 ≤ 35 s → 取消 `gw.tasks` → 关浏览器 → `runner.cleanup()`。**没有一处遍历 `gw.conns` 给客户端发 close 帧**。`runner.cleanup()` → aiohttp `RequestHandler.shutdown(timeout)`（`web_protocol.py:288`）第一件事是 `self._force_close = True`，而 `data_received` 开头 `if self._force_close or self._close: return`（`web_protocol.py:400`）——**关停期间所有入站字节被丢弃，pong 也在内**；WS 的 ping 定时器照常跑，于是每条 WS 在 ≤ heartbeat + heartbeat/2（heyi 上 ≤ 30 s）内被 `No PONG` 以 1006 关掉；pump 若在那之前往已关的 transport 写，就记成 `ClientConnectionResetError('Cannot write to closing transport')`。两种签名都是裸 TCP 断开。

## 4. 线上日志证据（heyi，只读）

拿到了：`ssh heyi-lan`，`~/.pam/logs/core.log` 单文件 1.9 MB，覆盖 2026-11-01 09:26 → 2026-11-06 20:18（还没轮转）。**10-29 当天没有任何服务端日志**（文件日志是 PR #396 之后才有，user journal 也没有），所以 10-29 那次只能靠机制与旁证。

统计（`grep "ws 断开"` 1519 条）：

| close_code | 条数 | 说明 |
|---|---|---|
| 1006 | 552 | `ClientConnectionResetError('Cannot write to closing transport')` 361 / `TimeoutError('No PONG received after 10.0 seconds')` 191 |
| 1001 | 313 | 端主动离开 |
| 1000 | 276 | 正常关闭 |
| 0 / None | 223 / 155 | Noise 通道 / 握手阶段 |

另有 `pam.relay 中继断开 close_code=1006` 136 次（Core→中继的出站链路，另一回事）。

- **重启**：6 天里 `pam serve：[...]` 启动行 57 次。552 条 1006 里 125 条落在某次重启前 90 s 内（reset 80、No PONG 45）。每次重启窗口都是同一幅图，例如 11-05 22:24:35 reset → 22:24:38 No PONG → 22:24:43 No PONG ×4 → 22:24:43.741 `pam serve` 启动；11-06 18:25:17 reset ×2 → 18:25:26 reset → 18:25:30 No PONG → 18:25:31 reset → 18:25:31.908 启动。与 §3.4 和本机复现一致。
- **10 s 窗口内 ≥ 2 条 1006 的突发** 101 次：34 次在重启前；38 次涉及多个对端 IP，其中非重启的 20 次，但 IP 组合全是 `10.10.100.32`（用户的 Mac，局域网）+ `127.0.0.1`（Cloudflare / edge 入口，同一台 Mac 的公网路径）或 `100.69.3.52`（同一台 Mac 的 tailnet 地址）——**没有一次是不同物理设备同时 No PONG**，看不到服务端整体卡死的证据。
- 最大的一次突发：11-05 23:22:43.459 同一毫秒 7 条 `No PONG`（`web-bba3d95b` / `web-446c6c9d` 多个标签页 + `mac-672b4dd2`），全部来自 10.10.100.32；16 s 前（23:22:27）同一台 Mac 以新 IP 10.10.100.179 建了新连接——Wi-Fi 换了地址，旧连接半开，心跳 20 + 10 s 后集中关掉。这是客户端网络事件，不是服务端。
- 平时「No PONG」的时间戳毫秒位固定 `,458–,460`，印证 §3.2 的整秒对齐。
- 没有「同一秒多条 1006 + 前后有 ideas / 点子生成日志」的样本；ideas 生成在 heyi 上走定时任务，日志里没留下与 1006 相邻的记录。

## 5. 本机复现（`core/scripts/ws_broadcast_stress.py`）

临时 PAM_HOME，本机 `pam serve --no-scheduler`，模型走 `scripts/mock_llm.py`；每轮 4 条 WS，一条连接起 `chat.stream`（假模型 400 token，delta 广播给所有连接）+ 直接往 `events` 表写 10 条 512 KB 的 `ideas.updated`（_pump 1 s 内推给每条连接）；第二轮再来一遍；观察 1.5 × heartbeat + 6 s 后每条健康连接再发一个 `core.status`，记录 close_code / 客户端异常 / 服务端 `ws 断开` 行。heartbeat 默认 6 s（机制与 20 s 相同，跑得快），另跑了 heyi 的 20 s。

| 场景 | 做法 | 轮数 | 健康连接结果 |
|---|---|---|---|
| baseline | 只广播（每条连接收 ~47 事件 / 3.4 MB） | 5 | 全部 1000 正常关闭，无连带 |
| slow | 一条连接 `pause_reading()`（内核缓冲填满、也不回 pong） | 6 | 慢的那条 9–10 s 后被服务端 `No PONG` 1006；其余 3 条照常收完 3.4 MB，无连带 |
| halfclose | 一条连接 `shutdown(SHUT_WR)` | 5 | 那条 1–2 s 内 `closing transport` 1006；其余无连带 |
| stall | 一条空闲连接收到服务端 ping 时先 `SIGSTOP` Core、再回 pong，冻 pong 期限 + 2 s 后 `SIGCONT` | 6（hb 6 s ×5、hb 20 s / 冻 12.2 s ×1） | **「ping 在飞」的连接全部 1006**，服务端 `No PONG`，客户端 `ClientConnectionResetError('Cannot write to closing transport')` 且无 close 帧；刚收发过请求（心跳被 reset）的连接存活。hb 20 s 那轮 4/4 断 |
| restart | `SIGTERM` Core | 5（hb 6 s ×4、hb 20 s ×1） | **4/4 全部 1006 + 服务端 `No PONG`**；hb 6 s 时进程 9–10 s 后退出，hb 20 s 时 37.8 s 后退出、连接在 ~33 s 时断——关停期间客户端一直挂着 |

补充：先回 pong、再 SIGSTOP 的早期版本 3 轮里只断了 1 条——回环上 pong 在 SIGSTOP 之前就被服务端处理掉了，说明候选 2 对「卡顿开始时机」很敏感（窗口 ≈ RTT + 一轮循环）。

结论：REPORT 里的客户端症状（1006、无 close 帧、`Cannot write to closing transport`、两条一起）用 **restart** 和 **stall** 都能一字不差地复现；广播大小、慢读、半关闭都不能。

## 6. 根因排序与证据

1. **Core 重启**（强机制 + 中等时机旁证）。10-29 17:41 开始跑 e2e，当晚 17:38 `chore(release): v0.1.0`、17:53–17:56 合并 `claude/release-v0.1.0` 与 `claude/deploy-single-heyi`（PR #8/#9），之后到 19:44 又合了 12 个 PR；`core/scripts/deploy_core.sh:163` 就是 `systemctl --user restart pam-core.service`。e2e 第 3 条（含生成等待）落在 17:45 前后，与这一串部署活动重叠。REPORT 排除重启的唯一依据是 epoch，而 epoch 是持久 kv，不能排除。重启时所有 WS 必然同时 1006（§3.4、§5）。
2. **事件循环卡顿 ≥ 10 s 且恰在 ping 之后**（强机制 + 弱发生证据）。需要同步阻塞点在 ping 发出后 RTT 级窗口内开始并持续超过 10 s；事后探测循环延迟最大 1.4 s；heyi 6 天日志没有跨设备同时 No PONG。保留为次选，因为代码里确有同步阻塞点（§3.3）而且一旦发生就是这幅图。
3. **客户端 / 网络**（弱）。两条连接同进程同链路，Mac 网络事件会让两条一起 1006；heyi 日志里非重启的突发基本都是这类。

## 7. 建议修法（只写建议，不改代码）

1. **优雅关停**（针对候选 1，收益最大）：`serve()` 的 `finally` 在 `runner.cleanup()` 之前遍历 `gw.conns`，先 `conn.send({"type":"error","error":{"code":"core_restarting"}})` 再 `ws.close(code=1001)`；`web.AppRunner(..., shutdown_timeout=5)`（现在默认 60 s，heyi 上实际靠心跳 ≤ 30 s 才断）。端上收到 1001 立即带 `last_seq` 重连，断线续推已经能接上；systemd 单元的 `TimeoutStopSec` 也能随之调小。
2. **把「重启」从 e2e 的盲区里拿出来**：`/v1/health` 加 `started_at`（或 pid / 启动随机 id），e2e 的 conftest 开始和失败时各取一次并写进 REPORT；`e2e/REPORT.md` 观察 1 里「epoch 没变 = 没重启」这句需要改掉。e2e `Client` 在 1001 / 1006 时自动重连一次再判失败（`conftest.wait` 现在直接抛 `ConnectionError`）。
3. **循环卡顿可见**（针对候选 2）：把 `scripts/load_test.py --core-child` 里那套事件循环延迟监测搬进 `pam serve` 常驻（> 1 s 记 `WARNING`，带当前在跑的任务名），下次再出现同秒多条 No PONG 时能直接对上。
4. **同步阻塞点下线程**：`workspace.commit` / `_git` 用 `asyncio.to_thread`（调用方多为 async 上下文）；`h_artifact_raw` 的 `read_bytes`、`site_zip` 同理。
5. **心跳参数**：aiohttp 的 pong 窗口固定是 heartbeat/2，20 s 心跳只给 10 s 容忍；如果 4 落地后仍见卡顿，可把 `ws_heartbeat_s` 提到 30（容忍 15 s），代价是半开连接晚 15 s 才释放。整秒对齐导致「同时」断开是 aiohttp 行为，不必改。
6. **部署纪律**：`core/scripts/deploy_core.sh` / `ops/release_ota.sh` 在重启前查一下 `/v1/health` 的在线连接数或等 e2e 跑完；至少在日志里记一行「deploy by … at …」，后面排查不用再靠 git 时间线猜。

## 8. 复现命令

```bash
cd core
uv run python scripts/ws_broadcast_stress.py                      # baseline,slow,halfclose,stall,restart × 3，heartbeat 6 s
uv run python scripts/ws_broadcast_stress.py --scenario stall,restart --heartbeat 20 --stall-s 12 --repeat 1   # heyi 的心跳参数
uv run python scripts/ws_broadcast_stress.py --scenario baseline --big-kb 2048 --big-n 20 --tokens 1000         # 更大的广播
```

只用本机回环，不连 heyi。退出码：非 stall / restart 场景出现健康连接被连带断开时为 1。线上日志统计命令见 §4（`ssh heyi-lan 'grep "ws 断开" ~/.pam/logs/core.log | grep -o "close_code=[0-9A-Za-z]*" | sort | uniq -c'` 等）。
