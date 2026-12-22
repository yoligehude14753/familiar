# 模型基准成绩册

使用者提供结构化原生结果和证据根目录时，运行 `python3 -I scripts/gradebook.py --status <status.json> --evidence-root <evidence-root> --output <private-report.json> --markdown <private-report.md>` 导入已完成记录。`--input` 接受 `benchmark-gradebook-input.v1`，可逐项绑定选择集哈希、原生指标 JSON Pointer、单位和版本。脚本只汇总及检查，不运行模型、不运行上游评分器，也不创建 Familiar run。现有历史材料许可未知，不能用于公开示例。

## 冻结选择与版本

对齐模型 ID 和路由、运行时点、任务版本、每项选择集版本及 SHA256、原生 evaluator 名称与 revision。把每项 metric 的范围、值、分子、分母、单位和证据 JSON Pointer 明确绑定到原生结果。分母指向选择记录中的集合或原生计数。缺失版本、分母、证据或权限都保留为阻塞，不从文件名、路径、相邻字段或历史汇总推断。

## 导入和口径校验

对每个 benchmark 单独报告 selected-native、success-only、partial-selection 或 diagnostic 范围。保留任务数、HTTP 请求数、完整 SSE 数等各自单位，只有字段确有该含义时才填计数。null 不替换成零或完成子集分数。原生 0 分仍是有效值。只有结构化结果字段与 metric 绑定一致时才称字段匹配。历史摘要声明单独保留。BFCL 的 CSV 列歧义不靠普通列号修复。

## 汇总与停点

运行脚本得到私有 JSON 和 Markdown 报告，逐项检查范围、指标分母、阻塞和可回放引用。报告不合并总分、不做归一化或跨基准加权。输入证据缺失、哈希冲突、native 结果与摘要不符、许可未知或执行入口未接入时，维持 blocked。本地导入检验不等于模型评测、Familiar 集成或公开演示验收。

## Available connectors

没有已接入的 Familiar 市场 runner、模型服务、数据集连接器或公开材料许可记录。脚本仅读取调用者指定的本地 JSON 文件。不得声称已运行模型、复评上游结果、具备公开再分发许可或创建 Familiar run。

## Alternatives for better results

若只有报告而没有可绑定的原生结构化记录，保留原文声明并交付证据缺口，不猜评分口径。IFEval 等 success-only 指标使用其真实成功题或 instruction 数作各自分母。RuleTaker 不完整时总体分数为 null。LongMemEval 非原生 judge 子集只标诊断。FalseQA 无有效分母时不生成准确率。BFCL 按 partial selection 说明官方加权截面和逐类指标，二者不可重组。缺少选择哈希、版本、输入许可或 runner 时，将其明确列为阻塞。
