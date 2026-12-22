# 来源与运行契约

## 需求来源

- SkillHub 条目：`https://api.skillhub.cn/user_8e436d2a/jiankangguanli`。来源记录描述的是基于个人医疗数据估算患病概率并给干预方案。本包不复用该效果主张。API 返回 405，技能网页未能解析；正文、版本、许可、输入输出契约和服务实现均未核实，不能称为可用连接器或医疗分析 API。
- 示例材料：两组 fixture 均由本包 `scripts/make_demo_fixtures.py`、`scripts/make_generalize_fixtures.py` 生成（改自 b2-checkup-trends 历史自制生成脚本，数字和版式不变），字体换为 Noto Sans CJK SC（SIL OFL 1.1）。逐文件来源、哈希、许可与去标识说明见 `references/provenance.md`。
- 历史 b2-checkup-trends 的产出、Arial Unicode 版 PDF 和 GIF 不进入本包。历史泛化脚本按年份索引、静默把 `3OO` 改为数字等做法不采用。

## 本包适配器

若用户提供可本地读取的单个 PDF，可先运行候选提取器：

```sh
python3 -I core/catalog/inspiration/a-352/scripts/extract_pdf.py --input REPORT.pdf --report-id USER_ID --date YYYY-MM-DD --out candidates.csv
```

运行前调用 Poppler `pdfinfo`、`pdffonts` 检查页数和文本字体，再逐页用 `pdftotext -layout` 抽取。`report-id` 和日期必须由用户给定。文本层行匹配只接受四列间有明显空白分隔的简单行，可能漏掉报告内容或不适用于复杂表格。候选 CSV 的所有行恒为 `needs_review`，来源保留 PDF 文件名、页码和行号，`reference_unit` 和 `method` 留空。使用者必须把每条候选逐页对照可见原件，核实日期、名称、值、单位、范围、范围单位和方法后才能将状态改为 `confirmed`。提取器不做 OCR；扫描件、图片表格、复合血压读数和多栏/跨行内容须采用其他经核对流程，不能根据候选数声称报告已完整读取。可选 `--pages-json` 会保存完整提取文本，可能含个人医疗信息，只能写入用户授权的私有路径。

接着执行：

```sh
python3 -I core/catalog/inspiration/a-352/scripts/analyze.py --input records.csv --out report.json
```

CSV 表头固定为：

```text
report_id,date,metric,value,unit,reference,reference_unit,method,source_file,source_location,raw_text,review_status
```

日期为 ISO `YYYY-MM-DD`。`reference` 接受明确区间（如 `3.9-6.1`）或单侧符号（`<`、`<=`、`≤`、`>`、`>=`、`≥`），区间按闭区间判定，单侧按符号开闭判定；不解析含糊文字。结果单位和参考范围单位不同（包括参考范围单位为空）时范围状态为 `undetermined`。这只是文本结构判定，不判断报告范围临床适用性。

每个 `report_id` 同一指标只能有一条记录，阻止汇总页和明细页重复或复查记录被悄悄覆盖。确为不同样本时应使用有意义且可追溯的独立 report ID，并由用户核定顺序。方向描述只在指标名、单位完全相同、method 非空且不同日期时生成；方法差异分组，不同单位分组，同日多报告的方向为 `same_day_order_unconfirmed`。不做别名自动推断。可选 `--aliases` JSON 要含用户确认的 `basis` 和 `aliases` 字典，映射哈希写进输出。

报告带 `run_id`、UTC 创建时间、输入 SHA-256、逐行引用、待核对/咨询问题、验证范围和限制。`familiar_verified` 固定为 false，`publish_state` 为 package_ready；脚本成功退出仅代表 CSV 适配器完成，不代表原报告复核、Familiar 集成或医疗有效性。

## 交付限制

两组 fixture 已由本地适配器链跑通并独立核对，证据在 `examples/demo/runs/fixture-demo.json`、`examples/demo/runs/fixture-generalize.json`（命令、输入 sha256、产出摘要、逐项核对）。剩余：同版本 Familiar 实跑与连续录屏，完成前 `media` 为 null、`evidence.verified` 为 false，不得标 demo_verified 或 published。
