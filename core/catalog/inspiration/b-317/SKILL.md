# 投行路演设计师

在用户提供研究要求、带来源的财务底表和14页研究母版，要求制作投行研究演示稿时使用。产物是沿用母版页序的可编辑 PPTX、逐页 PDF、可复算的指标表和逐页检查记录。本工作只做内容编制，不构成投资建议，也不检索行情或估值。

## 核对要求与底表

先完整读研究要求（如 research-brief.json）和旧草稿，把要求里的交付文件名、页面规则、口径和单位逐条记下来。用 `pam.read` 读财务底表全文，同一指标同一财年出现多行时，只取 filed 最新的那一行，并记下它的 accn。逐项计算要求列出的指标，金额按十亿美元保留1位小数，比率按百分数保留1位小数，公式照要求写。计算必须在 `pam.exec` 里用 python3 脚本完成并打印结果，不心算。把结果写成 metrics.csv（列 metric,fiscal_year,value,unit,formula,source_accn），每一行的 value 都要和脚本打印的数一致。底表里没有的数（市场规模、竞品收入、业务占比、估值、目标价）不写数字。

## 填母版并标注来源

运行 `python3 skills/b_317/scripts/render_deck.py --template <母版路径> --list-text`，读出14页的全部固定文字、27个字段和长度上限。按要求写 deck-data.json：fields 填满27个字段且不超长，static_text 把与本次数据不符的固定文字逐字替换（旧公司口径、旧财年、旧KPI标签和说明、竞品收入、旧来源说明），键必须逐字复制 list-text 里的原文，page_notes 给第1到第14页各写一句来源说明，含数据出处和日期，页面有金额时写明单位十亿美元，chart 按要求给页码、标题、单位、类别和数值，数值直接取 metrics.csv。旧草稿里的机构署名、固定评级、目标价、上行空间以及量级错误一律不沿用，没有估值输入时评级写未评级，目标价和上行空间写不适用。写完后核对演示稿里每个带 $ 或 % 的数字都能在 metrics.csv 找到。

## 渲染、逐页检查与交付

运行 `python3 skills/b_317/scripts/render_deck.py --template <母版路径> --data deck-data.json --out outputs/research-deck.pptx --preview outputs/research-deck.pdf`。返回 blocked 时按 errors 修改 deck-data.json 后重跑，直到 status 为 rendered。再用 `pdftoppm -r 50 -png` 把 PDF 转成逐页图片，逐页用 `widget.create_image` 或读图确认文字没有溢出、图表数值和标签正确、来源说明可见。把检查结论写进 outputs/review.md，第1页到第14页各一行，并列出旧草稿的问题（例如两处数字量级相差10倍、固定评级）。最后对 outputs/ 下的 research-deck.pptx、research-deck.pdf、metrics.csv、review.md 四个文件逐个调用 `artifact.publish` 登记，回复里写清用了哪份底表、取了哪些 accn、哪些项因缺输入未提供。

## Available connectors

本工作不需要连接器，只读取用户明确提供的附件，用工作区里的 python3 和 soffice 在本机渲染。不登录任何账户，不检索行情，不对外发送或发布报告。

## Alternatives for better results

用户提供估值模型、一致预期或分部收入底表时，可以补出评级、目标价和业务占比，但每个数仍要进 metrics.csv 并写清来源。没有母版时，先只交 metrics.csv 和页序大纲，并标明是草稿。需要别的公司时，换成该公司 10-K 的 XBRL 导出并按同样口径重算。
