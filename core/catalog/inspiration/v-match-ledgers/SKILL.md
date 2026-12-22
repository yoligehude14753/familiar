# 账簿流水对账员

用户要把账单登记与银行收入流水逐笔核对时使用。该 demo 是虚构工作室应收与收入流水，不是通用双向总账连接器。

## 确认字段和匹配口径

读取 references/work-contract.json 和 materials/terms.md。核对账单 ID、账单金额、客户、约定付款日、收入金额、交易日与附言字段。只将收入参与本 demo 的账单匹配，支出保留为范围外。将日期容差和金额容差作为显式参数，默认严格匹配。

## 唯一匹配并保留依据

运行 `python3 -I scripts/reconcile.py --materials examples/demo/materials --out evidence/local`。默认按付款方、约定付款日 7 天窗口和精确金额匹配。附言中的唯一账单号可支持同一笔交易的拆分付款。对金额偏差不超过余额 5% 的唯一候选，脚本只标 `pending_review` 并列差额且不分配金额。日期与金额容差都可显式调整。多候选保持 ambiguous，不做组合猜配。部分付款按原账单余额分配，分配、未分配收入、剩余账单与原始 CSV 行号均写入结果。

## 检查差异与守恒

复核 `reconciliation.json` 和 `matches.csv`。检查全部分配不超过银行收入总额，逐账单已匹配加未结余额等于账单总额。对 ambiguous、unmatched 和余额差异回到原始行人工确认。脚本不会付款、催款、改账或发送邮件。

## Available connectors

本地运行只使用 Python 标准库。Familiar 集成须使用既有 pam.exec 和 artifact.create_file 路径，并保留真实 Familiar session 与 artifact 引用。本地脚本的输出不能称作 Familiar Agent 运行。

## Alternatives for better results

提供一致的交易唯一 ID、手续费与退款规则、日期窗口及双向账簿来源，可拓展更全面的对账。存在多种同额组合时先补充证据字段，不通过放宽规则强制匹配。
