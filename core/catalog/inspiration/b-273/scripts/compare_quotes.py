# Normalize the authorized cleaning quotes and calculate a comparable annual cost.
# Run: python3 -I scripts/compare_quotes.py --materials fixtures --out evidence/run
# Needs Python 3.11+, openpyxl, pypdf and python-docx. No network or accounts.
import argparse
import json
import re
from pathlib import Path
from docx import Document
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader

VENDORS = {"A": "报价-A-洁序物业.pdf", "B": "报价-B-净朗清洁.pdf", "C": "报价-C-安澜楼宇.pdf"}

def text(path):
    if path.suffix == ".pdf":
        return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    d = Document(path)
    return "\n".join([*(p.text for p in d.paragraphs), *(c.text for t in d.tables for r in t.rows for c in r.cells)])

def number(pattern, source, label):
    m = re.search(pattern, source)
    if not m:
        raise ValueError(f"cannot extract {label} from source")
    return float(m.group(1).replace(",", ""))

def extract(materials):
    req = text(materials / "保洁外包需求说明.docx")
    docs = {k: text(materials / v) for k, v in VENDORS.items()}
    quantities = {
        "working_days": number(r"(\d+) 个工作日", req, "working days"),
        "deep_cleans": number(r"(\d+) 次 / 年", req, "deep clean count"),
        "carpet_cleans": number(r"地毯深度清洗\s+(\d+) 次", req, "carpet count"),
        "overtime_visits": number(r"加班保洁\s+(\d+) 次", req, "overtime count"),
        "months": number(r"合同期\s+(\d+) 个月", req, "contract months"),
        "monthly_supplies_estimate": number(r"月均\s+([\d,]+) 元", req, "supply estimate"),
    }
    parsed = {
        "A": {"base": number(r"年服务费（\d+ 个月）\s+(\d[\d,]*) 元", docs["A"], "A annual fee"),
              "carpet": number(r"地毯深度清洗（会议区[^\n]*\n([\d,]+) 元 / 次", docs["A"], "A carpet rate"),
              "overtime": number(r"节假日或周末加班保洁\s+按日薪 1\.5 倍，每人每次 ([\d,]+) 元", docs["A"], "A overtime rate")},
        "B": {"base": number(r"年服务费（\d+ 个月）\s+(\d[\d,]*) 元", docs["B"], "B annual fee"),
              "carpet": number(r"地毯深度清洗\s+([\d,]+) 元 / 次", docs["B"], "B carpet rate"),
              "overtime": number(r"节假日或周末加班保洁\s+([\d,]+) 元 / 次", docs["B"], "B overtime rate"),
              "supplies": True},
        "C": {"daily": number(r"日常保洁\s+([\d,]+) 元 / 工作日", docs["C"], "C daily rate"),
              "deep": number(r"深度保洁\s+([\d,]+) 元 / 次", docs["C"], "C deep rate"),
              "management_rate": number(r"管理费\s+日常保洁与深度保洁费用合计的 ([\d.]+)%", docs["C"], "C management rate") / 100,
              "carpet": number(r"地毯深度清洗\s+([\d,]+) 元 / 次", docs["C"], "C carpet rate"),
              "overtime": number(r"节假日或周末加班保洁\s+([\d,]+) 元 / 次", docs["C"], "C overtime rate")},
    }
    return quantities, parsed, docs

def calculate(q, v):
    rows = {
        "A": v["A"]["base"] + v["A"]["carpet"] * q["carpet_cleans"] + v["A"]["overtime"] * 2 * q["overtime_visits"],
        "B": v["B"]["base"] + v["B"]["carpet"] * q["carpet_cleans"] + v["B"]["overtime"] * q["overtime_visits"] + q["monthly_supplies_estimate"] * q["months"],
        "C": (v["C"]["daily"] * q["working_days"] + v["C"]["deep"] * q["deep_cleans"]) * (1 + v["C"]["management_rate"]) + v["C"]["carpet"] * q["carpet_cleans"] + v["C"]["overtime"] * q["overtime_visits"],
    }
    return rows

def build(materials, out, overrides):
    out.mkdir(parents=True, exist_ok=False)
    q, v, source_text = extract(materials)
    q.update(overrides)
    totals = calculate(q, v)
    wb = Workbook()
    summary = wb.active
    summary.title = "总览推荐"
    summary.append(["供应商", "年度可比总价（元）", "预算内", "推荐判断"])
    budget = 150000
    winner = min(totals, key=totals.get)
    annual = wb.create_sheet("年总价换算")
    annual.append(["项目", "输入值", "来源或口径"])
    quantity_rows = {}
    for k, val in q.items():
        annual.append([k, val, "需求说明书抽取" if k not in overrides else "本次显式参数覆盖"])
        quantity_rows[k] = annual.max_row
    annual.append(["供应商", "固定费", "日常单价", "深度单价", "管理费率", "地毯单价", "加班单价", "耗材另计", "年度可比总价公式"])
    vendor_rows = {}
    for k in ("A", "B", "C"):
        values = v[k]
        annual.append([k, values.get("base", 0), values.get("daily", 0), values.get("deep", 0), values.get("management_rate", 0), values["carpet"], values["overtime"], values.get("supplies", False)])
        vendor_rows[k] = annual.max_row
    qr = {key: f"B{row}" for key, row in quantity_rows.items()}
    for k, row in vendor_rows.items():
        carpet = f"F{row}*{qr['carpet_cleans']}"
        overtime = f"G{row}*{qr['overtime_visits']}" + ("*2" if k == "A" else "")
        if k == "A": formula = f"=B{row}+{carpet}+{overtime}"
        elif k == "B": formula = f"=B{row}+{carpet}+{overtime}+{qr['monthly_supplies_estimate']}*{qr['months']}"
        else: formula = f"=(C{row}*{qr['working_days']}+D{row}*{qr['deep_cleans']})*(1+E{row})+{carpet}+{overtime}"
        annual.cell(row, 9, formula)
        summary.append([f"供应商{k}", f"='年总价换算'!I{row}", f"='年总价换算'!I{row}<={budget}", "最低可比报价，先谈判确认合同风险" if k == winner else "按需求和报价条款核对"])
    annual.append(["公式计算结果", json.dumps(totals, ensure_ascii=False), "Python独立复算；未报价项不当零，耗材估算单独列示"])
    wb.calculation.fullCalcOnLoad = True
    wb.calculation.forceFullCalc = True
    hidden = wb.create_sheet("隐藏费用")
    hidden.append(["供应商", "费用项", "金额/口径", "出处"])
    hidden.append(["A", "地毯清洗", f"{v['A']['carpet']} 元/次 x {q['carpet_cleans']} 次", "报价-A PDF 第2页"])
    hidden.append(["A", "周末加班", f"{v['A']['overtime']} 元/人/次 x 2人 x {q['overtime_visits']} 次", "报价-A PDF 第2页"])
    hidden.append(["B", "清洁耗材", f"月均估算 {q['monthly_supplies_estimate']} 元 x {q['months']} 月", "需求说明书第1页，报价-B PDF 第3页说明不含"])
    for k in ("A", "B", "C"): hidden.append([k, "地毯及加班项目", "按需另计，按次数输入", f"报价-{k} PDF 第2页"])
    terms = wb.create_sheet("合同坑条款")
    terms.append(["供应商", "条款风险", "证据页", "核实提示"])
    terms.append(["B", "提前解约60日通知并支付1个月服务费", "报价-B PDF 第3页第4条", "和搬迁需求冲突，谈判解除条件"])
    terms.append(["C", "未书面异议自动续期且涨价8%", "报价-C PDF 第3页第9条", "设置明确到期提醒并删除自动续期"])
    terms.append(["C", "提前解除违约金相当于3个月服务费", "报价-C PDF 第3页第11条", "协商缩短通知期和违约金上限"])
    wb.save(out / "报价比较.xlsx")
    (out / "result.json").write_text(json.dumps({"quantities": q, "vendor_inputs": v, "annual_totals": totals, "recommended_lowest": winner,
       "source_files": [p.name for p in sorted(materials.iterdir()) if p.is_file()], "run_id": None, "mode": "local_adapter_not_familiar_agent"}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # Re-open the delivered workbook and check its four named views.
    check = load_workbook(out / "报价比较.xlsx", data_only=False)
    assert check.sheetnames == ["总览推荐", "年总价换算", "隐藏费用", "合同坑条款"]
    assert [check["总览推荐"].cell(r, 2).value for r in range(2, 5)] == [f"='年总价换算'!I{vendor_rows[k]}" for k in ("A", "B", "C")]
    assert all(str(check["年总价换算"].cell(row, 9).value).startswith("=") for row in vendor_rows.values())
    print(json.dumps({"annual_totals": totals, "recommended_lowest": winner, "sheets": check.sheetnames,
                      "parameter_overrides": overrides, "output": str(out / "报价比较.xlsx"), "run_id": None}, ensure_ascii=False))

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--materials", type=Path, default=Path("fixtures"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--working-days", type=float)
    p.add_argument("--carpet-cleans", type=float)
    p.add_argument("--monthly-supplies", type=float)
    a = p.parse_args()
    if set(x.name for x in a.materials.iterdir() if x.is_file() and x.suffix in (".pdf", ".docx")) != set(VENDORS.values()) | {"保洁外包需求说明.docx"}:
        raise ValueError("fixture must contain exactly the four reviewed source documents")
    build(a.materials, a.out, {k: v for k, v in {"working_days": a.working_days, "carpet_cleans": a.carpet_cleans,
          "monthly_supplies_estimate": a.monthly_supplies}.items() if v is not None})

if __name__ == "__main__": main()
