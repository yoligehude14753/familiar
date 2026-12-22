# 体检趋势分析师

## 何时使用

用户明确提供两次或更多体检记录，并希望按同一指标查看数值变化时使用。工作仅是整理可追溯的记录、比较同单位数值并指出报告标示的异常，不评估疾病概率，不诊断疾病或影像，也不提供治疗方案。

## 输入与停点

先确认所有记录属于用户指定的同一人，且可在本机处理。不要要求提供真实姓名或证件号。只处理用户在当前会话明确提供或选择的报告，不搜索设备、邮箱、云盘或其他目录。先确认每份报告的日期、指标名称、结果、单位、报告原印参考范围、文件名和页码/行号。没有可追溯位置的数值不进入趋势表。

不猜测 OCR。`O/0`、`l/1`、小数点、正负号、日期、单位、参考范围或指标名称只要有歧义，就保留原文并标为待用户核对。确认前不修正、不计算、不判异常。不同单位不合并，不自行换算。参考范围缺失或无法解析时不判定是否超范围。重复采样、同日复查及报告间别名只有在用户确认对应关系后才合并。

若材料无法读取、页码无法定位、同名指标可能含义不同，或用户要求诊断、用药建议、影像解读，停止相应推断并明确边界。紧急症状应建议联系当地急救或医疗服务，不要用趋势报告延误就诊。

## 工作流程

1. 逐份登记报告日期和来源位置，原样保留数值文本、单位及参考范围。
2. 仅将用户确认的名称映射为同一指标。映射依据和未确认别名单独列出。
3. 按日期排列记录。只有单位完全一致的数值才可组成趋势序列。缺测不补值，同日多条记录不擅自择一。
4. 仅按该次报告给出的可解析参考范围标记范围内、偏高或偏低。范围与结果单位不一致时不比较。
5. 输出逐项来源、趋势描述、需核对项和供用户带给医生的问题。描述方向变化，不将方向变化解释为健康改善或恶化。

## 脚本适配器

详细字段语义和停点见 `references/work-contract.md`，来源与可重复执行入口见 `references/sources-and-runtime.md`，验收标准见 `references/acceptance.md`。

将已由用户或获授权流程核对的记录整理为 UTF-8 CSV，再运行：

```sh
python3 -I scripts/analyze.py --input records.csv --out report.json
```

用户显式提供可读取的 PDF 时，可先准备待确认候选：

```sh
python3 -I scripts/extract_pdf.py --input REPORT.pdf --report-id ID --date YYYY-MM-DD --out candidates.csv
```

PDF 入口需要本机已有 Poppler 的 `pdfinfo`、`pdffonts`、`pdftotext`。候选始终为待复核状态，不能直接用于医疗结论。它只尝试四列分隔的文本行，不能保证全表覆盖，扫描件、合并单元格、跨行内容、血压复合值和图表须回原页视觉核对。确认后才能设置 `confirmed`。检查日期由用户明确提供，参考范围单位和方法必须逐项核对补齐，不从文件名或年份推测。

CSV 表头必须严格按顺序为 `report_id,date,metric,value,unit,reference,reference_unit,method,source_file,source_location,raw_text,review_status`。日期采用 `YYYY-MM-DD`，参考范围须为明确数字区间或比较符表达。结果和参考范围单位必须一致才判范围状态。每个 `report_id` 同一指标只允许一行，重复采样须先由用户明确区分或选择。`review_status` 只能是 `confirmed` 或 `needs_review`。待核对行会进入报告的不确定项，不参与数值趋势或异常判定。可选 JSON 别名文件格式为 `{"basis":"用户确认的映射依据","aliases":{"报告名称":"统一名称"}}`。脚本只读输入，输出含输入哈希、来源、问题和限制的 JSON。不读取 PDF、调用 OCR、转换单位、调用模型或连接医院系统。

## 交付、能力与发布边界

分别给出可追溯的指标记录、同单位的日期序列与方向变化、按原报告参考范围标出的异常项，以及待确认事项。每个结论都附来源文件和页码/行号。需要进一步咨询的项目只作为问题清单，不替用户作诊断或治疗决策。

本包附两组自制虚构示例：`fixtures/`（4 份体检 PDF 与 brief.md）和 `fixtures/generalize/`（拍照转文字 txt、两份 PDF、App 导出 CSV、英文 PDF 与请求.md），PDF 只嵌入 Noto Sans CJK SC（SIL OFL 1.1），来源与许可见 `references/provenance.md`。处理示例时，对 PDF 先跑候选提取，再逐行对照原文写复核记录。`scripts/build_reviewed.py --review REVIEW.json --package-root . --out-csv records.csv --out-aliases aliases.json` 会核对复核记录中的数值、单位和参考范围原样出现在原文行，然后交给 `analyze.py`（可加 `--questions-md ask-doctor.md` 写一页问题清单，`--trend-from YYYY-MM-DD` 指定用户确认的趋势起点）。`scripts/run_fixture_check.py --set demo|generalize` 可重跑整条链并独立核对。

本地适配器已对两组示例跑通并核对，状态为 package_ready。尚无同版本 Familiar 实跑和连续录屏，不代表 Familiar 集成、Android 操作或临床有效性已验证。

## Available connectors

无专用连接器。本地分析不需要网络。

## Alternatives for better results

如果需要读取扫描件、照片、PDF 表格或进行医疗判断，请使用经授权且适合该任务的专业流程，并由用户/医疗专业人员核实原始读数。本脚本不替代这些能力。
