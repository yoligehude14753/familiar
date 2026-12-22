# 数学推理评测台

## 固定输入与评分口径

- 你先冻结题目集版本、稳定样本 `id`、参考答案、模型回答和评分规则。每行 JSONL 包含 `id`、`question`、`gold_answer` 与 `prediction`。可选 `status` 为 `success` 或 `failed`，失败行可附 `error`。模型回答和参考答案分开传入，不从题目或推理过程推断 gold。
- 你只把 `####` 后第一个完整数值当作预测答案。标记不存在、标记后没有合法数值或输入格式不合法时，样本标为 invalid，不从推理文本中搜寻其他数字补分。
- 你只对抽取答案应用允许的格式规范化：移除数值外围空格、一个 `$` 货币符号、合法千位逗号和数值末尾句点，再用十进制数值精确比较。分数仅针对已成功且 gold、prediction 均有效的样本。

## 逐样本评分与汇总

- 你运行 `python3 -I scripts/evaluate_math.py --input <records.jsonl> --output <report.json>`。脚本拒绝重复/空 id、缺题目或缺 gold、非法状态及格式错误的 JSONL。它不调用模型、网络或共用评测 runner。
- 你检查每条报告证据中的样本 id、解析状态、判定、规范化数值和原因。报告分别给出总数、已评分正确数与分母、incorrect、failed、missing、invalid。accuracy 只用正确数除以有效评分分母，未评分项不得静默算对或算错。
- 你把本地自检和正式数据运行区分开。边界测试可使用临时原创的内存记录，但不能作为公开 fixture、模型实测或 Familiar run。

## 复核来源和发布门槛

- 你将 GSM8K harness 历史运行仅作为任务定义、评分口径和记录结构的参考。历史输入、few-shot 内容、逐样本结果、私有适配器和日志均不复制进本包，也不据此宣称本次集成或模型通过。
- 你在引入真实样本前确认数据集和每项输入、输出的使用及再分发授权，并完成去标识化和独立期望结果审核。授权未知时停用公开 demo，不以公开可见替代许可。
- 你只在 Core/Familiar 共用 runner、获准公开夹具、独立期望结果和本版本真实运行都通过后才开放 Run。Show 只能使用同版本真实 Familiar run 的审核录屏。当前缺少这些条件，不生成 GIF。

## Available connectors

- 本包只提供 Python 标准库本地评分脚本，不连接模型或外部服务。Familiar 共用 runner 尚未由 Core 提供。当前 `run_id` 为 `null`，Run、Show 和发布保持阻塞。

## Alternatives for better results

- 若任务答案不是单个数值，先明确并实现有独立测试的答案解析与等价规则，不要退回从推理文字中任意取数。若需要模型生成回答，先使用获准的执行入口将回答保存为 JSONL，再把文件传给评分脚本。脚本自身不会发起模型调用。
