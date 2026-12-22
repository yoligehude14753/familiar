# presence：设备没答心跳时怎么办

负责：mac-presence。代码：`core/src/pam/base/presence.py`（规则）、`ws_liveness.py`（判定）、`gateway.py`（接线、那一次「试」）、`nodes.py`（三种状态、说法、先试；「选哪台设备」只有 `nodes.pick` 一份，`nodes.label`、`nodes.cmd_names` 是它的公开零件，手机任务、手机工具、对外发送、电脑与剪贴板、浏览器都调它）、`agent_recent.py`（先看记录）。参数：`core/src/pam/prompts/policies/presence.toml`、`policies/tools.toml` 的 `[agent_sessions]`。

## 要解决的问题

一台一直开着、只是很忙的电脑，一天里几十次被当成「不在线」：Core 空闲 20 秒发一次协议级 PING，20 秒内没回音就把它记成睡眠，之后要用它的工具直接回「不在线」，在跑的命令当场按「结果未知」收掉。用户问「那个 AI 工具现在进度怎样」，得到的回答是电脑不在线；而这个问题本来不需要碰电脑，Core 一直在采集那些工具的会话记录。

两件事分开处理：能不碰设备就答的，不碰设备；必须碰设备的，没答心跳不等于不在线。

## 三种状态

| 状态 | 是什么 | 节点命令 | 对模型和用户的说法 |
|---|---|---|---|
| 在线 | 连接在，心跳有回音 | 照常发 | — |
| 没响应 | 连接还在，连着几次心跳没回音（进程被系统挂起、机器合盖、主线程被占满） | 不直接发：要用它时先试一次，有回音才发 | 「没响应：连接还在，心跳没回音，可能正忙或合盖睡着了；命令没有发出，过一会儿可以再试」（手机是「被系统挂到后台或正忙」） |
| 断开 | 连接没了 | 不发 | 「不在线」 |

`device.list` / `nodes.list()` 里没响应的设备 `online=false` 且带 `silent=true`。Mac 自己报过要睡了（`node.state` sleeping）之后没回音的不算没响应：原因是明确的，按断开处理、说「睡着了，叫醒后会自己连回来」，也不去试。设备页、`devices.updated` 事件不变：没响应时照旧报 disconnected，恢复时报 connected（界面要不要单独显示「没响应」留给产品定）。

说法只在 `nodes.away()` 一处出，工具层（`device.invoke`、`exec.run` / `file.*` 带 `device_id`、`computer`、`clipboard`、`device.state`、危险命令审批后）都取它。执行环境指令 `blocks/venue/computer_offline.md` 用同一个区分（`venue.COMPUTER_AWAY`）。

## 判定门槛按平台取

`presence.rule(<平台>)` 每次现取，改覆盖文件 `<data_dir>/design/policies/presence.toml` 下一拍生效，不用重启、不用重连。

| 键 | `[default]`（手机等） | `[macos]` | 含义 |
|---|---|---|---|
| `misses` | 1 | 3 | 连着几次心跳没回音才算没响应。没回音后马上再发下一次，中间来任何一帧就重新数 |
| `pong_timeout_s` | 0（= `[net] ws_pong_timeout_s`） | 同左 | 每次等回音多久 |
| `probe_wait_s` | 0（不试） | 15 | 要用这台没响应的设备时，补发一次心跳后最多等多久 |
| `keep_running` | false | true | 判成没响应时，在途命令是否留着等它回结果 |
| `retry_after_s`（顶层） | 30 | | 试过没回音后这么久内不重复试，免得连着几个工具调用各等一次 |

默认心跳间隔下，手机静默 40 秒算被冻结（和以前一样），Mac 静默 80 秒才算没响应。

**为什么手机不变**：手机进程被系统冻结是常态，冻结期间 PING 肯定没回音，试也白等。在途命令发给一个冻结的进程，它醒来才执行，那时多半已经过期，所以照旧当场按「结果未知」收掉。

**为什么 Mac 放宽**：桌面机不答心跳多半是忙，不是睡。忙完会把结果交回来，所以在途命令留着（仍受命令自己的执行时限约束）；连接真断开时才按「结果未知」收掉。

## 先试一次

要用一台没响应的设备前（`Nodes.rouse`）：

1. 网关在那条还留着的连接上立刻补发一次协议级 PING，等 `probe_wait_s`。
2. 有任何一帧回来：恢复在线，命令照常发。
3. 没回音：命令**不发**，工具回「没响应」的说法；`retry_after_s` 内再用到它不再等。

试的是心跳，不是命令本身：命令发给一台没反应的设备，它什么时候执行、执行时还合不合时宜都不可控。

调用点：`Agent.exec_tool` 对参数里点名的 `device_id` / `node_id` 统一试；没点名设备的工具（`computer`、`clipboard`、`device.invoke`）在选设备前对候选里没响应的试（该平台已有在线的就不试）；`venue.decide` 查到有 Mac 节点时先试再定它在本轮事实里的状态（去不去电脑做由模型定，`venue` 只报事实）。同时来的几个调用共用一次。

这一轮的事已经定在某台 Mac 上、做到一半它没响应了：漏写 `device_id` 的命令仍指向那台（先试，没回音照实报），不悄悄落到 Core 主机上跑。

## 先看记录：`context.agent_sessions`

用户问「某个 AI 工具现在在做什么、进度怎样」，模型先用这个动作读 Core 已采集的会话记录（`agent_ingest_files` 里每个会话的状态，未结束的回合在 `state.pending`，已结束的在 `observations` 的 `agent.transcript`），不向设备发任何命令，设备没响应、不在线时照样能答。规则只写在这个动作的说明里一处。

- 对所有已接入的工具一视同仁，工具名只来自 `agent_ingest.sources.NAMES`。
- 每段会话返回：工具、项目、设备、开头那句、他最近的要求（`asked`）、最新几步与回复（`recent`，工具调用只留名字和文件）、最近动过的文件、最后活动时间；派出去的子会话算在父会话头上。`tools` 是每个工具的记录新到几点，窗口里没有会话时也给。
- 未结束回合的原文入库前没脱敏，这里过一遍 `agent_ingest.obs.redact`。
- 数据源页关掉的工具、单独关掉读取的设备、关掉的模块都不返回，结果里照实写 `read_off`。
- 篇幅：整个结果不超过 `total_chars`，各段会话均分。

## Mac 端：心跳不受界面繁忙影响

Core 的协议级 PING 由 `URLSessionWebSocketTask` 自动回 PONG，但它只在挂着 `receive` 时才持续读连接（交出一帧之后、没挂下一次时至多再读一次）。原来 `CoreClient` 在主线程处理完一帧才挂下一次 `receive`，主线程一忙连接就没人读，PING 得不到回音。

- `macos/Sources/PamMac/FramePump.swift`：收帧回调（URLSession 的后台队列）里立刻挂下一次 `receive`，帧排进 `AsyncStream`，`CoreClient` 在主线程按到达顺序逐帧处理（Noise 解密依赖顺序）。读连接和回 PONG 不再经过主线程。
- 连着 Core 期间 `ProcessInfo.beginActivity(.userInitiatedAllowingIdleSystemSleep)`：窗口不在前台时不被 App Nap 压低计时器和网络的优先级，不拦系统空闲睡眠，断开时交还。
- 例外：这台 Mac / Windows 自己在跑本机核（自己当主机）时，由**本机核那一侧**持有「不让系统空闲睡眠」，屏幕照常熄灭：Mac 是 `run_core.sh` 的 keep_awake 起 `caffeinate -i -w <Core pid>`（跟 Core 同生命周期），Windows 是看护 `core-keeper.ts` 起隐藏 PowerShell 调 `SetThreadExecutionState(ES_CONTINUOUS|ES_SYSTEM_REQUIRED)`、等看护退出（`keep-awake.ts`）。退出 App 不影响，服务停了才交还。默认开、不问，设置 › 设备 可关：关掉时 App 在本机核数据目录写 `keep-awake-off`，持有者 ≤5 s（Mac）/ ≤10 s（Windows）看到就停。只连别人服务器的电脑没有本机核，不持有。Mac 第一次发现在跑本机核时登记一次登录项（SMAppService.mainApp），登录拉起只进菜单栏。
- 回归测试 `macos/scripts/test_frame_pump.sh`：本机起一个 WebSocket 服务，把主线程占住 3 秒，期间的两个 PING 都要马上有 PONG、期间到的帧事后按序在主线程处理；对照组用原来的写法，同样条件下 PONG 要等主线程空出来。

## 没做的

- Mac 主线程被占满时，应用层的 ping、命令的执行和回结果仍要等主线程（原生端的执行模型），这里只保证它不被误判成不在线、在途命令不被提前收掉。
- 主线程长时间被占时，期间到的帧在内存里排队，没有上限。
- `test_frame_pump.sh` 靠真实计时，没有接进 CI（跑 CI 的机器负载高时可能误报）。
- 「没响应」没有单独的界面状态。
