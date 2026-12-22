# 输入与输出契约

## 工作目标

本包用机器可判的规则检查指令遵循，输出每个样本的逐规则结果、严格通过状态和固定分母通过率。它不调用模型、不创建 Familiar run，也不把历史回答当成本次测量。

## 输入

`--inputs` 接受 UTF-8 JSONL，每行是一个样本对象，包含唯一 `key`（非空字符串或整数）、`prompt`（字符串）、`instruction_id_list`（非空规则 ID 数组）和 `kwargs`（与规则数组等长的对象数组）。样本集标识和版本通过 `--evaluation-id`、`--evaluation-version` 显式传入并写入报告。样本按 `key` 配对，提示词可以重复。

`--responses` 接受 UTF-8 JSONL，每行包含 `key` 和 `response` 字符串。响应键不得重复或多出输入键。缺少的响应会作为缺失样本保留在分母中；空白回答作为失败样本保留。未知规则 ID、重复输入键、非法字段或不匹配的规则参数会拒绝整次评分。

脚本支持 `keyword:existence`、`keyword:frequency`、`keyword:forbidden_words`、`length:number_words`、`length:number_paragraphs`、`length:nth_paragraph_first_word`、`content:number_placeholders`、`content:postscript`、`format:number_bullet_lists`、`format:json_format` 和 `punctuation:no_comma`。段落数量规则依上游分别按 `***` 分隔符和双换行分段；句子计数未移植，因为它依赖外部句子 tokenizer。关系参数只接受上游规则支持的 `less than` 与 `at least`；规则所需参数必须显式提供，不调用任何随机默认值。

## 输出

`--output` 写出 UTF-8 JSON 报告。报告保留输入提示词、配对回答、评测标识和版本、生成时间、checker 版本及逐项结果。`sample_count` 是输入样本数，`strict_pass_count / sample_count` 是严格题目通过率的固定分母口径。报告同时给出规则级通过数、样本状态、每条检查及失败说明。缺失或空回答对每条规则均记失败。

报告的 `run_id` 固定为 `null`，`familiar_integrated` 为 `false`，`publish_state` 为 `blocked`。输出中不包含原始私有样本以外的新模型调用记录。运行时的脚本参数和报告路径由调用者提供。
