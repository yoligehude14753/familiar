#!/usr/bin/env python3
"""a-172 验收：独立读取运行产物里的漏斗 JSON、HTML 和分析结论，对照本包来源 CSV 逐条机械核对。
怎么跑：python3 -I scripts/accept.py --outputs <产物目录>
需要：Python 3.10+ 标准库；浏览器核对需要 node 与 playwright（PW_MODULE 指向 playwright 包目录）。
检查：来源复算 1000→200→80→20 得 20.0%/40.0%/25.0% 及 2.0% 整体；JSON 与来源逐行一致且 SHA256 匹配；
HTML 离线且内嵌数据与来源一致；浏览器断网打开后改访客数为 300 得 6.7%，标记移动正确；
analysis.md 含 2.0%、800、待验证至少三次、不含显著/导致等语言。
全部通过 exit 0，否则 exit 1。
"""
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
MATERIALS = PACKAGE / "fixtures/demo/materials"
CSV_PATH = MATERIALS / "funnel-2026-10.csv"
EXPECTED_SHA256 = "25262d24c90e579472f3ff8cd8eefde97527a473e09be521dcdeb59a74c1aa88"
EXPECTED_COUNTS = [1000, 200, 80, 20]
EXPECTED_CONTEXT = {"start": "2026-10-01", "end": "2026-10-31", "cohort": "同期店铺去重访客封闭人群"}
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"：{detail}" if detail else ""))
    return bool(ok)


def read_source():
    with CSV_PATH.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if set(reader.fieldnames or []) != {"step", "metric", "users", "note"}:
            return None
        return [r for r in reader]


def pct(a, b):
    if not b:
        return None
    d = Decimal(a) * 100 / Decimal(b)
    return str(d.quantize(Decimal(".1")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", required=True)
    a = ap.parse_args()
    out = Path(a.outputs)
    if not out.is_dir():
        sys.exit(f"产物目录不存在：{out}")

    # 1. 来源复算
    source = read_source()
    if not check("来源 CSV 可读", source):
        return 1
    if not check("来源四阶段", len(source) == 4):
        return 1
    counts = [int(r["users"]) for r in source]
    check("来源人数", counts == EXPECTED_COUNTS, f"{counts}")
    conversions = [pct(counts[i + 1], counts[i]) for i in range(3)]
    check("来源转化率", conversions == ["20.0", "40.0", "25.0"], f"{conversions}")
    losses = [counts[i] - counts[i + 1] for i in range(3)]
    check("来源流失人数", losses == [800, 120, 60], f"{losses}")
    loss_pcts = [pct(losses[i], counts[i]) for i in range(3)]
    check("来源流失率", loss_pcts == ["80.0", "60.0", "75.0"], f"{loss_pcts}")
    overall = pct(counts[-1], counts[0])
    check("来源整体转化", overall == "2.0", overall)
    sha = hashlib.sha256(CSV_PATH.read_bytes()).hexdigest()
    check("来源 SHA256", sha == EXPECTED_SHA256, sha[:16])

    # 2. JSON 产物
    json_path = out / "funnel.json"
    if not check("产物中有 JSON", json_path.is_file()):
        return 1
    try:
        j = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as e:
        check("JSON 可解析", False, str(e))
        return 1
    check("JSON 可解析", True)
    check("JSON 有 rows", "rows" in j and isinstance(j["rows"], list))
    check("JSON 三行", len(j.get("rows", [])) == 3)
    if len(j.get("rows", [])) == 3:
        r = j["rows"]
        check("JSON 转化率", [x["conversion_pct"] for x in r] == ["20.0", "40.0", "25.0"])
        check("JSON 流失人数", [x["lost"] for x in r] == [800, 120, 60])
        check("JSON 流失率", [x["loss_pct"] for x in r] == ["80.0", "60.0", "75.0"])
        check("JSON 分母", [x["denominator"] for x in r] == [1000, 200, 80])
        check("JSON 用户数", [x["users"] for x in r] == [200, 80, 20])
        check("JSON 最大流失人数标记", [x["most_lost"] for x in r] == [True, False, False])
        check("JSON 最大流失率标记", [x["highest_loss_rate"] for x in r] == [True, False, False])
    check("JSON 整体转化", j.get("overall_pct") == "2.0", j.get("overall_pct"))
    check("JSON 输入哈希", j.get("input_sha256") == EXPECTED_SHA256, j.get("input_sha256", "")[:16])
    ctx = j.get("context", {})
    check("JSON 时间窗起", ctx.get("start") == EXPECTED_CONTEXT["start"])
    check("JSON 时间窗止", ctx.get("end") == EXPECTED_CONTEXT["end"])
    check("JSON 人群口径", ctx.get("cohort") == EXPECTED_CONTEXT["cohort"])
    stages = j.get("stages", [])
    check("JSON 阶段名称", [s.get("metric") for s in stages] == ["访客数", "加购人数", "下单买家数", "支付买家数"])

    # 3. HTML 产物
    html_path = out / "funnel.html"
    if not check("产物中有 HTML", html_path.is_file()):
        return 1
    html = html_path.read_text(encoding="utf-8")
    check("HTML 离线无外链脚本", "src=" not in html or all(s in html for s in ['src="data:', 'src="blob:']))
    check("HTML 离线无外链样式", "href=" not in html or 'href="http' not in html)
    check("HTML 含标题", "转化漏斗分析" in html)
    check("HTML 含示例数据说明", "示例数据" in html or "可修改" in html)
    check("HTML 含整体转化率", "整体转化率" in html)
    check("HTML 含漏斗图", "漏斗图" in html or "bars" in html)
    embedded = re.search(r'<script[^>]*id="data"[^>]*>(.*?)</script>', html, re.DOTALL)
    if check("HTML 内嵌数据", embedded):
        try:
            data = json.loads(embedded.group(1))
            check("HTML 内嵌数据可解析", True)
            check("HTML 内嵌行数", len(data.get("rows", [])) == 4, str(len(data.get("rows", []))))
            if len(data.get("rows", [])) == 4:
                check("HTML 内嵌阶段人数", [int(x["users"]) for x in data["rows"]] == [1000, 200, 80, 20])
        except Exception as e:
            check("HTML 内嵌数据可解析", False, str(e))

    # 4. 浏览器交互核对
    pw = os.environ.get("PW_MODULE", str(Path.home() / ".npm/_npx/e41f203b7505f1fb/node_modules/playwright"))
    node = shutil.which("node")
    if not check("浏览器核对环境", node and Path(pw).is_dir(), f"node={node} PW_MODULE={pw}"):
        print("跳过浏览器核对")
    else:
        script = PACKAGE / "scripts" / "accept_browser.mjs"
        script.write_text("""import { createRequire } from 'node:module'
const { chromium } = createRequire(import.meta.url)(process.env.PW_MODULE)
const [, , html] = process.argv
const browser = await chromium.launch({headless: true})
const page = await browser.newPage({viewport: {width: 1440, height: 900}})
const requests = []
page.on('request', req => requests.push(req.url()))
await page.goto('file://' + html)
const overall = await page.locator('#overall').innerText()
if (!overall.includes('2.0%')) throw Error('默认整体转化率不是 2.0%')
await page.getByLabel('访客数', {exact: true}).fill('300')
await page.waitForTimeout(500)
const updated = await page.locator('#overall').innerText()
if (!updated.includes('6.7%')) throw Error('访客改 300 后整体转化率不是 6.7%')
const rows = await page.locator('tbody tr').all()
if (rows.length !== 3) throw Error('表格不是三行')
const row1 = await rows[1].innerText()
if (!row1.includes('流失人数最多')) throw Error('第二行未标流失人数最多')
const row2 = await rows[2].innerText()
if (!row2.includes('流失比例最高')) throw Error('第三行未标流失比例最高')
await page.getByLabel('支付买家数', {exact: true}).fill('100')
await page.waitForTimeout(500)
const err = await page.locator('#error').innerText()
if (!err.includes('结论已暂停') && !err.includes('后一步大于')) throw Error('非法输入未暂停')
const body = await page.locator('#body').innerText()
if (body.trim()) throw Error('非法输入时旧结论未清空')
const external = requests.filter(u => u !== page.url())
if (external.length) throw Error('页面发起了外部请求：' + external[0])
await page.setViewportSize({width: 375, height: 812})
const scroll = await page.evaluate('document.documentElement.scrollWidth <= innerWidth')
if (!scroll) throw Error('375 宽度出现横向滚动')
await browser.close()
process.stdout.write('browser_ok\\n')
""", encoding="utf-8")
        try:
            proc = subprocess.run([node, str(script), str(html_path.resolve())], capture_output=True, text=True,
                                  env={**os.environ, "PW_MODULE": pw}, timeout=60, encoding="utf-8", errors="replace")
            if check("浏览器脚本运行", proc.returncode == 0, proc.stderr.strip() if proc.returncode else ""):
                check("浏览器核对通过", "browser_ok" in proc.stdout)
        except subprocess.TimeoutExpired:
            check("浏览器脚本运行", False, "超时")
        except Exception as e:
            check("浏览器脚本运行", False, str(e))

    # 5. 分析结论
    md_path = out / "analysis.md"
    if not check("产物中有分析结论", md_path.is_file()):
        return 1
    md = md_path.read_text(encoding="utf-8")
    check("结论含整体转化率", "2.0" in md, "需要 2.0")
    check("结论含最大流失环节", "访客" in md and "加购" in md)
    check("结论含最大流失人数", "800" in md)
    check("结论含最大流失率", "80.0" in md or "80%" in md)
    check("结论含待验证标记", md.count("待验证") >= 3, f"出现 {md.count('待验证')} 次")
    check("结论不含显著性语言", "显著" not in md and "p值" not in md.lower() and "p-value" not in md.lower())
    check("结论不含因果语言", "导致" not in md and "造成" not in md)
    check("结论含样本提醒", any(w in md for w in ["样本", "小样本", "人数较少"]))

    passed = sum(RESULTS)
    print(f"\n结果：{passed}/{len(RESULTS)} 通过" + ("，全部验收通过" if passed == len(RESULTS) else f"，{len(RESULTS) - passed} 项失败"))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
