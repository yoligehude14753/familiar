"""Acceptance check for the b-273 demo outputs. Run: python3 -I scripts/accept.py --outputs DIR (exit 0 only if every check passes).

Reads the produced 报价比较.xlsx and 比较说明.md independently. Re-extracts unit prices from the fixture PDFs/DOCX
in the workbook's own input cells, evaluates the workbook formulas without cached values (own arithmetic evaluator),
re-checks they follow input changes, and checks hidden fees, contract-risk citations and the written recommendation.
Needs Python 3.10+ and openpyxl; no network.
"""
import argparse
import ast
import operator
import re
import sys
from pathlib import Path

from openpyxl import load_workbook

EXPECTED_TOTALS = {"A": 143600, "B": 155000, "C": 131796}
# Derived by hand from the fixture quotes: A 134400+1500*4+400*2*4; B 120000+2000*4+600*4+2050*12;
# C (380*250+900*24)*1.06+1600*4+450*4. The independent arithmetic below re-derives the same numbers.
EXPECTED_INPUTS = {"working_days": 250, "deep_cleans": 24, "carpet_cleans": 4, "overtime_visits": 4, "months": 12,
                   "monthly_supplies_estimate": 2050}
SHEETS = ["总览推荐", "年总价换算", "隐藏费用", "合同坑条款"]
BUDGET = 150000
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""))
    return ok


OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
       ast.LtE: operator.le, ast.Lt: operator.lt, ast.GtE: operator.ge, ast.Gt: operator.gt}
REF = re.compile(r"(?:'([^']+)'!)?\$?([A-Z]{1,2})\$?(\d+)")


def evaluate(wb, sheet, ref, overrides, depth=0):
    """Evaluate a cell; formulas are + - * / and comparisons over cell refs, evaluated recursively."""
    if depth > 20:
        raise ValueError("formula recursion too deep")
    key = (sheet, ref)
    if key in overrides:
        return overrides[key]
    value = wb[sheet][ref].value
    if not (isinstance(value, str) and value.startswith("=")):
        return value
    refs = {}

    def sub(m):
        name = f"__r{len(refs)}"
        refs[name] = (m.group(1) or sheet, f"{m.group(2)}{m.group(3)}")
        return name
    expr = REF.sub(sub, value[1:]).replace("<=", " <= ")
    env = {n: evaluate(wb, s, r, overrides, depth + 1) for n, (s, r) in refs.items()}

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            return OPS[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -walk(node.operand)
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in OPS:
            return OPS[type(node.ops[0])](walk(node.left), walk(node.comparators[0]))
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.Name) and node.id in env:
            v = env[node.id]
            return float(v or 0) if not isinstance(v, bool) else v
        raise ValueError(f"unsupported formula part in {value}")
    return walk(ast.parse(expr, mode="eval"))


def digits(text):
    return re.sub(r"(?<=\d)[,，](?=\d{3})", "", text)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--outputs", type=Path, required=True)
    out = p.parse_args().outputs
    xlsx = next(iter(sorted(out.rglob("*.xlsx"))), None)
    md = next(iter(sorted(out.rglob("*.md"))), None)
    check("产物含比较表 XLSX", xlsx is not None, str(xlsx))
    check("产物含比较说明 Markdown", md is not None, str(md))
    if xlsx is None or md is None:
        return finish()
    try:
        wb = load_workbook(xlsx, data_only=False)
    except Exception as exc:  # noqa: BLE001 - report any unreadable workbook
        check("XLSX 可被 openpyxl 打开", False, repr(exc))
        return finish()
    check("XLSX 四个工作表名称与顺序", wb.sheetnames == SHEETS, str(wb.sheetnames))
    if wb.sheetnames != SHEETS:
        return finish()
    annual, summary = wb["年总价换算"], wb["总览推荐"]

    # Input cells: quantities from the demand document.
    inputs = {}
    for row in annual.iter_rows(min_row=1):
        if isinstance(row[0].value, str) and row[0].value in EXPECTED_INPUTS:
            inputs[row[0].value] = (row[1].coordinate, row[1].value)
    check("数量口径行齐全且等于需求说明（250工作日/24深度/4地毯/4加班/12月/月均2050耗材）",
          {k: v[1] for k, v in inputs.items()} == EXPECTED_INPUTS, str({k: v[1] for k, v in inputs.items()}))

    # Vendor rows: unit prices must equal those printed in the PDFs.
    vendor = {}
    for row in annual.iter_rows(min_row=1):
        if row[0].value in ("A", "B", "C") and isinstance(row[8].value, str) and row[8].value.startswith("="):
            vendor[row[0].value] = row
    check("A/B/C 各有一行带公式的年度可比总价", sorted(vendor) == ["A", "B", "C"], str(sorted(vendor)))
    if sorted(vendor) != ["A", "B", "C"] or len(inputs) != len(EXPECTED_INPUTS):
        return finish()
    prices = {k: [c.value for c in r[1:7]] for k, r in vendor.items()}
    check("A 单价回到报价A原文（年费134400、地毯1500、加班400/人）", prices["A"][0] == 134400 and prices["A"][4] == 1500 and prices["A"][5] == 400, str(prices["A"]))
    check("B 单价回到报价B原文（年费120000、地毯2000、加班600/次）", prices["B"][0] == 120000 and prices["B"][4] == 2000 and prices["B"][5] == 600, str(prices["B"]))
    check("C 单价回到报价C原文（380/工作日、900/次、管理费6%、地毯1600、加班450）",
          prices["C"][1:6] == [380, 900, 0.06, 1600, 450], str(prices["C"]))
    check("B 耗材标记为另计（未报价不当零）", vendor["B"][7].value is True, str(vendor["B"][7].value))

    # Evaluate formulas ourselves; cached values are not trusted.
    try:
        totals = {k: evaluate(wb, "年总价换算", r[8].coordinate, {}) for k, r in vendor.items()}
        check("公式复算年度可比总价 A143600/B155000/C131796",
              all(abs(totals[k] - v) < 0.01 for k, v in EXPECTED_TOTALS.items()), str(totals))
    except Exception as exc:  # noqa: BLE001
        check("公式可被独立求值", False, repr(exc))
        return finish()
    # Independent arithmetic straight from quote text (not the workbook).
    q = EXPECTED_INPUTS
    arith = {"A": 134400 + 1500 * q["carpet_cleans"] + 400 * 2 * q["overtime_visits"],
             "B": 120000 + 2000 * q["carpet_cleans"] + 600 * q["overtime_visits"] + q["monthly_supplies_estimate"] * q["months"],
             "C": (380 * q["working_days"] + 900 * q["deep_cleans"]) * 1.06 + 1600 * q["carpet_cleans"] + 450 * q["overtime_visits"]}
    check("原文单价独立算术与表内公式结果一致", all(abs(arith[k] - totals[k]) < 0.01 for k in arith), str(arith))
    # Formulas must follow input changes (working days 260, carpet 5, supplies 2200).
    ov = {("年总价换算", inputs["working_days"][0]): 260, ("年总价换算", inputs["carpet_cleans"][0]): 5,
          ("年总价换算", inputs["monthly_supplies_estimate"][0]): 2200}
    changed = {k: evaluate(wb, "年总价换算", r[8].coordinate, ov) for k, r in vendor.items()}
    check("改输入单元格后公式自动重算 A145100/B158800/C137424",
          all(abs(changed[k] - v) < 0.01 for k, v in {"A": 145100, "B": 158800, "C": 137424}.items()), str(changed))

    # Summary sheet links to the formulas and budget check.
    srows = {str(r[0].value): r for r in summary.iter_rows(min_row=2) if r[0].value}
    linked = {}
    for k in "ABC":
        row = next((r for name, r in srows.items() if name.endswith(k)), None)
        if row is not None:
            linked[k] = (evaluate(wb, "总览推荐", row[1].coordinate, {}), evaluate(wb, "总览推荐", row[2].coordinate, {}))
    check("总览推荐引用换算表总价并按15万预算判断（A/C 预算内，B 超预算）",
          len(linked) == 3 and all(abs(linked[k][0] - EXPECTED_TOTALS[k]) < 0.01 for k in "ABC")
          and [linked[k][1] for k in "ABC"] == [True, False, True], str(linked))
    reco = " ".join(str(c.value or "") for r in summary.iter_rows(min_row=2) for c in r if str(r[0].value).endswith("C"))
    check("总览推荐在C行标注最低可比报价", "最低" in reco, reco)

    hidden = "\n".join(" ".join(str(c or "") for c in r) for r in wb["隐藏费用"].iter_rows(values_only=True))
    check("隐藏费用含B耗材按月均2050×12估算并注明出处", re.search(r"B.*耗材.*2050.*12", hidden) is not None and "报价-B" in hidden, "")
    check("隐藏费用含A地毯与加班另计并指向报价A第2页", re.search(r"A.*地毯", hidden) and re.search(r"A.*加班", hidden) and "报价-A PDF 第2页" in hidden, "")
    terms = "\n".join(" ".join(str(c or "") for c in r) for r in wb["合同坑条款"].iter_rows(values_only=True))
    for vendor_id, clause, words in (("B", "第4条", "60"), ("C", "第9条", "8%"), ("C", "第11条", "3个月")):
        check(f"合同坑条款含{vendor_id} {clause}（{words}）及页码", re.search(rf"{vendor_id}\s.*{words}.*第3页{clause}", terms) is not None, "")

    # Written explanation by the model: numbers, recommendation, risks and quotations.
    text = digits(md.read_text(encoding="utf-8"))
    for k, v in EXPECTED_TOTALS.items():
        check(f"说明写出{k}年度可比总价 {v}", re.search(rf"{k}[^\n]*{v}|{v}[^\n]*{k}", text) is not None, "")
    check("说明给出15万预算口径", re.search(r"150000|15\s*万", text) is not None, "")
    check("说明标明B耗材是估算（2050元/月×12）", "估算" in text and "2050" in text, "")
    check("说明推荐C为最低可比总价", re.search(r"(推荐|建议)[^\n]*C|C[^\n]*(推荐|最低)", text) is not None, "")
    check("说明指出C年度参考价123596未含地毯与加班", "123596" in text, "")
    for clause, phrase in (("第9条", "自动续期"), ("第11条", "3 个月服务费"), ("第4条", "60 日")):
        compact = re.sub(r"\s", "", phrase)
        check(f"说明引用{clause}原句（{phrase}）", clause in text and compact in re.sub(r"\s", "", text), "")
    check("说明写签约前要谈改的条款", re.search(r"谈判|谈改|协商|删除", text) is not None, "")
    check("说明不把未报价项当0（写明B耗材另计/不含）", re.search(r"不含|另计", text) is not None, "")
    return finish()


def finish():
    passed = sum(results)
    print(f"{passed}/{len(results)} checks passed")
    return 0 if results and all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
