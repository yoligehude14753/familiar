# 输入与输出契约

本包只适配 Matrix-Game 3.0 的 `wm_action_intervention` 静态准备步骤。输入与现有 `embodied-ctrl-v1.matrix-game3-action-plan.v1` 兼容，接口审计使用 `embodied-ctrl-v1.matrix-game3-interface-audit.v1`。不另造执行引擎，不连接设备或模型。

## 本地命令

在包根目录运行 `python3 -I scripts/check_action_plan.py --plan <PLAN> --audit <AUDIT> --output <NEW_REPORT>`。可选 `--source-root <SOURCE_ROOT>` 和研究用 `--allow-template`。PLAN、AUDIT 和输出是显式路径，不根据计划的 `upstream_audit` 自动读额外文件。输出目录须已存在，输出文件须不存在。退出码 0 是静态完成，2 是格式、内容或文件哈希错误。模型是否执行与该退出码无关。

## 计划字段

计划必须提供 `plan_id`、schema_version、candidate_id=matrix-game-3.0、track=world_model、lane_id=wm_action_intervention、state=template 或 frozen、sole_variable_under_test=keyboard_action_sequence，以及 protocol_exclusions。Qwen3-VL 与 V-JEPA 必须是 excluded_from_all_roles。

interactive_input 固定 stdin_line_order=[mouse_key, keyboard_key]、canonical_mouse_key=u、canonical_mouse_vector=[0,0]。action_variants 恰好包含 forward、left、right、no_op。各自 keyboard_sequence 长度等于 num_iterations，分别重复 w、a、d、q，keyboard_vector 依次是 [1,0,0,0,0,0]、[0,0,1,0,0,0]、[0,0,0,1,0,0]、[0,0,0,0,0,0]。不接受变体私有控制参数。

frame_contract 的 num_iterations 是 1 至 10000 的整数，后一个上限只限制本地报告大小。first_iteration_action_frames=57，subsequent_iteration_action_frames=40。动作条件总帧数为 57 + 40 × (num_iterations - 1)。不把这个数解释为输出视频帧数。

frozen_controls 包含 initial_image 的相对路径和 sha256、prompt 的 text 与 UTF-8 sha256、非负整数 seed、checkpoint_revision、source_snapshot_sha256、size、正整数 num_inference_steps、正有限数 sample_shift 和 sample_guide_scale、vae_type、0 至 1 的 lightvae_pruning_rate、attention_mode、precision_policy，以及 gpu_allocation={physical_gpu_ids:[0,1],requires_gpu0_idle:true}。image 路径相对于计划所在目录且不得越界。实际只读字节哈希，不打开图像解码器。checkpoint_revision 等身份字符串仅核对非占位，不验证其真实性。

repetition 提供非空且无重复的非负整数 seeds，必须包含 frozen_controls.seed，以及正整数 repetitions_per_variant。四种动作共享同一控制对象和 seed 集合。planned_rollouts 为 4 × seeds 数 × repetitions_per_variant。实际生成 seed 的展开及执行由未来运行组件负责。

模板必须显式加 --allow-template。缺少冻结参数会列到 unresolved_controls，不能提升为已冻结。declared frozen 的计划缺任何上述控制会直接拒绝。source_snapshot_sha256 只核对格式，当前没有源快照归档及其规范化算法，不能把该字符串视为已验证快照哈希。

## 审计与源码

审计必须提供完整交互映射和 upstream.files，每条有不越界的 relative_path 与小写 64 位 sha256，路径不能重复。至少包括 generate.py、pipeline/inference_interactive_pipeline.py、utils/utils.py 和 wan/modules/action_module.py。给 source-root 后，对审计全部列出的源码文件逐一读取哈希，不执行源码。不给时 source_check.status=not_checked。hash_verified 仅表示本次读到的文件匹配调用者提供的审计，不能替代可信来源、源码审查或许可结论。

JSON 拒绝重复键、非有限常数与非对象根。动作和计数拒绝布尔值替代整数。输入、源码和输出路径拒绝符号链接。

## 静态报告

报告保存动作 stdin 序列、条件帧数、计划与审计原始字节哈希、实际核验源码文件数量、未解决控制和逐项 blockers。result_record 始终是 not_run，run_id=null、metrics=[]，所有实测字段为空。

正式结果还必须由真实执行者记录 frozen manifest/config 哈希、源码与 checkpoint 精确版本、依赖锁、种子与重复号、开始结束时点、命令、stdout/stderr、退出状态、硬件和资源、输入输出哈希、评分器与独立标签版本、逐样本判据、指标分母及失败或失效原因。当前脚本不导入运行记录、不判动作正确、不承诺正式 result schema 兼容。

许可、固定输入、独立标签、专用评分器、GPU 空闲、运行授权、市场 runner 和实际运行证据都不能从计划文件推定，报告始终 publish_state=blocked/readiness=research_only。本包未接入 Mac、网页或 Android 的任务入口。
