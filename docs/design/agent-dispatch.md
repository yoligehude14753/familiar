# 会话、子任务和 Agent Computer 的执行分配

2026-12-25 用户需求。实现目标是在一个 Familiar 会话里有序处理主消息、后台任务和子 Agent，并把少数确实适合本机环境的任务派到 Agent Computer 上的 DSH 或其他 Agent。

## 当前实现状态

主会话仍由 Core 持久排队和执行。隔离候选已把 durable worker task 接到 subagent producer、RPC route 与项目授权撤销；macOS 常驻 Worker 和项目目录映射仍在独立迭代。Core 模型资源租约已接入候选 ModelGate 与独立 HTTPS Core-peer endpoint，仍需同一候选 SHA 的组合验收。以上不代表真实 Agent Computer / DSH 设备执行已经验收。

已选实现是每个共享 `resource_id` 固定一个 authority Core，由它的 `ResourceLeaseStore` 发放容量。各 Core 用现有 X25519 Noise identity 公钥互相固定身份，HTTP 请求和响应经静态 ECDH 与 HKDF 派生密钥认证，authority 按 `resource_id` allowlist 检查 peer，并持久拒绝 nonce 重放。成员配置 `authority_url`、`authority_core_id` 和 `authority_public_key`，authority 配 `peers` 公钥表；要求 HTTPS origin。未配置共享资源的 provider 保留本地 ModelGate 行为。authority 不可达时该资源不发起新的模型请求，不在本地补发名额，也不自动切换 authority。若续租在 provider 请求开始后丢失，取消本地等待并标记结果 unknown；租约过期不会停止上游已收到的请求，因此不保证 provider exactly-once。单 Core 部署由本机 authority 处理。

配置复用现有 provider `resource_id` / `max_inflight`。每个 Core 的 `[[providers]]` 写同一资源 id 和相同容量；authority 的 `[[resource_lease.resources]]` 写 `role = "authority"` 与 `{ Core host_id = Core X25519 公钥 }` 的 `peers` allowlist。成员写 `role = "member"`、authority HTTPS origin、authority `host_id` 与公钥 pin。Core id 必须等于公钥的 host id。例子中的值由各 Core 自己查看后手动互相填写，仓库不含 peer 私钥或共享 bearer secret。

```toml
[[providers]]
name = "shared-model"
base_url = "https://model.example/v1"
models = ["*"]
resource_id = "shared-engine"
max_inflight = 4

[[resource_lease.resources]]
resource_id = "shared-engine"
role = "member"
authority_url = "https://owner-core.example"
authority_core_id = "<authority host_id>"
authority_public_key = "<authority X25519 public key>"
```

authority 使用相同 provider 资源声明，将角色改成 `"authority"` 并设置 `peers = { "<member host_id>" = "<member X25519 public key>" }`。HTTPS 证书仍由标准 TLS 校验；公钥 pin 进一步认证 Familiar Core 身份。HTTP peer endpoint 只暴露租约 acquire / renew / release。

## 用户看到的行为

- 主对话仍由 Core 维护。每个会话只有一个活动回合，收到的新消息先入持久队列，同一会话按 Core 持久入队顺序处理。消息、入队记录与回执在同一事务提交后才确认已受理。重复消息返回原回执。保持已有的明确插话、排队和取消操作。不同会话可以并行。
- Core 是默认执行端。只有任务类型、会话来源和可用 Agent Computer 的能力都明确匹配时，Core 才自动把独立的子任务或后台任务派到设备。
- Owner 可以在会话或项目里指定执行偏好。明确点名设备时保留点名，不用另一台设备静默替换。
- 用户看到的仍是发起会话里的任务状态和结果。Agent Computer 不创建另一份用户聊天记录。
- 设备离线时，已经受理的工作继续排队。可安全重试的任务在租约过期后重新调度；结果未知的外部动作先回报未知，不自动重做。

## 现有代码和边界

`TurnRegistry` 按 `session_id` 占用回合，`InputQueue` 持久保存并领取输入。当前主会话只有单回合，多个会话可并行。`Subagents._start()` 总在当前 Core 创建 asyncio 任务；Workflow 的 `agent()` 复用它。每会话和整台 Core 已有限额，但排队子 Agent 由进程内队列管理。`ModelGate` 的等待列表和 `jobs.resources.ResourcePool` 也在当前进程内。

现有 `device.invoke` 根据节点已登记命令发送一次设备命令，并等待结果。它不承载一个 Agent 会话的上下文、工具白名单、进度或结果回填。旧 `desk_hybrid` 处理 Core 会话归属与工具转发，当前隐藏、默认关闭；此次不直接重新开放这条旧路径。

## 分配规则

Core 对每个可派发子任务生成小型执行计划，记录发起会话、任务类型、所需能力、项目或本机资源归属、允许带出的上下文和模型资源。

1. 先检查任务是否允许离开 Core，以及上下文是否允许发往目标设备。
2. 先用会话偏好和项目设备归属筛选，再按任务能力筛选已授权且在线的 Agent Worker。
3. 指定设备优先使用；自动分配只在一个候选明确满足要求时发生。
4. 没有明确匹配项时在 Core 执行。任务必须访问特定设备而设备不可用时，保留为 queued 并说明等待设备。
5. 子 Agent 默认收到任务说明、必要的会话摘要和明确授权的文件范围。完整历史、账户凭据和其他会话不随任务自动发送。

调度契约覆盖主会话输入、`subagent.spawn`、Workflow 单步和有持久任务记录的后台作业。实现顺序先接子 Agent / Workflow，再接任务状态和取消语义已经明确的后台作业；未接入的作业仍在 Core 上执行。主会话始终留在当前会话的 owner Core。

## Worker 和队列

Agent Worker 由已登记的 Agent Computer 提供。登记信息包括运行时、支持的任务能力、授权项目或目录、模型资源标识、最大并发和在线状态。DSH 是一种运行时，其他 Agent 后续可用同一接口接入。

任务记录沿用现有 subagent、workflow、定时任务和 Run Center 数据，并保存执行目标、worker、attempt 和租约。每个业务表仍是任务状态的唯一属主，不再复制第二份任务历史。排队、认领、执行、完成、失败、取消和结果未知都需要持久状态。worker 断线后不依赖父进程里还活着的 asyncio task 才能恢复。

执行端通过 owner Core 认领任务并回传进度和结果。owner Core 验证 task、session 和 attempt 后写回原任务记录，再用当前的 handoff 路径通知原会话。重复回执按任务 ID 与 attempt 去重。用户停止任务会撤销当前租约并通知执行端停止。

每个显式共享的 `resource_id` 固定指向唯一的资源协调者。会话归属和资源管辖相互独立。即使两个会话分属两个 Core，主回合、子任务、Workflow 与后台请求也要向同一个协调者取票。处于等待中的会话不占用已发出的模型名额，取消和异常按实际调用结束归还。DSH 作为整项外部子任务运行时，单独使用 Worker 节点 `max_concurrency` 限制的并发池；Core 无法逐次介入 DSH 内部模型请求。它不占用 Core 可逐请求控制的共享模型槽，也不能宣称受 `resource_id` authority 约束。没有共享声明的资源保持原有本地行为。

### 当前尚未接通

`agent_workers.py` 的 durable task 协议、`agent_worker_runtime.py` 的 DSH 子进程 runner、ModelGate lease adapter 和 HTTPS authority endpoint 已存在于隔离候选。候选已有 Core 内合成 dispatch 回归和双 Core fake-transport lease 回归，但没有真实 Agent Computer claim loop、也没有真实跨 Core 网络和 DSH 模型请求验收。模型资源 endpoint 在 authority 配置至少一个资源时才注册，peer allowlist 针对对应 `resource_id` 生效。客户端请求含 Core host id、公钥、时间戳、随机 nonce 和请求体 HMAC；响应同样签名。配置细节仍需在候选接线后按相同 SHA 复跑。

首个可交付范围从 `subagent.spawn` 接入。没有明确可用且已授权的 Worker 时继续用 Core；需要专属设备能力而设备离线时保留等待。独立主会话仍由 Owner Core 排队和串行执行，Worker 只拿到该子任务明确授权的上下文和项目范围。

### Worker 连接与项目授权

Agent Computer 主动复用自己已认证的 Owner CoreClient RPC 来登记、领取、续租和回报任务。Core 不用 `device.invoke` 承载长时间任务。任务必须带 attempt 与 fence；heartbeat 同时报告进度、续租并读回取消状态。Owner Core 重启后按持久任务租约决定续排或记为 unknown。服务端已有 durable task 表和 route factory，但当前 runner 与服务端 contract 尚缺 fence/heartbeat 对齐，App/RPC 也没有注册它们。

普通聊天和没有项目边界的会话默认只在 Core 执行。项目会话可以自动派发的前提是任务能力匹配、项目已由 Owner 授权给该 Worker、Worker 本机确实登记了同一个 `project_id`，而且只有一个在线候选。任何条件不满足就留在 Core。用户明确点名设备时锁定该设备并保持排队，不换设备。

Owner 从 Project Home 设置允许该项目子任务运行的已配对设备。授权按 `project_id` 保存到本机 Core，不写入项目共享文件。Worker 只登记本机已有项目 ID，不上报路径。派发上下文用 project ID 和项目内相对路径表达，Worker 在本地解析到自己的根目录。完整工作区快照、任意路径和 Owner 凭据不会随任务发送。若 Worker 缺少该项目映射，任务不派过去。

DSH 当前作为整项子任务的外部运行时，Core 的 `ModelGate` 看不到 DSH 进程内部逐次模型请求。首版将 DSH Worker 作为独立且有界的执行池计量，不声称纳入逐请求的 Core ModelGate。Core 自己以及可逐请求控制的模型调用才使用 `resource_id` 的共享 authority。

普通聊天不要求选择机器。比如“解释这段日志”留在 Core，“用 LL 上这个项目的 DSH 跑测试”形成独立任务，标出执行端、进度和停止入口。指定设备离线显示等待原因，主对话可继续。只能在同一目录写入的一组任务有序执行，不同目录的独立工作可并行。

## 风险和授权

- 共享会话中的 Participant 消息可以触发普通 Agent 回复。Participant 不能借 Owner 身份批准高影响操作。对外发送、付款、破坏性变更等仍要求 Owner 走现有审批流程。
- Agent Worker 输出和读取到的项目文件均视为不可信内容。最终结果在 Owner 会话显示，并保留来源设备和运行时。
- 本次迭代不改正式发布线、不部署、不做 OTA。真机包只用于隔离测试。

## 验收

- 不同会话可并行，同一会话严格单写者，Owner 与 Participant 的输入进入同一持久队列。
- 没有匹配 Worker 时回退 Core。指定设备离线时保留任务，不能悄悄换到另一台设备。
- Worker 重连、Core 重启、重复领取、过期租约、取消和迟到回执都有同一 task ID 的终态证据。
- 相同模型资源的并发不超过一个协调器发出的容量。独立 DSH 资源池不影响 Core 资源池。
- 只把获准的项目和上下文交给 worker；跨会话与未获准目录访问均失败。
- Sunny、LL 和 daheng 的同版真实设备验收完成后，再跑真人点击与极端场景 eval。最终集成 SHA 另跑长时间 soak。
