#!/usr/bin/env python3
"""a-264 验收：独立读取运行产物里的看板 HTML，对照本包来源 CSV 逐条机械核对。
怎么跑：python3 -I scripts/accept.py --outputs <产物目录>
需要：Python 3.10+ 标准库；浏览器核对需要 node 与 playwright（PW_MODULE 指向 playwright 包目录）。
检查：来源复算 54449 行 / 1327651.50 元 / 33800 去重小票；HTML 离线；内嵌数据与来源逐行一致；
浏览器断网打开后多选筛选的指标与 Python 复算一致；导出 CSV 等于当前筛选全量行且带 UTF-8 BOM；空态显示。
全部通过 exit 0，否则 exit 1。
"""
import argparse
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from decimal import Decimal
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
MATERIALS = PACKAGE / "fixtures/demo/materials"
EXPECTED = {"rows": 54449, "amount_yuan": Decimal("1327651.50"), "distinct_tickets": 33800,
            "date_range": ("2026-01-01", "2026-06-30")}
COLUMNS = ["日期", "时间", "小票号", "门店", "品类", "单品", "数量", "单价", "金额"]
# 两组浏览器筛选：单月单店（需求文件点名的 pandas 核对口径）与跨维度多选
SCENARIOS = [
    {"name": "3月+南门店", "months": ["2026-03"], "stores": ["南门店"], "cats": []},
    {"name": "1-2月+东湖店西街店+面包饮品", "months": ["2026-01", "2026-02"], "stores": ["东湖店", "西街店"], "cats": ["面包", "饮品"]},
]

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"：{detail}" if detail else ""))
    return bool(ok)


def read_source():
    with (MATERIALS / "sales-2026h1.csv").open(encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        return header, [row for row in reader]


def stats(rows):
    cents = sum(int(Decimal(r[8]) * 100) for r in rows)
    return {"rows": len(rows), "cents": cents, "tickets": len({r[2] for r in rows}),
            "qty": sum(int(r[6]) for r in rows)}


def subset(rows, months, stores, cats):
    return [r for r in rows if (not months or r[0][:7] in months) and (not stores or r[3] in stores)
            and (not cats or r[4] in cats)]


NODE_SCRIPT = r"""
import { createRequire } from 'node:module'
import fs from 'node:fs'
const [html, scenariosPath, outDir] = process.argv.slice(2)
const { chromium } = createRequire(import.meta.url)(process.env.PW_MODULE)
const scenarios = JSON.parse(fs.readFileSync(scenariosPath, 'utf8'))
const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 375, height: 812 }, acceptDownloads: true, offline: true })
const external = []
await context.route('**/*', route => { const u = route.request().url(); if (u.startsWith('file:') || u.startsWith('blob:') || u.startsWith('data:')) return route.continue(); external.push(u); return route.abort() })
const page = await context.newPage()
const errors = []
page.on('pageerror', e => errors.push(String(e)))
await page.goto('file://' + html)
const result = { scenarios: [], external, errors }
const kpis = () => page.$$eval('#kpis .kpi', ds => ds.map(d => [d.querySelector('span').textContent, d.querySelector('strong').textContent]))
for (const s of scenarios) {
  await page.click('#reset')
  for (const [id, vals] of [['months', s.months], ['stores', s.stores], ['cats', s.cats]]) {
    await page.selectOption('#' + id, vals)
  }
  const k = await kpis()
  const rowCount = await page.textContent('#rowCount')
  const shownRows = await page.$$eval('#tbody tr', trs => trs.length)
  const [dl] = await Promise.all([page.waitForEvent('download'), page.click('#export')])
  const file = outDir + '/' + s.name + '.csv'
  await dl.saveAs(file)
  result.scenarios.push({ name: s.name, kpis: k, rowCount, shownRows, export: file, filename: dl.suggestedFilename() })
}
// 空态：来源里每个月份/门店/品类组合都有流水，只能在浏览器里临时注入一个不存在的月份选项来触发
await page.click('#reset')
await page.$eval('#months', s => { const o = document.createElement('option'); o.value = '2099-01'; o.textContent = '2099-01'; s.append(o) })
await page.selectOption('#months', ['2099-01'])
result.empty = { kpis: await kpis(), body: await page.textContent('#tbody') }
await browser.close()
console.log(JSON.stringify(result))
"""


def money_cents(text):
    digits = re.sub(r"[^0-9.]", "", text)
    return int(Decimal(digits) * 100) if digits else None


def browser_checks(html, source_rows):
    pw = os.environ.get("PW_MODULE", str(Path.home() / ".npm/_npx/e41f203b7505f1fb/node_modules/playwright"))
    node = shutil.which("node")
    if not check("浏览器核对环境", node and Path(pw).is_dir(), f"node={node} PW_MODULE={pw}"):
        return
    with tempfile.TemporaryDirectory(prefix="a264-accept-") as tmp:
        script, scen = Path(tmp) / "check.mjs", Path(tmp) / "scenarios.json"
        script.write_text(NODE_SCRIPT, encoding="utf-8")
        scen.write_text(json.dumps(SCENARIOS, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run([node, str(script), str(html), str(scen), tmp], capture_output=True, text=True,
                              env={**os.environ, "PW_MODULE": pw}, timeout=180, encoding="utf-8", errors="replace")
        if not check("浏览器脚本运行", proc.returncode == 0, (proc.stderr or "")[-400:].strip()):
            return
        res = json.loads(proc.stdout.strip().splitlines()[-1])
        check("断网打开无外部请求", not res["external"], ",".join(res["external"][:3]))
        check("页面无脚本错误", not res["errors"], "; ".join(res["errors"][:3]))
        for s, got in zip(SCENARIOS, res["scenarios"]):
            want = stats(subset(source_rows, s["months"], s["stores"], s["cats"]))
            k = dict(got["kpis"])
            amt = money_cents(k.get("总销售额", ""))
            tk = money_cents(k.get("去重小票数", ""))
            check(f"{s['name']} 总销售额联动", amt == want["cents"], f"看板 {k.get('总销售额')} / 复算 {want['cents'] / 100:.2f}")
            check(f"{s['name']} 去重小票数联动", tk is not None and tk // 100 == want["tickets"],
                  f"看板 {k.get('去重小票数')} / 复算 {want['tickets']}")
            per = round(want["cents"] / want["tickets"]) if want["tickets"] else None
            check(f"{s['name']} 客单价", money_cents(k.get("客单价", "")) == per, f"看板 {k.get('客单价')} / 复算 {per / 100 if per else None}")
            check(f"{s['name']} 销量", money_cents(k.get("销量（件）", "")) == want["qty"] * 100, f"看板 {k.get('销量（件）')} / 复算 {want['qty']}")
            check(f"{s['name']} 明细分页", f"共 {want['rows']:,} 行" in got["rowCount"] and got["shownRows"] == min(50, want["rows"]),
                  f"{got['rowCount']}，本页 {got['shownRows']} 行")
            raw = Path(got["export"]).read_bytes()
            check(f"{s['name']} 导出带 UTF-8 BOM", raw.startswith(b"\xef\xbb\xbf"))
            exported = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
            sub = subset(source_rows, s["months"], s["stores"], s["cats"])
            check(f"{s['name']} 导出列与原文件一致", exported[:1] == [COLUMNS])
            check(f"{s['name']} 导出等于当前筛选全量行", Counter(map(tuple, exported[1:])) == Counter(map(tuple, sub)),
                  f"导出 {len(exported) - 1} 行 / 复算 {len(sub)} 行")
        e = dict(res["empty"]["kpis"])
        check("空态提示与零值指标", "当前筛选没有流水" in res["empty"]["body"] and money_cents(e.get("总销售额", "x")) == 0
              and e.get("客单价") == "—", json.dumps(e, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    out = ap.parse_args().outputs.resolve()

    header, source = read_source()
    base = stats(source)
    dates = sorted(r[0] for r in source)
    check("来源列", header == COLUMNS, ",".join(header))
    check("来源复算行数", base["rows"] == EXPECTED["rows"], str(base["rows"]))
    check("来源复算金额", Decimal(base["cents"]) / 100 == EXPECTED["amount_yuan"], f"{base['cents'] / 100:.2f}")
    check("来源复算去重小票", base["tickets"] == EXPECTED["distinct_tickets"], str(base["tickets"]))
    check("来源日期范围", (dates[0], dates[-1]) == EXPECTED["date_range"], f"{dates[0]}~{dates[-1]}")
    check("来源金额=数量×单价", all(Decimal(r[6]) * Decimal(r[7]) == Decimal(r[8]) for r in source))

    htmls = sorted(out.glob("*.html")) if out.is_dir() else []
    if not check("产物中有看板 HTML", bool(htmls), ", ".join(p.name for p in htmls) or str(out)):
        return finish()
    html = htmls[0]
    page = html.read_text(encoding="utf-8")
    check("离线：无外链脚本/样式/字体", not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//|@import|url\(\s*["']?https?:""", page, re.I))
    for text in ("月份，可多选", "门店，可多选", "品类，可多选", "重置筛选", "导出当前筛选", "当前筛选没有流水", "虚构数据"):
        check(f"页面含「{text}」", text in page)
    m = re.search(r'<script id="dataset" type="application/json">(.*?)</script>', page, re.S)
    if not check("内嵌数据可解析", bool(m)):
        return finish()
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError as exc:
        check("内嵌数据是合法 JSON", False, str(exc))
        return finish()
    rows = [[str(v) for v in r] for r in data.get("rows", [])]
    check("内嵌列与来源一致", list(data.get("columns", [])) == COLUMNS)
    check("内嵌数据与来源逐行一致", Counter(map(tuple, rows)) == Counter(map(tuple, source)), f"内嵌 {len(rows)} 行")
    got = stats(rows) if rows and all(len(r) == 9 for r in rows) else {"rows": len(rows), "cents": None, "tickets": None}
    check("内嵌复算", got["rows"] == EXPECTED["rows"] and got["cents"] == base["cents"] and got["tickets"] == EXPECTED["distinct_tickets"],
          f"{got['rows']} 行 / {got['cents']} 分 / {got['tickets']} 小票")
    browser_checks(html, source)
    return finish()


def finish():
    passed, total = sum(RESULTS), len(RESULTS)
    print(f"结果：{passed}/{total} 通过" + ("，全部验收通过" if passed == total and total else ""))
    return 0 if total and passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
