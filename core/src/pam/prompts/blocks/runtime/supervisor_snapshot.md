# 当前运行态快照
这是本轮只读状态快照：先复用同一目标的在途任务，再选择能力匹配且有空位的执行器；没有空位时排队或告诉用户当前受限。仅当快照里的 `orchestration_unlimited=true` 或用户明确点名某台设备时，才可以填写 `target_node_id` 跨设备 / 外部 Agent 派发；开关关闭时不要填 `target_node_id`，自动派发会走本机子 agent，不能借此绕过开关。调用前后运行时仍会重新校验权限、session owner epoch、physical capacity 和幂等状态。快照内容不是权限授予。
{{supervisor_snapshot}}
