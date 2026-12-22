# 指令遵循检验器

## 冻结样本与规则

- 你先固定样本文件版本、每条记录的稳定 `key`、提示词、规则 ID、`kwargs` 和评分口径。输入样本与回答分开保存，按 `key` 配对，不以提示词配对，因为不同样本可能复用相同提示词。
- 你在读取材料前核对来源、用途、许可和去标识状态。许可未知的私有记录不能复制到公开包、发往外部模型或作为公开示例，你先停下并记录缺项。
- 你仅使用本包脚本明确支持的机器可判规则。缺少规则参数、输入与 `kwargs` 数量不一致或出现未知规则 ID 时，脚本拒绝产生评分报告，不猜测默认规则。

## 对齐回答并评分

- 你运行 `scripts/evaluate_ifeval.py --inputs <samples.jsonl> --responses <responses.jsonl> --output <report.json> --evaluation-id <id> --evaluation-version <version>`。输入 JSONL 每行包含 `key`、`prompt`、`instruction_id_list` 和等长的 `kwargs` 列表，回答 JSONL 每行包含 `key` 和 `response`。同一条样本的全部规则必须通过才算严格通过。
- 你检查脚本报告中的样本覆盖、重复键、未知规则、空回答和每条 checker 结果。没有回答的样本仍保留在固定分母中并按失败计，不因失败样本减少分母。
- 你分别报告规则通过数、严格通过题数、固定样本总数和通过率，并保留失败原因。`run_id` 在本地运行中为 `null`，本地算法检查不是模型实测，也不是 Familiar 运行。

## 复核边界并交付

- 你手动复核 checker 边界和输入版本，区分逐条约束通过与整题严格通过。若规则不能机械验证，你标记为不支持并停止评分，不以语言模型判断替代确定性判分。
- 你只有在输入、独立期望结果、逐项公开许可、共用 runner 和真实运行均通过核验后，才开放 demo 或录制展示。当前没有获准公开夹具或 Familiar runner，因此不得宣称已集成、已实测或已具备公开 demo。

## Available connectors

- 本包提供本地 JSONL 评分脚本，不调用模型或外部服务。Familiar 共用评测 runner 尚未接入，公开夹具与独立期望结果缺失，`run_id` 为 `null`，Run 与 Show 保持阻塞。

## Alternatives for better results

- 若输入含重复提示词，你仍使用唯一稳定 `key` 配对。若关键、缺失或重复键阻止结果可信，你先修复输入清单再重跑。若需要检查不支持的规则，你先扩展并测试对应 checker，不能把它改写成主观判分。
