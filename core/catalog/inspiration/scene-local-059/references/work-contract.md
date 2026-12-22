# 输入与输出契约

## 工作目标

本包帮助组织可重复的模型评测与热评审。它产出可复用方法和针对调用者提供的逐样本记录的评分报告，不产出模型调用，不把模板或既有历史结果表述为当前实测。

## 输入包

评分脚本接受 UTF-8 JSON，根对象使用 `format: "hot-review-records.v1"`。`evaluation` 包含冻结的 `id`、`version`、`rubric_version`、`repeats`、`sample_set`、独立期望结果状态和 `tasks`。每项 task 是一个固定样本/任务对，记录包内 `input_ref` 和输入 SHA-256；样本集 SHA-256 按任务顺序计算清单 `[{"id": task_id, "input_sha256": input_hash}]` 的 UTF-8、无空白、键排序 JSON。脚本逐项验证输入文件和清单哈希。

`sample_set` 还记录来源、版本与 `permission_status`。非测试输入的许可状态须为 `private_authorized` 或 `public_authorized`；未知许可的记录不得评分或送往外部服务。`test_only: true` 只允许边界测试输入，输出会明确标成合成测试，永远不能满足发布闸门。

`tasks` 每项有唯一 `id`、正数 `weight`、至少一个 `objective_checks` 或 `rubric` 项、`input_ref` 和 `input_sha256`。输入文件必须是评分包内普通文件且哈希相符。客观检查支持 JSON Pointer 的 `equals`、`required` 和 `type` 操作。Rubric 项有唯一 `id`、正数 `weight` 与正数 `max_score`。修改任务、样本、期望值或 rubric 后必须递增对应版本并重算样本集哈希。

`models` 列出唯一的 `id`、模型版本、路由、prompt 版本，以及包内 prompt 和模型配置文件的引用与 SHA-256。`runs` 记录模型、重复序号、开始/结束时间及真实运行状态。逐样本记录放在 `task_results` 中，状态为 `complete`、`failed` 或 `missing`。完成记录必须有 `output` 或包内相对路径 `output_path`，人工评分必须对每个 rubric 项提供范围内的分数和非空理由。证据引用用包内相对路径及 SHA-256；不要写绝对路径、凭据、个人信息或未经授权的内容。

输入中的 `failed`、缺行或 `missing` 都会留在预期分母中。重复的 run 或样本键、越界评分、未知任务、路径越界、链接路径、哈希不符和无许可记录均会阻止形成可信评分。

## 输出报告

报告记载输入评测版本、样本集和许可状态；每个模型的预期/完成/失败/缺失/无效样本数；计划分母与完成样本分母上的加权得分；逐任务分数、客观检查、人工理由与证据引用；重复运行的均值、最小/最大值与范围；未满足的边界条件。计划分母得分把未完成样本计为零并显式标注，完成样本得分则只描述已完成子集，二者不可混称。

脚本输出只作为本地导入或算法核验，不生成 `run_id`。Familiar 运行标识始终为 `null`，直到真实 Familiar runner 返回它。没有获得许可的公开夹具、独立期望结果和共用 runner 时，`publish_state` 保持 `blocked`，Run/Show demo 都关闭。