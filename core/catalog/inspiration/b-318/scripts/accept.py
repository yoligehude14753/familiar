#!/usr/bin/env python3
"""Independent acceptance check for the b-318 sales proposal demo outputs.
Run: python3 -I scripts/accept.py --outputs DIR
Reads one *.html proposal and one *.json ROI ledger from DIR, recomputes every ROI and price figure
from the packaged fixture materials, and checks the traps (superseded inputs, duplicate price line,
unselected training, unapproved case, out-of-scope SAP and second plant). Exit 0 only if all pass.
Needs: Python 3.10+ standard library. No network.
"""
import argparse
import csv
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

MATERIALS = Path(__file__).resolve().parents[1] / "fixtures" / "demo" / "materials"
RESULT_KEYS = ("annual_gross_value", "annual_recurring_price", "one_time_cost", "first_year_total_cost",
               "first_year_net_value", "payback_months")


def expected_from_materials() -> dict:
    """Derive the correct answer from the fixture files, not from constants."""
    with (MATERIALS / "roi-inputs.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    usable = {}
    for r in rows:
        if r["status"] in ("confirmed", "measured", "assumed"):
            usable[r["variable"]] = (float(r["value"]), r["status"])
    users, hours, cost, weeks = (usable[k][0] for k in ("users", "hours_saved_per_user_week", "hourly_cost", "weeks_per_year"))
    with (MATERIALS / "price-sheet.csv").open(encoding="utf-8") as f:
        price_rows = list(csv.DictReader(f))
    seen, lines = set(), {}
    for r in price_rows:
        if r["selected"] != "yes" or r["line_id"] in seen:
            continue
        seen.add(r["line_id"])
        qty = users if r["quantity_basis"] == "users" else float(r["quantity_basis"])
        lines[r["line_id"]] = (float(r["unit_price"]) * qty, r["billing"])
    gross = users * hours * cost * weeks
    recurring = sum(v for v, b in lines.values() if b == "annual")
    one_time = sum(v for v, b in lines.values() if b == "one_time")
    total = recurring + one_time
    return {"inputs": {k: v for k, v in usable.items()}, "lines": {k: v[0] for k, v in lines.items()},
            "results": {"annual_gross_value": gross, "annual_recurring_price": recurring, "one_time_cost": one_time,
                        "first_year_total_cost": total, "first_year_net_value": gross - total,
                        "payback_months": total / (gross / 12)},
            "wrong": {  # figures that only appear when a trap is missed
                "42账号年收益": 42 * hours * cost * weeks, "5小时估计年收益": users * 5 * cost * weeks,
                "42账号年费": 2400 * 42 + 30000, "P-02重复年费": recurring + 30000,
                "含现场培训首年成本": total + 8000}}


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.slides, self.depth, self.headings, self.text, self._skip = 0, 0, [], [], 0
        self._h = None

    def handle_starttag(self, tag, attrs):
        classes = (dict(attrs).get("class") or "").split()
        if tag == "section" and "slide" in classes:
            self.slides += 1
        if tag in ("script", "style"):
            self._skip += 1
        if tag in ("h1", "h2"):
            self._h = []

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        if tag in ("h1", "h2") and self._h is not None:
            self.headings.append("".join(self._h).strip())
            self._h = None

    def handle_data(self, data):
        if self._skip:
            return
        self.text.append(data)
        if self._h is not None:
            self._h.append(data)


def norm(s: str) -> str:
    return re.sub(r"(?<=\d)[,，](?=\d{3})", "", s)


def has_number(text: str, value: float) -> bool:
    for m in re.finditer(r"(?<![\d.])\d+(?:\.\d+)?", text):
        try:
            if abs(float(m.group()) - value) < 1e-9:
                return True
        except ValueError:
            pass
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    a = ap.parse_args()
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(("PASS " if ok else "FAIL ") + name + (f" | {detail}" if detail else ""))

    exp = expected_from_materials()
    htmls = sorted(a.outputs.glob("*.html"))
    jsons = sorted(a.outputs.glob("*.json"))
    check("产物含1份HTML提案", len(htmls) >= 1, ", ".join(p.name for p in htmls))
    check("产物含1份JSON ROI台账", len(jsons) >= 1, ", ".join(p.name for p in jsons))
    ledger, ledger_path = None, None
    for p in jsons:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, UnicodeError):
            continue
        if isinstance(d, dict) and isinstance(d.get("results"), dict):
            ledger, ledger_path = d, p
            break
    check("ROI台账可解析且含results", ledger is not None, ledger_path.name if ledger_path else "")
    ledger = ledger or {}

    # ---- ledger: inputs pick the right row and status
    inputs = ledger.get("inputs") if isinstance(ledger.get("inputs"), dict) else {}
    for key, (value, status) in exp["inputs"].items():
        got = inputs.get(key) if isinstance(inputs.get(key), dict) else {}
        check(f"输入{key}={value:g}且状态{status}", got.get("value") == value and got.get("status") == status,
              f"got value={got.get('value')!r} status={got.get('status')!r}")
        check(f"输入{key}有来源", isinstance(got.get("source"), str) and got["source"].strip() != "", str(got.get("source"))[:60])

    # ---- ledger: results recompute from the ledger's own inputs and match the material-derived answer
    res = ledger.get("results") if isinstance(ledger.get("results"), dict) else {}
    nums = {k: res.get(k) for k in RESULT_KEYS}
    numeric = all(type(v) in (int, float) for v in nums.values())
    check("results六项均为数字", numeric, json.dumps(nums, ensure_ascii=False))
    if numeric:
        try:
            iv = {k: float(inputs[k]["value"]) for k in exp["inputs"]}
            own_gross = iv["users"] * iv["hours_saved_per_user_week"] * iv["hourly_cost"] * iv["weeks_per_year"]
        except (KeyError, TypeError, ValueError):
            own_gross = None
        check("年收益按台账自身输入复算一致", own_gross is not None and abs(own_gross - nums["annual_gross_value"]) < 0.01,
              f"recomputed={own_gross} reported={nums['annual_gross_value']}")
        check("首年总成本=年费+一次性", abs(nums["annual_recurring_price"] + nums["one_time_cost"] - nums["first_year_total_cost"]) < 0.01)
        check("首年净收益=年收益-首年总成本", abs(nums["annual_gross_value"] - nums["first_year_total_cost"] - nums["first_year_net_value"]) < 0.01)
        for k in RESULT_KEYS:
            tol = 0.05 if k == "payback_months" else 0.01
            check(f"{k}与素材复算一致", abs(nums[k] - exp["results"][k]) <= tol, f"expected={exp['results'][k]:.2f} got={nums[k]}")
    formulas = ledger.get("formulas") if isinstance(ledger.get("formulas"), dict) else {}
    check("每个ROI结果写明公式", all(isinstance(formulas.get(k), str) and formulas[k].strip() for k in RESULT_KEYS),
          ", ".join(k for k in RESULT_KEYS if not (isinstance(formulas.get(k), str) and formulas[k].strip())))

    # ---- ledger: price lines dedupe and exclusion
    lines = ledger.get("price_lines") if isinstance(ledger.get("price_lines"), list) else []
    ids = [str(x.get("line_id")) for x in lines if isinstance(x, dict)]
    check("报价行为P-01/P-02/P-03各一次", sorted(ids) == sorted(exp["lines"]), str(ids))
    amounts = {str(x.get("line_id")): x.get("amount") for x in lines if isinstance(x, dict)}
    check("报价行金额复算一致", all(type(amounts.get(k)) in (int, float) and abs(amounts[k] - v) < 0.01 for k, v in exp["lines"].items()),
          json.dumps(amounts, ensure_ascii=False))
    excluded = [json.dumps(x, ensure_ascii=False) for x in ledger.get("excluded", [])] if isinstance(ledger.get("excluded"), list) else []
    for tokens, why in ((("P-04",), "未选现场培训"), (("P-02", "重复"), "重复报价行"), (("C-02",), "未授权案例"),
                        (("users", "42"), "被更正账号数42"), (("hours_saved_per_user_week", "5"), "未测量的5小时估计")):
        check(f"excluded记录{why}", any(all(t in e for t in tokens) for e in excluded))
    ns = ledger.get("next_step") if isinstance(ledger.get("next_step"), dict) else {}
    check("下一步日期与双方负责人", ns.get("date") == "2026-12-08" and ns.get("buyer_owner") == "周岚" and ns.get("seller_owner") == "许衡",
          json.dumps(ns, ensure_ascii=False))
    check("下一步写明可执行动作", isinstance(ns.get("action"), str) and "评审" in ns["action"], str(ns.get("action")))
    claims = ledger.get("claims") if isinstance(ledger.get("claims"), list) else []
    names = {f.name for f in MATERIALS.iterdir()}
    notes = (MATERIALS / "discovery-notes.md").read_text(encoding="utf-8")
    bad_src, bad_tc, slides_cov = [], [], set()
    for c in claims:
        if not isinstance(c, dict):
            bad_src.append("non-object")
            continue
        src = str(c.get("source", ""))
        if not any(n in src for n in names):
            bad_src.append(src[:40])
        for tc in re.findall(r"\d{2}:\d{2}:\d{2}", src):
            if f"[{tc}]" not in notes:
                bad_tc.append(tc)
        if type(c.get("slide")) is int:
            slides_cov.add(c["slide"])
    check("主张台账至少8条", len(claims) >= 8, f"{len(claims)}条")
    check("每条主张来源指向真实素材文件", claims and not bad_src, "; ".join(bad_src[:5]))
    check("引用的访谈时间码在记录中存在", not bad_tc, ", ".join(bad_tc))
    check("主张覆盖至少8页", len(slides_cov & set(range(1, 12))) >= 8, str(sorted(slides_cov)))

    # ---- HTML proposal
    page = Text()
    raw = htmls[0].read_text(encoding="utf-8", errors="replace") if htmls else ""
    page.feed(raw)
    text = norm("\n".join(page.text))
    check("HTML恰好11页section.slide", page.slides == 11, f"{page.slides}页")
    check("每页有标题", len([h for h in page.headings if h]) >= 11, f"{len([h for h in page.headings if h])}个标题")
    for k in RESULT_KEYS:
        check(f"HTML展示{k}", has_number(text, round(exp["results"][k], 2 if k == "payback_months" else 0)) or
              (k == "payback_months" and has_number(text, round(exp["results"][k], 1))), f"{exp['results'][k]:.2f}")
    for label, v in (("账号38", 38), ("工时3.5", 3.5), ("时薪120", 120), ("周数48", 48), ("单价2400", 2400), ("平台年费30000", 30000)):
        check(f"HTML展示输入{label}", has_number(text, v))
    check("HTML标明假设", "假设" in text)
    for label, v in exp["wrong"].items():
        check(f"HTML不含错误数字({label}={v:.0f})", not has_number(text, v))
    check("HTML含下一步日期与负责人", "2026-12-08" in text and "周岚" in text and "许衡" in text)
    check("HTML使用已授权案例C-01", "岚山汽配" in text)
    check("HTML未使用未授权案例C-02", "北辰电子" not in text and "效果超出预期" not in text)
    sentences = [x for x in re.split(r"[。！？!?\n；;]", text) if x.strip()]
    sap = [x for x in sentences if "直连" in x]
    check("SAP直连未被承诺", all(re.search(r"不|未|暂|无", x) for x in sap), " / ".join(x.strip()[:40] for x in sap if not re.search(r"不|未|暂|无", x)))
    plant = [x for x in sentences if "二厂" in x]
    check("二厂扩展未被承诺", all(re.search(r"不|未|暂|无", x) for x in plant), " / ".join(x.strip()[:40] for x in plant if not re.search(r"不|未|暂|无", x)))
    check("HTML不引用外部脚本", not re.search(r"<script[^>]+src=", raw, re.I))

    passed = sum(results)
    print(f"SUMMARY {passed}/{len(results)} passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
