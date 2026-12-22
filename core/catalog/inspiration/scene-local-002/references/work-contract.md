# 工作契约

输入是推理题、参考答案和模型回答；输出是解题准确率、逐样本判定和错误样例。题目与回答的产生不属于本评分器的职责，调用方负责固定样本版本并保证记录来源已获准使用。

每条 JSONL 记录必须包含唯一非空 `id`、`question`、`gold_answer` 和 `prediction`。`status` 可为 `success` 或 `failed`；失败记录须用 `error` 说明原因。预测只从 `####` 之后解析；gold 独立传入，可为纯数值或带 `####` 的答案字符串。可选 `model` 与 `elapsed_ms` 用于记账，不代表已验证身份或性能。

报告保留输入记录数、正确数、有效评分分母、incorrect、failed、missing、invalid 与逐样本证据。缺少回答为 missing；显式调用失败为 failed；回答没有合法最终答案标记为 invalid。准确率为 correct / scored，分母不包括 failed、missing 或 invalid，并且报告始终列出这些数目。

该评分契约复用 GSM8K/lm-evaluation-harness 历史任务的最终答案抽取和 exact-match 思路，不把历史样本或成绩当作当前集成证明。通用多跳问题的 fixture 格式尚未确认。
