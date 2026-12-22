# 转化漏斗分析师

## Available connectors

使用当前会话提供的授权 CSV 和口径说明即可运行，无需业务账号。真实分组数据只能从已授权只读导出取得，不连接投放修改接口。

## 确认同一人群和时间窗

读取 references/work-contract.json。确认时间窗、去重单位、封闭漏斗和各阶段定义，跨时期人数、开放漏斗或未知分母必须先澄清。CSV 含 step、metric、users、note，step 从 1 连续编号，users 是人数整数。要做分组比较，分别提供同口径 CSV，保留分组定义，不能把不同分母直接拼接。

## 计算并生成可修改分析页

运行 `python3 -I scripts/analyze_funnel.py --csv INPUT --start YYYY-MM-DD --end YYYY-MM-DD --cohort COHORT --output RESULT.json --html RESULT.html --minimum-sample 30`。日期和 cohort 参数必须来自输入说明，30 只是可调整的样本提醒阈值。脚本计算逐步转化、流失人数、流失率、总体转化，分别标人数和比例最大环节，保留并列。分母为零返回未定义，后一步大于前一步拒绝计算。

打开生成的离线 HTML，修改任一阶段人数，确认比率和两个标记即时联动。非法输入清空旧结论并显示暂停原因。页面数字修改只作情景比较，不保存回业务源。每组单独生成结果，再列出同口径差异，样本不足时明确提醒，不能把差异宣称为显著或因果效果。

## 在 Familiar 中运行

在灵感库示例里，技能装在工作区 `skills/inspiration_a_172/`，附件在 `uploads/` 下且文件名带上传前缀（如 `upl_xxx-funnel-2026-10.csv`）。

1. 用 pam.exec 建工作目录 `funnel-run/`，把 CSV 和 brief 复制进去并恢复原名。
2. 读取 brief.md 中的时间窗口（2026-10-01 至 2026-10-31）、去重人群口径和四阶段定义。
3. 运行 `python3 -I skills/inspiration_a_172/scripts/analyze_funnel.py --csv funnel-run/funnel-2026-10.csv --start 2026-10-01 --end 2026-10-31 --cohort "同期店铺去重访客封闭人群" --output funnel-run/funnel.json --html funnel-run/funnel.html`。
4. 用 pam.artifact_publish 分别登记 `funnel-run/funnel.json`（标题「漏斗转化数据」）和 `funnel-run/funnel.html`（标题「漏斗分析页」）。
5. 写 `funnel-run/analysis.md`，包含：整体转化率 2.0%、最大流失环节（访客到加购流失 800 人、流失率 80.0%）、输入 CSV 哈希引用、3 到 5 条待验证假设（每条标「**待验证**」并配验证方法）、样本量提醒。不使用"显著""导致"等语言。
6. 用 pam.artifact_publish 登记 `funnel-run/analysis.md`（标题「分析结论」）。
7. 回复里写上三个 embed_token，报告整体转化率和最大损失环节后结束本轮。

验收由运行方用 `scripts/accept.py` 执行，不要自己运行 accept.py，不要手写或改写 JSON/HTML，不要用 Python 解析验证产物内容。

## 交付可复算结论

交付 JSON、HTML 和分析结论 Markdown，引用当前输入哈希、时间窗、去重口径及每一步分母。将最大人数损失与最大比例损失分开解释，优先核对事件埋点、异常日及同口径明细。任何原因都是待验证假设，说明需要的证据和比较方法，不使用行业背景代替本店结论，不改预算。新结果只证明本地计算和页面行为，无真实 Familiar run 或录屏时保持 blocked 与 null media。

## Alternatives for better results

补充各渠道同口径原始明细、去重规则和多期数据，能更好区分埋点缺失与业务变化。需要统计显著性或因果归因时另行提供实验设计和样本量，不从四个人数直接推断。
