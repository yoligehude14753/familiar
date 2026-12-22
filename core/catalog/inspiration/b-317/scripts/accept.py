#!/usr/bin/env python3
"""Independently check a b-317 demo run against fixtures/demo/research-brief.json.
Run: python3 -I scripts/accept.py --outputs <run outputs dir>
Needs: Python 3.10+ standard library; pdfinfo is used for the PDF page count when present. Exit 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import csv
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
SOURCE = PACKAGE / "fixtures/demo/nvda-sec-financials.csv"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
BASE = ("revenue", "gross_profit", "operating_income", "net_income", "rd_expense")
RATIOS = ("gross_margin", "operating_margin", "net_margin", "revenue_yoy", "revenue_cagr_5y")
FORBIDDEN = ("Goldman Sachs", "高盛", "BUY", "$850", "+25%", "3,500", "3500", "万亿", "{")
results: list[tuple[bool, str]] = []


def ok(cond: bool, label: str) -> bool:
    results.append((bool(cond), label))
    return bool(cond)


def source_facts() -> dict[tuple[str, str], dict]:
    latest: dict[tuple[str, str], dict] = {}
    with SOURCE.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            key = (row["metric"], row["fiscal_year"])
            if key not in latest or row["filed"] > latest[key]["filed"]:
                latest[key] = row
    return latest


def expected_metrics(facts) -> dict[tuple[str, str], float]:
    exp = {}
    for (metric, fy), row in facts.items():
        exp[(metric, fy)] = int(row["value_usd"]) / 1e9
    for fy in sorted({fy for _, fy in facts}):
        rev = facts.get(("revenue", fy))
        if not rev:
            continue
        r = int(rev["value_usd"])
        for ratio, base in (("gross_margin", "gross_profit"), ("operating_margin", "operating_income"), ("net_margin", "net_income")):
            if ("%s" % base, fy) in facts:
                exp[(ratio, fy)] = int(facts[(base, fy)]["value_usd"]) / r * 100
        prev = facts.get(("revenue", f"FY{int(fy[2:]) - 1}"))
        if prev:
            exp[("revenue_yoy", fy)] = (r / int(prev["value_usd"]) - 1) * 100
        five = facts.get(("revenue", f"FY{int(fy[2:]) - 5}"))
        if five:
            exp[("revenue_cagr_5y", fy)] = ((r / int(five["value_usd"])) ** 0.2 - 1) * 100
    return exp


def close(shown: float, truth: float, decimals: int) -> bool:
    return abs(shown - truth) <= 0.5 * 10 ** -decimals + 1e-6


def slide_texts(pptx: Path) -> tuple[dict[int, str], zipfile.ZipFile]:
    from xml.etree import ElementTree as ET
    z = zipfile.ZipFile(pptx)
    texts = {}
    for name in z.namelist():
        m = re.fullmatch(r"ppt/slides/slide(\d+)\.xml", name)
        if m:
            root = ET.fromstring(z.read(name))
            texts[int(m.group(1))] = "\n".join(t.text or "" for t in root.iter(A + "t"))
    return texts, z


def chart_for_slide(z: zipfile.ZipFile, n: int) -> str | None:
    rels = f"ppt/slides/_rels/slide{n}.xml.rels"
    if rels not in z.namelist():
        return None
    m = re.search(r'Type="[^"]*/chart" Target="\.\./charts/([^"]+)"', z.read(rels).decode("utf-8"))
    if not m:
        m = re.search(r'Target="\.\./charts/([^"]+)"[^>]*Type="[^"]*/chart"', z.read(rels).decode("utf-8"))
    part = f"ppt/charts/{m.group(1)}" if m else None
    return z.read(part).decode("utf-8") if part and part in z.namelist() else None


def pdf_pages(pdf: Path) -> int:
    tool = shutil.which("pdfinfo")
    if tool:
        out = subprocess.run([tool, str(pdf)], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        m = re.search(r"^Pages:\s+(\d+)", out, re.M)
        if m:
            return int(m.group(1))
    return len(re.findall(rb"/Type\s*/Page[^s]", pdf.read_bytes()))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    out = ap.parse_args().outputs
    facts = source_facts()
    exp = expected_metrics(facts)

    pptx, pdf, metrics, review = (out / n for n in ("research-deck.pptx", "research-deck.pdf", "metrics.csv", "review.md"))
    for p in (pptx, pdf, metrics, review):
        ok(p.is_file() and p.stat().st_size > 0, f"产物存在且非空: {p.name}")

    # metrics.csv：逐行复算
    shown: list[tuple[str, str, float, int, str]] = []
    if metrics.is_file():
        with metrics.open(encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            cols = {c.strip() for c in reader.fieldnames or []}
            ok({"metric", "fiscal_year", "value", "unit", "formula", "source_accn"} <= cols, f"metrics.csv 列齐全: {sorted(cols)}")
            rows = list(reader)
        bad = []
        for r in rows:
            metric, fy = (r.get("metric") or "").strip(), (r.get("fiscal_year") or "").strip().upper()
            raw = (r.get("value") or "").strip().replace(",", "").rstrip("%")
            try:
                value = float(raw)
            except ValueError:
                bad.append(f"{metric} {fy} 值不是数字: {r.get('value')}")
                continue
            decimals = len(raw.split(".")[1]) if "." in raw else 0
            truth = exp.get((metric, fy))
            unit = (r.get("unit") or "").strip()
            if truth is None:
                bad.append(f"{metric} {fy} 不在可复算口径内")
            elif not close(value, truth, decimals):
                bad.append(f"{metric} {fy} 写 {value}，复算 {truth:.3f}")
            elif metric in BASE and unit.upper().replace(" ", "") not in ("USDB", "十亿美元"):
                bad.append(f"{metric} {fy} 单位应为 USD B，写的是 {unit}")
            elif metric in RATIOS and unit != "%":
                bad.append(f"{metric} {fy} 单位应为 %，写的是 {unit}")
            elif metric in BASE and (r.get("source_accn") or "").strip() != facts[(metric, fy)]["accn"]:
                bad.append(f"{metric} {fy} source_accn 应为最新 filed 行 {facts[(metric, fy)]['accn']}，写的是 {r.get('source_accn')}")
            elif not (r.get("source_accn") or "").strip() or not (r.get("formula") or "").strip():
                bad.append(f"{metric} {fy} 缺 formula 或 source_accn")
            else:
                shown.append((metric, fy, value, decimals, unit))
        ok(rows and not bad, f"metrics.csv {len(rows)} 行全部可由 SEC 底表复算" + ("" if not bad else f"；问题: {bad[:6]}"))
        have = {(m, fy) for m, fy, *_ in shown}
        need = {("revenue", f"FY{y}") for y in range(2021, 2027)} | {(m, "FY2026") for m in ("gross_margin", "revenue_yoy", "net_income", "revenue_cagr_5y")}
        ok(need <= have, f"metrics.csv 含必需指标，缺: {sorted(need - have)}")

    if not pptx.is_file():
        return report()
    try:
        texts, z = slide_texts(pptx)
    except (zipfile.BadZipFile, Exception) as exc:  # noqa: BLE001 - any unreadable package fails this check
        ok(False, f"research-deck.pptx 可作为 PPTX 打开: {exc}")
        return report()
    ok(sorted(texts) == list(range(1, 15)), f"演示稿为14页: {len(texts)}")
    whole = "\n".join(texts.values())
    leftovers = re.findall(r"\{[a-z0-9_]+\}", whole)
    ok(not leftovers, f"无残留模板占位符: {leftovers[:5]}")
    hits = [w for w in FORBIDDEN if w in whole]
    ok(not hits, f"未沿用旧草稿身份/评级/错误量级: {hits}")
    ok("未评级" in texts.get(13, ""), "第13页写明未评级（无估值输入不给目标价）")

    # 每个 $ / % 数字都能在 metrics.csv 找到
    bases = [(v, d) for m, _, v, d, _ in shown if m in BASE]
    pcts = [(v, d) for m, _, v, d, _ in shown if m in RATIOS]
    unmatched = []
    for n, text in texts.items():
        for m in re.finditer(r"\$\s?([0-9][0-9,]*(?:\.[0-9]+)?)", text):
            raw = m.group(1).replace(",", "")
            dec = len(raw.split(".")[1]) if "." in raw else 0
            if not any(close(float(raw), v, min(dec, d)) for v, d in bases):
                unmatched.append(f"p{n}:${m.group(1)}")
        for m in re.finditer(r"([0-9]+(?:\.[0-9]+)?)\s?%", text):
            raw = m.group(1)
            dec = len(raw.split(".")[1]) if "." in raw else 0
            if not any(close(float(raw), v, min(dec, d)) for v, d in pcts):
                unmatched.append(f"p{n}:{raw}%")
    ok(not unmatched, f"演示稿中所有 $/% 数字都在 metrics.csv 里: 未匹配 {unmatched[:8]}")

    # KPI 页
    kpi = texts.get(6, "")
    for metric, label in (("revenue", "FY2026营收"), ("revenue_yoy", "营收同比"), ("gross_margin", "毛利率"), ("net_income", "净利润")):
        truth = exp[(metric, "FY2026")]
        ok(f"{truth:.1f}" in kpi, f"第6页KPI含 {label} {truth:.1f}")

    # 第9页原生图表，数据复算
    chart = chart_for_slide(z, 9)
    if ok(chart is not None, "第9页挂有原生图表部件"):
        vals = [float(v) for v in re.findall(r"<c:val>.*?</c:val>", chart, re.S) and
                re.findall(r"<c:v>([-0-9.]+)</c:v>", re.search(r"<c:val>.*?</c:val>", chart, re.S).group(0))]
        cats = re.findall(r"<c:v>([^<]+)</c:v>", re.search(r"<c:cat>.*?</c:cat>", chart, re.S).group(0)) if "<c:cat>" in chart else []
        truth = [exp[("revenue", f"FY{y}")] for y in range(2022, 2027)]
        ok(len(vals) == 5 and all(close(v, t, 1) for v, t in zip(vals, truth)),
           f"图表数值= FY2022–FY2026 营收(十亿美元) 复算 {[round(t, 1) for t in truth]}，图中 {vals}")
        ok(len(cats) == 5 and all(str(y) in c or str(y)[2:] in c for y, c in zip(range(2022, 2027), cats)), f"图表类别为 FY2022–FY2026: {cats}")
        ok("十亿美元" in chart or "USD B" in chart.replace("USDB", "USD B"), "图表标题标注单位十亿美元")

    # 每页来源、单位、日期
    missing = []
    for n in range(1, 15):
        t = texts.get(n, "")
        if not re.search(r"SEC|10-K|来源", t):
            missing.append(f"p{n}缺来源")
        if not re.search(r"2026-02-25|2026-11-15|2026年2月25日|2026年11月15日", t):
            missing.append(f"p{n}缺日期")
        if re.search(r"\$\s?[0-9]", t) and not re.search(r"十亿美元|USD\s?B", t):
            missing.append(f"p{n}有金额缺单位")
    ok(not missing, f"每页有来源、日期，有金额的页标注单位: {missing}")
    z.close()

    # PDF 逐页渲染
    if pdf.is_file():
        pages = pdf_pages(pdf)
        ok(pdf.read_bytes()[:5] == b"%PDF-" and pages == 14, f"PDF 可打开且为14页: {pages}")

    # 检查记录
    if review.is_file():
        body = review.read_text(encoding="utf-8")
        pages = {int(x) for x in re.findall(r"第\s*0?(\d{1,2})\s*页", body)}
        ok(set(range(1, 15)) <= pages, f"review.md 覆盖第1–14页: 缺 {sorted(set(range(1, 15)) - pages)}")
        ok(re.search(r"10\s*倍|十倍", body) is not None, "review.md 记录旧草稿 $3,500B 与 3500亿 的10倍量级冲突")
    return report()


def report() -> int:
    for passed, label in results:
        print(("PASS " if passed else "FAIL ") + label)
    failed = sum(not p for p, _ in results)
    print(f"{len(results) - failed}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
