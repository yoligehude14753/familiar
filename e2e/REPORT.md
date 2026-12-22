# R21 端到端验收报告

- 时间：2026-10-28 14:25，命令 `e2e/run.sh`（临时 PAM_HOME，`pam serve` 端口 18840）
- 结果：11 passed / 0 failed / 0 skipped，179.5 s
- 模型：36 次调用全部走 主服务器 本地 `qwen3.8-flash-next-gyro-gyro-s`（经 18792 隧道），无 fallback、无 429/502
- 日志：`e2e/logs/*-20261028-142542.*`；口令与 token 在日志中 grep 无命中；outbox 仅 test@example.com 一条，未真发

| # | 结果 | 耗时 | 实测 |
|---|---|---|---|
| 1a 两端同一会话 | 通过 | 3.7 s | A 发消息，B 收到相同 delta，turn_done seq 一致，两端 history 相同 |
| 1b 旁聊 | 通过 | 1.8 s | kind=side，回复 51 |
| 1c chat.cancel | 通过 | 0.3 s | 首个 delta 后 B 取消，turn_done=cancelled |
| 1d /stop | 通过 | 0.3 s | turn_done=cancelled |
| 2 定时任务 | 通过 | 12.8 s | 对话建 daily@09:00；tasks.run 后 bot_message 到两端；tasks.runs 带 message_id，history 可定位 |
| 3 点子 | 通过 | 55.2 s | 两端收到 ideas.updated；四轴 1–5 整数；ideas.execute 产生回复 |
| 4 动态 | 通过 | 79.9 s | regenerate 约 72 s 出 6 帖，两端同一 edition；discuss 带上下文 |
| 5 审批 | 通过 | 7.6 s | message.send 审批到两端；B 改写正文放行；outbox 为改写后正文 |
| 6 节点 | 通过 | 2.7 s | B 注册假命令，invoke 往返带回随机 secret |
| 7 断线续推 | 通过 | 0.3 s | last_seq=543 断开，重连补推 544…550，无重复 |
| 8 云端浏览器 | 通过 | 14.6 s | browser_task 卡片，browser.sessions 可见，标题 Example Domain |

## 观察
1. 第 8 条：发起轮只回“正在打开”，标题在异步回流后的下一轮出现（符合设计），测试按 tab 标题判定。
2. 第 3 条：新数据目录材料少，只生成 1 条点子。
3. CONTRACT 缺 `ideas.generate`，端上不能手动触发生成。

## 未测
R21.5 主备切换、R21.6 本地模式（由主备任务的 pytest 覆盖，远端部署待执行）。

## 线上 主服务器（2026-10-29）

对象：主服务器 上用户在用的 Core（`http://<LAN_IP>:18810`，core_id=主服务器，免密 auto_login，代码与 origin/main 同版：gateway/builtin_tools/proactive 三个文件 md5 一致），chat 模型 `qwen3.8-flash-next-gyro-gyro-s`（core.status 报告，relay_ok=True）。

- ws_smoke：`cd core && uv run python scripts/ws_smoke.py --url http://<LAN_IP>:18810 --passphrase-file <空文件>` → `WS SMOKE OK`。空口令登录、hello_ok、chat.stream 1.7 s turn_done=done、feed.list（0 期）、ideas.list、last_seq 续推 5 条均通过。
- e2e：`E2E_URL=http://<LAN_IP>:18810 e2e/run.sh`（本次新增外部模式：不起本地 serve，空口令文件自动建）→ 9 passed / 2 skipped，31.8 s。日志 `e2e/logs/*-20261029-175412.*`。

| # | 结果 | 耗时 | 实测 |
|---|---|---|---|
| 1a 两端同一会话 | 通过 | 3.2 s | 写入用户的 main 会话一轮；B 收到同样 44 字 |
| 1b 旁聊 | 通过 | 1.5 s | 回复 51 |
| 1c chat.cancel | 通过 | 0.3 s | cancelled |
| 1d /stop | 通过 | 0.2 s | cancelled |
| 2 定时任务 | 通过 | 2.1 s | 建 daily@09:00 → tasks.run 一次 succeeded，bot_message 到两端 → tasks.delete 删除并确认 tasks.list 不再有 |
| 3 点子 | 通过 | 21.7 s | 走 `ideas.generate` RPC（外部模式不跑本地 CLI），新 2 条；ideas.execute 回复 1901 字 |
| 4 动态 | 跳过 | — | 主服务器 没有动态 prompt；RPC 没有删 prompt 的方法，新建会留下每日生成，所以不替用户建 |
| 5 审批 | 通过 | 1.3 s | message.send 审批到两端，B 改写正文放行；工具结果 `status=queued`、收件人 test@example.com、正文为改写后内容（只进 outbox，未真发） |
| 6 节点 | 通过 | 0.8 s | 假命令 e2e.secret 往返 |
| 7 断线续推 | 通过 | 0.3 s | last_seq=1211 断开，补推 1212…1216 |
| 8 云端浏览器 | 跳过 | — | 外部模式不在在用实例上开浏览器 |

测后状态：tasks.list 0 条、approvals.list 0 条（收尾逻辑：删本次建的任务、拒本次会话留下的待审批，本次两者都无残留）。

### 观察
1. 第一次全量跑（`*-20261029-174124.*`）在第 3 条 `ideas.updated` 之后两条 WS 同时以 1006 断开（无 close 帧，`Cannot write to closing transport`），后续 3–7 连带失败；Core epoch 未变（没重启）。单独复现 3 次（单连接、双连接、健康检查探测事件循环延迟最大 1.4 s）都没再出现，第二次全量通过。原因未查明：主服务器 的 pam-core 没有日志落盘（user journal 不可用，服务无 StandardOutput 文件），拿不到服务端关闭原因。
2. 测试对在用实例的残留：main 会话多了 1a 那一轮；点子生成读到了测试对话，生成了「写一篇《雨夜》散文」这类点子；devices.list 多了本次及以往的测试设备行（共 15 行，按名字判断 14 行是 e2e/smoke/probe 留下的，只有 mac-672b4dd2 像真实设备）。删设备的 RPC 已有（`devices.remove`，CONTRACT「RPC」）；e2e 现在默认以 internal 身份登录（不进设备表），只有要验设备页的 B 端按真设备登录，测完由 conftest 自动 `devices.remove`（`PAM_E2E_KEEP_DEVICES=1` 保留）；单项清理失败会告警，不会误删非本轮节点。线上那 14 行用 `cleanup_test_devices.py --yes` 清（脚本由另一 PR 提供），尚未对线上执行。
3. 用户在测试期间也在用 main 会话（事件流里有 device.invoke 回合），1a 的断言只看本轮 turn_done，未受影响。
