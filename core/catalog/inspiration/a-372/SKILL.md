# AI应用评测台

适用于已有模型/应用执行入口、固定样本和声明评分规则的应用级评测。先核对夹具授权和输入/目标/规则版本，缺任一项时只报告不可评估，不推断通过。

输入为被测模型或应用、样本和参考答案（或评分规则），以及逐样本真实调用记录。输出为逐项调用结果、分开的自动评分与人工裁决、指标分母、失败/缺失原因和可回放证据引用。只提供日志或汇总分数不满足输入契约。

## Bind versions and permissions

为一次评测绑定 evaluation ID、样本 ID 与输入版本、目标模型/应用版本、任务版本、评分规则版本和运行时间。确认每个输入及证据的使用权限。公开可读不等于可再分发，授权未知时 `--fixture-authorization` 保持 `unknown`，结果会被阻塞。

## Call the target and keep every sample

逐样本调用被测模型或应用，作答时不读取参考答案。把真实回答写成 `responses.jsonl`，每行 `{"id", "response"}`。调用失败写 `{"id", "status": "failed", "error"}`。不得从参考答案文件复制回答，不补写未发生的调用。

## Score automatically, adjudicate separately

运行 `python3 -I scripts/score_qa.py --questions <questions.jsonl> --gold <gold_answers.jsonl> --responses <responses.jsonl> --output <records.json> --target-id <模型或应用> --target-version <版本> --evaluation-id <ID> [--fixture-authorization authorized]`。它按 SQuAD 式规范化（小写、去标点和冠词）计算 `exact_match` 与 `token_f1`（阈值默认 0.5），只读本地文件，不调用模型。没有回答的样本记为 missing，失败调用记为 failed，缺参考答案记为 candidate_not_evaluable，全部留在分母里。

自动 `exact_match` 未通过的成功样本标 `human_review_required=true`，人工裁决保持 `pending`。人工裁决只能由人填写 `human_adjudication`（status、rationale、evidence_refs），模型不代填。

## Report the actual denominator

运行 `python3 -I scripts/evaluate.py --input <records.json> --output <report.json>`。报告列出样本数、成功、失败、不可评估和缺失数，各指标 pass/fail/not_scored/missing，以及人工裁决 pass/fail/pending 计数，不合并成单一分数。存在待人工裁决项时状态为 `incomplete`，缺版本、授权或证据时为 `blocked`。

## Available connectors

脚本只用 Python 标准库读取本地 JSON/JSONL。模型调用由运行本技能的对话模型或调用者自己的应用入口完成，脚本不发起网络请求。

## Alternatives for better results

答案不是短文本时（长文生成、代码、多轮对话），先定义并测试专用评分规则再接入 `evaluate.py`，不要用 token F1 硬套。若只有历史报告，先找回逐样本原始记录再导入，不从汇总数字反造样本。
