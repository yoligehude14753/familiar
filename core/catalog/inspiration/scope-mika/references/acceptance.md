# 验收条件

本契约区分 Mika 报告的执行字段与目标 App 独立读回，前者不能替代后者。

1. `doctor` 返回连接成功且 `api_version` 为 1 后才能提交。doctor 不证明模型配置、目标 App 权限、登录状态或任务能力。
2. 提交必须返回与预先保存 request UUID 一致的 task ID。回执丢失、exit 4、ID 不符时标记结果未知，不重放写入；优先用同设备查询原 ID。
3. status 和 wait 请求必须返回相同 task ID。状态属于 `starting`、`queued`、`running`、`paused` 时仍未结束；`waiting_for_answer` 和 `waiting_on_phone` 必须由用户决定或本人处理，不视为成功。
4. 只有 `done` 是成功候选。`failed` 和 `cancelled` 不能报告成功。`done` 的 `verified` 字段缺失或不为 true 时，远端验证状态为 unknown/false，不可扩大为目标 App 写入成功。
5. 业务验收要求将 Mika 结果与目标 App 真实读回逐项比对。当前适配器不会访问目标 App 做独立读回，故 `acceptance_passed` 一律 false，catalog 不可发布。
6. task ID、goal、授权文件、设备标签和目标必须可追溯。公开录屏只能绑定同一技能版本、授权 fixture、实际任务 ID 和验收记录。无录像时保持 null，不用静帧拼成 GIF。

## 当前覆盖范围

独立测试只验证精确研究记录提取、缺素材维持 blocked、任务 ID/状态边界校验、目标绑定授权字段、未知状态与 token-free 静态约束。测试不访问手机、不提交模拟任务、不伪造 task API 响应为真实运行证据，也不证明 Familiar 集成或目标 App 写入。

## 真机运行记录

每次真机实跑在 `evidence/<device-run-日期>/` 下保留：goal 原文、授权 JSON、适配器每一步的报告（run → status/wait，`previous_sha256` 串起来）、同一 task ID 的上游终态原文和 `summary.json`。`summary.json` 写明设备标签与系统版本、doctor 结果、每个 task ID 的观测序列、终态、`verified`、失败原因、独立读回结论与 `acceptance_passed`。只放测试用的 goal 与回答，含私人消息、账号标识、token 或模型 key 的内容不进包。真机记录不是 Familiar 运行，`catalog.json` 的 `evidence.run_id` 仍为 null，只在 `unverified_fixture.run_evidence` 指向它。
