# 具身控制试验场

用于准备或核对 Matrix-Game 3.0 的动作条件世界模型实验。输入是获授权的环境初态、行动计划、上游接口审计和逐次运行记录，目标交付是控制结果与基准测试记录。目前只实现本地静态预检，真实评测与 demo 处于 blocked/research_only。

## 冻结比较单位

- 将候选、冻结 manifest 哈希和完整运行配置哈希绑定为一个实验单位，只在 `wm_action_intervention` lane 内比较。
- 固定初始图、prompt、checkpoint、源码与依赖版本、种子集合、重复次数、采样参数、精度和资源预算，只改变键盘动作条件。
- 按 `references/work-contract.md` 检查输入及再分发许可。缺少授权固定输入或独立未来状态与事件标签时，保留缺项并停止正式评测。

## 核对四种动作与源码

- 对 forward、left、right、no_op 分别固定 `w`、`a`、`d`、`q`。每轮先输入鼠标 `u` 再输入键盘键，鼠标向量始终为 `[0, 0]`。
- 核对第一轮动作重复 57 帧、后续每轮 40 帧。它们是条件张量帧数，不是已测得的视频长度或动作正确率。
- 使用本包脚本检查调用者提供的真实计划和审计文件。传入 `--source-root` 才会读取源码并比对哈希，没有源码时必须显示 `not_checked`。脚本从不导入上游代码或启动模型。

```sh
python3 -I scripts/check_action_plan.py --plan /approved/plan.json --audit /approved/audit.json --source-root /approved/source --output /new/preflight.json
```

- 仅研究占位计划时加 `--allow-template`，检查输出中的 `unresolved_controls`。退出码 0 只代表静态结构检查完成，不能解释为模型或设备验收通过。输出路径必须不存在，重跑时指定新的报告文件。

## 留存可复核证据

- 在真实运行前冻结独立状态或事件判据、评分器版本和预期分母。排除 Qwen3-VL 和 V-JEPA 参与候选、基线、裁判或标签生成。
- 在独立调度及运行授权后，按每个初态、seed、重复编号和动作记录命令、版本、stdout、stderr、输出哈希、退出码、耗时和硬件资源。先确认双 GPU 资源及 GPU0 空闲，本脚本不作资源探测。
- 逐 rollout 保留判据结果、失败、缺失、分母与回放证据。图像不同、视频在动、历史 smoke 可播放都不能判定动作遵循正确。离线结果不能冒充真机闭环控制。
- 将预检输出的 `result_record` 留在 `not_run`，它只是待填字段清单。真实运行与独立评分发生后才由负责运行的组件创建正式记录。

## Available connectors

- 使用本包 Python 标准库脚本完成离线静态预检，不需要网络连接器。
- 保持 Familiar 市场 runner、模型路由和专用评分器为未接入。当前没有真实 Familiar `run_id`，Run 与 Show 均禁用，不能录制或生成 demo GIF。

## Alternatives for better results

- 优先补齐经许可的固定初态、可读取源码快照、独立标签和专用评分器，再复用 Core 的评测执行入口进行远端实验。
- 只有历史视频时，交付方法来源和明确缺项，不给出基准分数。若控制变量或预测跨度不同，单列条件并限制结论范围。
