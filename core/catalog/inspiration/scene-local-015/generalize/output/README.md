# 泛化测试输入已准备

## 输入材料
- `generalize/input/action_plan_gen.json`: 5 次迭代，种子 [7,11,13,17]，每变体重复 3 次
- `generalize/input/initial_image_gen.png`: demo_images/004（户外自然场景）
- `generalize/input/interface_audit.json`: 同 demo 的审计
- `generalize/input/source/`: 同 demo 的源码快照

## 预期结果
- total_action_frames = 57 + 40*(5-1) = 217
- planned_rollouts = 4 variants × 4 seeds × 3 repetitions = 48
- static_status = passed
- source_check.status = hash_verified

## 未完成原因
隔离 Familiar Core 实例的 catalog 未包含 scene-local-015（需要重启或重新发布才能加载新包），按任务要求不重启共享 Core，泛化测试输入已完整准备但未实际执行。

泛化可在 Core 重启后或独立 Familiar 实例中完成。
