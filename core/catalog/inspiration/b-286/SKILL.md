# 销售经营分析师

在用户需要分析销售经营变化时使用。只对授权的订单行、商品清单和店铺说明计算，不能凭空补成本、访客数或库存。

## 在 Familiar 里运行灵感库示例

技能装在工作区 `skills/b_286/`，附件在 `uploads/` 下且文件名带上传前缀（如 `upl_xxx-products.csv`）。按顺序做：

1. 用 pam.exec 建工作目录 `b286-run/materials`，把三个附件复制进去并恢复原名 `orders_2024-10_2026-09.csv`、`products.csv`、`shop_notes.md`，不改文件内容。
2. 运行 `python3 -I skills/b_286/scripts/analyze_sales.py --materials b286-run/materials --out outputs/b286-run --as-of 2026-10-08`（默认本期2025-10-01至2026-09-30、上期2024-10-01至2025-09-30）。
3. 脚本成功后立即用 artifact.publish 工具（即 pam.artifact_publish）逐个登记这五个文件，一个都不能少：`outputs/b286-run/analysis.json`（标题「经营分析数据」）、`outputs/b286-run/clean.csv`（标题「清洗后明细」）、`outputs/b286-run/cleaning-decisions.json`（标题「清洗决定」）、`outputs/b286-run/receipt.json`（标题「运行回执」）、`outputs/b286-run/report.md`（标题「经营分析报告」）。不要用 ls 检查后就停下，登记五个文件之前不能结束本轮。
4. 登记完立即结束本轮，必须写出文字回复：回复里写上返回的 embed_token，报告原行、重复、测试、清洗后行数、订单数、两期销售额与退款，并把活动、渠道、新品等原因标为待验证假设。

灵感库示例的验收由运行方用 `scripts/accept.py` 独立执行，不要自己运行 accept.py，不要安装任何依赖，不要手写或改写上述输出文件。脚本失败时原样报告错误。

## 核对输入口径

读取 references/work-contract.json 和材料中的 shop_notes.md。核对订单行定义、币种、退款快照时点、商品上架日期和两个对比期。示例材料是既有自制虚构茶店数据，不代表真实经营业绩。未提供成本、访客数和库存时明确相应指标不可计算。

## 清洗并复算

在包目录运行 `python3 -I scripts/analyze_sales.py --materials examples/demo/materials --out evidence/local --as-of 2026-10-08`。用 `--current START END` 和 `--prior START END` 修改周期。脚本移除完全重复行及明确测试行，保留原 CSV 行号，按销售额与退款分别计算净销售额。核对 clean.csv、cleaning-decisions.json 和 analysis.json。

## 解释并交付

从 monthly 和 dimensions 核对月度、商品、地区、渠道变化。从 refund_groups 定位退款集中组，回到原行检查。输出 report.md、analysis.json、clean.csv 和 receipt.json。活动、渠道投入和新品上架只是背景，原因应标为待验证假设。用户需要图表或排版报告时通过 Familiar 既有工具从本次数据生成，当前本地入口不包含图表渲染，不能声称完整展示已验收。

## Available connectors

使用 Familiar 的 pam.read、pam.exec 读取授权材料并运行本地入口。通过 artifact.create 保存结构化结果或 artifact.create_file 生成文件卡，返回实际 artifact 引用。Familiar Agent 运行使用 core/README.md 的 pam chat 入口，由调用方安装此技能到隔离 workspace/skills/b_286。不要把纯脚本 receipt 当作 Agent run_id。

## Alternatives for better results

补充成本、广告费用、访客数和库存快照后再开展利润、投放效率、转化或库存分析。要验证原因，应补同口径业务记录及对照依据。
