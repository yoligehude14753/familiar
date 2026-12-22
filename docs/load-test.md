# Core 压测与健壮性测试

压测脚本 `core/scripts/load_test.py`，假模型 `core/scripts/mock_llm.py`（OpenAI 兼容 SSE，首字延迟 / 每 token 间隔可配，能按 schema 交 JSON、按 `[[invoke:节点:命令]]` 发 `device.invoke` 工具调用）。模糊与异常用例在 `core/tests/test_robustness.py`。

全部在本机：每个场景起一个 `pam serve` 子进程，用临时 `PAM_HOME`，端口从 18850 起找空闲；子进程里给 `DB.write` 计时（锁等待 = 线程锁 + `BEGIN IMMEDIATE`，持有 = 事务体），并每 50 ms 测一次事件循环卡顿。没有碰 主服务器 上的实例和模型。

```bash
cd core
uv run --with psutil python scripts/load_test.py                  # 全部场景，约 15 分钟（长会话 500 轮占 11 分钟）
uv run --with psutil python scripts/load_test.py --only chat,replay --quick
LOAD_CONCURRENCY=50 MOCK_TTFT_MS=800 uv run --with psutil python scripts/load_test.py --only chat
uv run --with psutil python scripts/load_test.py --only chat --smoke-real   # 加一轮真模型冒烟，并发 2，走默认 provider
```

`--only` 只跑部分场景时，其余场景保留上次结果（`docs/bench/load-test.json`）。下面「结论」是人工写的，`<!-- results -->` 之后由脚本生成。

## 结论

- **并发聊天**：1/5/20 个连接 TTFT 基本等于假模型首字延迟（300 ms + 10–60 ms），错误率 0。50 个连接错误率仍为 0，但 TTFT 分成两档：p50 约 540 ms，p95 约 1.8 s。原因是模型连接池上限 32（`core/src/pam/model/llm.py:349` `max_connections=32`），第 33 个起的请求排队等前面的流结束。单用户场景同时在跑的回复一般 ≤3，没改；如果以后多端多会话同时生成超过 32 路，且单轮超过 `read_timeout_s`（120 s，也是取连接的等待上限），排队的请求会报 PoolTimeout。
- **广播开销**：每轮约 29 条事件（delta 40 ms 合并后），每个事件按连接各读一次 events 表再发。50 连接时 Core CPU 约 56%，事件循环卡顿 max 约 100 ms、p99 约 23 ms。SQLite 写锁等待 max < 1 ms，写持有 max 约 2–5 ms，没有 busy 错误。
- **长会话 500 轮**（`compaction_chars` 调到 6000 以便多次触发）：22 次 compaction，最后留在上下文里的只有 25 条、约 2.7k 字；发给模型的消息总长最大 12.4k 字，没有随轮数增长。RSS 从 57 MB 到 64 MB 后回落到 41 MB，没有持续增长。触发 compaction 的那几轮多一次摘要调用，TTFT p99 约 1.0 s。
- **离线续推**：离线 5000 条后重连，5000 条按序、无重复、无缺口，40 ms 补完；离线 20000 条只补最近 5000 条（`replay_max`），起点正确。20 个客户端同时补 5000 条：0.8 s 内全部补完；修复前这一步把事件循环卡住 662 ms（其他连接的请求同样被卡），修复后 199 ms。
- **定时任务**：50 个任务同一时刻到点，全部成功、没有重复运行、全部排上下一次；调度并发 2（`Scheduler(concurrency=2)`），50 个用 32.6 s 跑完。期间主聊天照常回复，错误 0。修复前，任务结果插进主聊天时会发一条多余的 `delta.turn_done`，端上提前结束“回复中”状态（见下文 bug 9）。
- **feed / ideas 与对话并发**：两条管线 0.9 s 内跑完（假模型），同时 5 个连接聊天，TTFT 与基线相同。
- **节点**：10 个假节点并发 invoke：正常的 6 个 0.43 s 内返回；不回结果的 2 个按 2 s 超时报错；中途断开的 2 个 0.6 s 内报错，断开后 `devices.list` 显示离线。修复前断开的节点要等满超时，而且一直显示在线（bug 7）。
- **云端浏览器**：本机 headless 并发开 3 个窗口用 0.7 s，Chromium 12 个进程、约 730 MB；`browser_task.stop` 后 2 s 内进程全部退出，进程树 RSS 回到 62 MB。
- **慢客户端**：3 个握手后不读数据的连接（接收缓冲 4 KB），10 个正常连接照常回复（TTFT p95 358 ms）；`ws_heartbeat_s=5` 时慢连接 12 s 内全部被关掉，没有无限积压。
- **真模型冒烟**：没跑成。本机 `127.0.0.1:18792`（主服务器 Qwen 隧道）没有监听，`127.0.0.1:18790` model-relay 回 502（上游 Connection refused）。Core 两轮都立即发 `turn_done{status:"error"}` 并带出错误原因，这条错误路径是对的；真模型的 TTFT 需要隧道起来后再跑 `--smoke-real`。

## 发现并修复的 bug

每条都在 `core/tests/test_robustness.py` 有对应用例，修复前失败、修复后通过；第 10 条例外：进程内测试客户端复现不出卡顿，用例只防回退，依据是压测数字。

| # | 现象与复现 | 根因 | 修复 | 用例 |
|---|---|---|---|---|
| 1 | WS 发合法 JSON 但不是对象（`[1,2]`、`42`、`"x"`、`null`），整条连接被断开，aiohttp 打印 AttributeError | `gateway.py` `h_ws` 里直接 `frame.get("type")`；hello 帧同样 `hello.get(...)` | 非 dict 帧回 `error{bad_request}`，连接不断；非 dict hello 按“第一帧必须是 hello”回 4400 | `test_garbage_frames_keep_connection`、`test_bad_hello_closes_4400_or_4401` |
| 2 | `params` 是数组 / 字符串时回 `internal: AttributeError` | `gateway.py` `_handle` 把 `frame["params"]` 原样交给方法 | 不是对象回 `bad_request` | `test_params_wrong_type_is_bad_request` |
| 3 | hello 带 `last_seq:"abc"` 时连接直接断开，客户端收不到错误帧 | `gateway.py` `int(hello.get("last_seq"))` 抛 ValueError，未捕获 | 回 `error{bad_request}` 后 4400 | `test_bad_last_seq_with_valid_token` |
| 4 | 同一会话并发 5 个 `chat.stream`，5 个都回 ok，跑了 5 轮（契约要求后来的回 `busy`） | `rpc.py` `chat_stream` 先查 `busy` 再后台起 `run_turn`，而 `run_turn` 要等任务被调度后才登记 `_running` | 起后台任务时同步把任务登记进 `agent._running`（`chat.option.select` 同样处理） | `test_concurrent_stream_same_session_one_wins` |
| 5 | 发 `/foo 帮我看看`（不是内置斜杠命令），同一条消息被处理两次：先同步跑一整轮，再后台又跑一轮 | `rpc.py` `chat_stream` 对所有 `/` 开头的文本先同步 `run_turn`，只有返回 `slash` 才提前返回 | 只有命中内置 `SLASH` 的才走同步斜杠路径，其余当普通消息 | `test_unknown_slash_command_runs_one_turn` |
| 6 | 工作区 `.git/index.lock` 残留（git 被杀、并发提交）时，`memory.files.put` 回 `internal: CalledProcessError`，但文件其实已写入 | `workspace.py` `commit` 里 `git add -A` 用 `check=True` | `add` 失败时只跳过这次版本记录 | `test_memory_put_with_stale_git_lock` |
| 7 | 节点连接断开后，等结果的 `device.invoke` 不会马上失败，要等满 `timeout_ms`；`devices.list` / `device.list` 里节点一直显示在线 | `nodes.py` `detach` 用 `self._conns.get(node_id) is send` 比较，而 `conn.send` 是绑定方法，每次取都是新对象，`is` 永远为假，节点从不移出；也没有按连接失败等待中的 invoke | 改用 `==`；`detach` 时把这条连接上未完成的 invoke 以 NodeError 结束 | `test_node_disconnect_fails_pending_invoke_fast`、`test_node_offline_after_disconnect` |
| 8 | 任意连接都能替别的节点回 `client.invoke.result`（只要知道 invoke_id） | `nodes.py` `resolve` 只按 invoke_id 查 | 记录每个 invoke 发给哪个节点，结果只接受登记了该节点的连接，其他回 `not_found` | `test_invoke_result_from_other_connection_rejected` |
| 9 | 定时任务结果在用户回复进行中插进主聊天，会多发一条 `delta.turn_done`；Web / Android 收到后结束“回复中”和 2 s 卡顿检测，真正那轮还在流式输出。压测里客户端据此马上发下一条，连续拿到 79917 次 `busy` | `agent.py` `post_agent_message` 无条件发 `delta.turn_done` | 会话正在回复时不发（那一轮自己的 turn_done 收尾），空闲时照常发 | `test_task_result_during_reply_keeps_turn_open` |
| 10 | 20 个客户端同时补推 5000 条时，事件循环卡 662 ms，其他连接的请求也等这么久 | `gateway.py` `_pump` 整批 500 条连续 `send_str`，发送缓冲没满时不让出事件循环 | 每满一批 `await asyncio.sleep(0)` | `test_mass_replay_does_not_starve_other_connections`（只防回退；依据是压测 `replay 5000x20` 的循环卡顿 662 → 199 ms） |
| 11 | 只读数据库 / 磁盘满时 `chat.stream` 仍回 ok，回合在后台写库失败，客户端收不到 `turn_done`，一直等 | `rpc.py` `chat_stream` 在后台任务里才第一次写库 | 起回合前同步做一次写入（更新会话 `updated_at`），失败直接回 `internal` | `test_db_readonly_errors_are_reported` |
| 12 | 文本里有孤立代理字符（JSON `"\ud800"`）时 `chat.stream` 回 ok，回合随后在写库时报 UnicodeEncodeError；`memory.files.put` 同样回 internal | `json.loads` 接受孤立代理，SQLite / 文件写入时才按 UTF-8 编码失败 | `_handle` 入口检查 params 能否编码成 UTF-8，不能回 `bad_request` | `test_lone_surrogate_text` |
| 13 | `hourly@00` 在夏令时结束那天（America/New_York 11/1）跳过重复的那个 1 点，两次触发间隔 2 小时 | `schedule.py` 按本地墙钟 `+timedelta(hours=1)` 步进，同一 tzinfo 的 aware datetime 比较也按墙钟 | 按绝对时间步进与比较 | `test_hourly_across_fall_back_is_real_hour` |
| 14 | `[schedule] timezone` 留空（默认）时用启动那一刻的固定 UTC 偏移；跨过夏令时切换后 `daily@09:00` 等任务偏一小时，直到重启 | `schedule.py` `get_tz(None)` 返回 `datetime.now().astimezone().tzinfo`（固定偏移） | 先取 `TZ` 环境变量或 `/etc/localtime` 链接得到 IANA 时区，取不到才退回固定偏移 | `test_local_tz_fallback_is_dst_aware` |
| 15 | `feed.units.seen` 的 `unit_ids` 传字符串时按字符逐个处理 | `rpc.py` `feed_seen` 没检查类型 | 不是数组回 `bad_request` | `test_params_wrong_type_is_bad_request` |

## 测过、行为正确、没改的

超大帧（17 MB > `max_msg_size` 16 MB）只关掉那条连接；hello 前发请求回 4400；令牌过期回 4401、HTTP 401；重复 req id 每个都回；客户端直接断 TCP 后连接从 `conns` 移除、回合照常跑完；10 个并发 `chat.cancel` 只产生一个 `turn_done{cancelled}`，之后会话可继续用；20 个并发写同一记忆文件，最终内容是其中一个完整版本；磁盘满（ENOSPC）回 `internal` 并带原因；夏令时开始那天 `daily@02:30`（不存在的本地时间）当天照常触发；30 万字中文 + emoji（含 ZWJ 序列、国旗）原样存取，旁聊标题按码点截断不出乱码。

## 已知限制（未改）

- 模型连接池上限 32，见上文。
- 事件推送按连接各自读 events 表：N 个连接 × 每条事件一次查询 + 一次 JSON 解析 + 一次 deflate。单用户几个端没问题；连接数到 50 时 CPU 约 56%。要支持更多连接，可以在 `_pump` 之间共享读出的批次。
- events 表没有清理：每轮约 29 行、约 2.6 KB，每天 200 轮约 0.5 MB。
- 调度并发固定 2：大量任务同时到点时按 2 个一组排队（50 个约 33 s）。

<!-- results -->
<!-- 以下由 scripts/load_test.py 生成，重跑会覆盖 -->

## 结果（2026-10-28 21:54，mock 模型 TTFT 300 ms / 每 token 15 ms × 60）

> 这组数字是 2026-10-28 当时版本的实测，之后没有按当前版本重跑；引用时请标日期，需要新数字用 `core/scripts/load_test.py` 重跑。

### 并发聊天（每客户端 3 轮；客户端 0 用主聊天，其余开旁聊）

| 客户端 | 轮数 | 错误率 | TTFT p50/p95/p99 ms | 整轮 p50/p95/p99 ms | Core CPU %（压测进程 %） | RSS 峰值 MB | 事件/轮 | 事件字节 | DB 写锁等待 max ms | 写持有 max ms | 循环卡顿 max/p99 ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 3 | 0.00%  | 311.3/334.9/334.9 | 1309.9/1337.9/1337.9 | 1.9（2.7） | 56.8 | 29.0 | 6936 | 0.04 | 0.17 | 2.2/2.2 |
| 5 | 15 | 0.00%  | 330.0/336.9/337.1 | 1344.3/1350.7/1351.1 | 13.5（9.0） | 58.0 | 30.2 | 40236 | 0.21 | 4.6 | 13.7/6.2 |
| 20 | 60 | 0.00%  | 364.2/376.3/377.2 | 1342.6/1348.6/1349.8 | 30.0（15.7） | 61.5 | 29.1 | 159025 | 0.07 | 2.15 | 36.0/12.5 |
| 50 | 150 | 0.00%  | 538.5/1827.4/1829.0 | 1492.5/2776.1/2783.2 | 56.0（29.4） | 70.3 | 28.3 | 389163 | 0.16 | 1.9 | 102.4/23.0 |

### 长会话

```json
{
 "turns": 500,
 "errors": 0,
 "error_rate": 0.0,
 "error_kinds": {},
 "ttft_p50": 307.5,
 "ttft_p95": 324.4,
 "ttft_p99": 1004.1,
 "turn_p50": 1310.4,
 "turn_p95": 1341.4,
 "turn_p99": 2007.6,
 "wall_s": 670.7,
 "compactions": 22,
 "messages_total": 1022,
 "messages_live": 25,
 "live_chars": 2699,
 "prompt_chars_max": 12354,
 "prompt_chars_last50_max": 12354,
 "rss_mb": [
  [
   0,
   56.6
  ],
  [
   25,
   58.0
  ],
  [
   50,
   58.8
  ],
  [
   75,
   59.1
  ],
  [
   100,
   59.4
  ],
  [
   125,
   60.1
  ],
  [
   150,
   60.5
  ],
  [
   175,
   61.0
  ],
  [
   200,
   61.2
  ],
  [
   225,
   61.4
  ],
  [
   250,
   61.6
  ],
  [
   275,
   61.8
  ],
  [
   300,
   63.7
  ],
  [
   325,
   63.7
  ],
  [
   350,
   63.6
  ],
  [
   375,
   63.6
  ],
  [
   400,
   63.6
  ],
  [
   425,
   39.1
  ],
  [
   450,
   40.6
  ],
  [
   475,
   40.9
  ],
  [
   499,
   41.4
  ]
 ],
 "rss_growth_mb": -15.2
}
```

### 离线事件续推

```json
{
 "5000": {
  "offline_events": 5000,
  "replayed": 5000,
  "expected": 5000,
  "correct_order_no_dup": true,
  "first_seq": 13,
  "clients": 1,
  "p50_s": 0.04,
  "max_s": 0.04,
  "cpu_pct": 75.3,
  "rss_peak_mb": 55.5,
  "loop_lag_max_ms": 2.0
 },
 "20000_cap": {
  "offline_events": 20000,
  "replayed": 5000,
  "expected": 5000,
  "correct_order_no_dup": true,
  "first_seq": 20013,
  "clients": 1,
  "p50_s": 0.05,
  "max_s": 0.05,
  "cpu_pct": 77.2,
  "rss_peak_mb": 55.5,
  "loop_lag_max_ms": 9.3
 },
 "5000x20": {
  "offline_events": 5000,
  "replayed": 5000,
  "expected": 5000,
  "correct_order_no_dup": true,
  "first_seq": 25013,
  "clients": 20,
  "p50_s": 0.77,
  "max_s": 0.84,
  "cpu_pct": 96.8,
  "rss_peak_mb": 65.5,
  "loop_lag_max_ms": 198.5
 },
 "base_seq": 12
}
```

### 定时任务同时到点

```json
{
 "tasks": 50,
 "succeeded": 50,
 "failed": 0,
 "first_start_after_s": 0.96,
 "all_done_s": 32.6,
 "peak_concurrent_runs": 2,
 "rescheduled_next_run": 50,
 "jobs_run_twice": 0,
 "chat_during": {
  "turns": 26,
  "errors": 0,
  "error_rate": 0.0,
  "error_kinds": {},
  "ttft_p50": 305.3,
  "ttft_p95": 306.4,
  "ttft_p99": 324.0,
  "turn_p50": 1300.3,
  "turn_p95": 1310.3,
  "turn_p99": 1321.1
 },
 "cpu_pct": 2.2,
 "rss_peak_mb": 58.7,
 "loop_lag_max_ms": 15.3
}
```

### feed / ideas 管线与对话并发

```json
{
 "chat_baseline": {
  "turns": 15,
  "errors": 0,
  "error_rate": 0.0,
  "error_kinds": {},
  "ttft_p50": 314.8,
  "ttft_p95": 335.2,
  "ttft_p99": 335.2,
  "turn_p50": 1320.2,
  "turn_p95": 1338.2,
  "turn_p99": 1338.2
 },
 "chat_during_pipelines": {
  "turns": 15,
  "errors": 0,
  "error_rate": 0.0,
  "error_kinds": {},
  "ttft_p50": 314.7,
  "ttft_p95": 315.3,
  "ttft_p99": 315.9,
  "turn_p50": 1331.8,
  "turn_p95": 1344.8,
  "turn_p99": 1344.9
 },
 "feed": {
  "ok": true,
  "err": null,
  "s": 0.9
 },
 "ideas": {
  "ok": true,
  "result": "generated",
  "s": 0.9
 },
 "workflow_runs": [
  {
   "workflow": "feed",
   "status": "succeeded",
   "outcome": "published",
   "s": 0.9331750869750977
  },
  {
   "workflow": "ideas",
   "status": "succeeded",
   "outcome": "none_kept",
   "s": 0.9135928153991699
  }
 ],
 "cpu_pct": 6.8,
 "rss_peak_mb": 58.0,
 "loop_lag_max_ms": 18.2
}
```

### 节点并发 invoke

```json
{
 "ok": {
  "n": 6,
  "tool_status": [
   "ok"
  ],
  "tool_ms_max": 432,
  "turn_ok": 6
 },
 "timeout": {
  "n": 2,
  "tool_status": [
   "error"
  ],
  "tool_ms_max": 2378,
  "turn_ok": 2
 },
 "drop": {
  "n": 2,
  "tool_status": [
   "error"
  ],
  "tool_ms_max": 590,
  "turn_ok": 2
 },
 "offline_after_drop": true,
 "cpu_pct": 14.8,
 "rss_peak_mb": 58.7
}
```

### 云端浏览器 3 并发（headless）

```json
{
 "opened": 3,
 "errors": [],
 "open_wall_s": 0.7,
 "chromium_procs_open": 12,
 "chromium_rss_mb": 728.4,
 "tree_rss_mb": {
  "before": 52.2,
  "open": 1201.2,
  "after_stop": 61.7
 },
 "stopped_ok": 3,
 "chromium_procs_after_stop": 0,
 "children_after_stop": 0
}
```

### 慢客户端

```json
{
 "slow_clients": 3,
 "fast": {
  "turns": 30,
  "errors": 0,
  "error_rate": 0.0,
  "error_kinds": {},
  "ttft_p50": 331.8,
  "ttft_p95": 357.5,
  "ttft_p99": 357.7,
  "turn_p50": 1364.6,
  "turn_p95": 1372.9,
  "turn_p99": 1373.0
 },
 "rss_peak_mb": 59.4,
 "loop_lag_max_ms": 22.6,
 "slow_still_open_after_12s": 0
}
```

### 真模型冒烟（并发 2）

```json
{
 "model": "qwen3.8-flash-next-gyro-gyro-s",
 "turns": 2,
 "errors": 2,
 "error_rate": 1.0,
 "error_kinds": {
  "error": 2
 },
 "ttft_p50": null,
 "ttft_p95": null,
 "ttft_p99": null,
 "turn_p50": null,
 "turn_p95": null,
 "turn_p99": null,
 "core_errors": [
  "turn error: LLMError: 所有模型/provider 均失败：HTTP 502: {\"error\": {\"code\": \"upstream_error\", \"message\": \"ConnectionRefusedError: [Errno 61] Connection refused\", \"type\": \"invalid_request_error\"}}",
  "turn error: LLMError: 所有模型/provider 均失败：主服务器-qwen-tunnel 连不上：ConnectError"
 ]
}
```

