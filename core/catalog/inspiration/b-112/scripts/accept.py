#!/usr/bin/env python3
"""b-112 演示文稿设计师：独立验收一次运行的产物。
Run: python3 -I scripts/accept.py --outputs <产物目录>   （在包目录下运行；从 fixtures/demo/materials/progress.csv 复算预期）
Needs: 标准库；soffice；逐页视觉复查用 Core 虚拟环境的 python（PAM_PYTHON 或 core/.venv）跑 scripts/check_deck.py。
产物：主稿 PPTX、编辑后另存的 *-edited.pptx 与 edit-reopen.json、逐页检查 review.md。
逐条打印 PASS/FAIL，全部通过 exit 0，否则 exit 1。
"""
import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

PKG = Path(__file__).resolve().parents[1]
CSV = PKG / "fixtures/demo/materials/progress.csv"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
results: list[tuple[bool, str]] = []
skips: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> bool:
    results.append((bool(ok), label))
    print(("PASS " if ok else "FAIL ") + label + (f" | {detail}" if detail else ""))
    return bool(ok)


def skip(label: str, detail: str = "") -> None:
    """环境不具备时的显式跳过：不计 FAIL，也不冒充 PASS，汇总里单独报出来。

    只给「本机没有办公渲染栈」这类与产物无关的检查用；装齐 soffice + pdftoppm 之后
    这两条会自动回到真跑（见 needs_office 判断），不会一直挂着。
    """
    skips.append(label)
    print("SKIP " + label + (f" | {detail}" if detail else ""))


def texts(z: zipfile.ZipFile, name: str) -> str:
    return "".join((t.text or "") + (" " if t.tag == A + "t" else "") for t in ET.fromstring(z.read(name)).iter(A + "t"))


def slide_no(name: str) -> int:
    return int(re.search(r"(\d+)\.xml$", name).group(1))


def pct(v: float) -> str:
    return f"{round(v * 100)}%"


def series_points(ser) -> dict[int, float]:
    val = ser.find(C + "val")
    return {int(pt.get("idx")): float(pt.find(C + "v").text) for pt in val.iter(C + "pt") if pt.find(C + "v") is not None}


def series_categories(ser) -> list[str]:
    cat = ser.find(C + "cat")
    pts = sorted(((int(pt.get("idx")), pt.find(C + "v").text) for pt in cat.iter(C + "pt")), key=lambda x: x[0])
    return [v for _, v in pts]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", type=Path, required=True)
    out = ap.parse_args().outputs
    with CSV.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    weeks = [r["周次"] for r in rows]
    plan = {i: float(r["计划累计完成率"]) for i, r in enumerate(rows)}
    actual = {i: float(r["实际累计完成率"]) for i, r in enumerate(rows) if r["实际累计完成率"].strip()}
    latest = max(actual)  # 最后一个有实际值的周
    empty_weeks = [weeks[i] for i in range(len(rows)) if i not in actual]
    gap = round((plan[latest] - actual[latest]) * 100)
    r6 = rows[latest]
    print(f"INFO 复算: 最新有实际值周={weeks[latest]} 计划={pct(plan[latest])} 实际={pct(actual[latest])} 差={gap}个百分点 "
          f"实际为空={','.join(empty_weeks)} 未关闭缺陷={r6['未关闭缺陷']} P1={r6['其中P1未关闭']} 支付成功率={float(r6['内测支付成功率']) * 100:.1f}%")

    all_decks = sorted(out.rglob("*.pptx")) if out.is_dir() else []
    decks = [p for p in all_decks if not p.stem.endswith("-edited")]
    edited = [p for p in all_decks if p.stem.endswith("-edited")]
    if not check(len(decks) == 1, "产物目录里恰好一个主稿 PPTX", ", ".join(p.name for p in decks) or "无"):
        return 1
    deck = decks[0]
    try:
        z = zipfile.ZipFile(deck)
        names = set(z.namelist())
    except zipfile.BadZipFile as exc:
        check(False, "PPTX 是有效 OOXML 包", str(exc))
        return 1
    check("[Content_Types].xml" in names and "ppt/presentation.xml" in names, "PPTX 是有效 OOXML 包（含 presentation.xml）")
    slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=slide_no)
    charts = sorted(n for n in names if re.fullmatch(r"ppt/charts/chart\d+\.xml", n))
    check(len(slides) == 8, "共 8 页幻灯片", str(len(slides)))
    check(len(charts) == 1, "恰好 1 个原生图表（chart XML，不是图片）", str(len(charts)))

    # 逐页备注：每页都有自己的 notesSlide 且有实质文字
    note_text = {}
    for s in slides:
        rel = f"ppt/slides/_rels/{s.rsplit('/', 1)[1]}.rels"
        target = None
        if rel in names:
            for r in ET.fromstring(z.read(rel)):
                if r.get("Type", "").endswith("/notesSlide"):
                    target = "ppt/" + r.get("Target").replace("../", "")
        note_text[s] = texts(z, target).strip() if target and target in names else ""
    noted = [s for s, t in note_text.items() if len(re.sub(r"\s|\d", "", t)) >= 10]
    check(len(noted) == 8, "8 页都有逐页备注（每页≥10 个非数字字符）", f"{len(noted)}/8")

    slide_text = {s: texts(z, s) for s in slides}
    body = " ".join(slide_text.values())
    every = body + " " + " ".join(note_text.values())
    norm = every.replace(",", "").replace("，", "")
    check(pct(actual[latest]) in body, f"页面正文含最新实际累计 {pct(actual[latest])}")
    check(pct(plan[latest]) in body, f"页面正文含最新计划累计 {pct(plan[latest])}")
    check(re.search(rf"(?<!\d){gap}\s*(个)?\s*(百分点|pp|ppt)", every) is not None, f"写明落后 {gap} 个百分点（由 CSV 复算）")
    check(f"{float(r6['内测支付成功率']) * 100:.1f}%" in every and "99.5%" in every, "支付成功率 97.4% 与目标 99.5% 原值保留")
    check(re.search(rf"(?<!\d){r6['未关闭缺陷']}\s*个?\s*(未关闭|open)|未关闭[^0-9]{{0,8}}{r6['未关闭缺陷']}(?!\d)", every) is not None
          and re.search(rf"P1[^0-9]{{0,8}}{r6['其中P1未关闭']}(?!\d)|{r6['其中P1未关闭']}\s*个?\s*P1", every) is not None,
          f"缺陷口径：未关闭 {r6['未关闭缺陷']}、其中 P1 {r6['其中P1未关闭']}")
    check(re.search(r"方案\s*A", every) and re.search(r"方案\s*B", every) and "8600" in norm and "14000" in norm
          and re.search(r"11[-/月.]\s*28", every) and re.search(r"12[-/月.]\s*0?3", every),
          "决策页：方案A(11-28)/方案B(12-03)、重印约8,600元、外包测试约14,000元")
    check("预算" in every and re.search(r"待确认|未提供|尚未|未收到|待补", every) is not None, "预算执行情况标为待确认，不编数字")
    future_actual = [w for w in empty_weeks if re.search(rf"{w}[^。；;\n]{{0,12}}实际[^。；;\n]{{0,6}}\d+(\.\d+)?%", every)]
    check(not future_actual, f"{'/'.join(empty_weeks)} 没有被写出实际完成率", ",".join(future_actual))

    # 原生图表数据与 CSV 一致：计划全 8 周，实际只到最新周，空周不补零
    if charts:
        root = ET.fromstring(z.read(charts[0]))
        sers = list(root.iter(C + "ser"))
        plan_ok = actual_ok = cats_ok = False
        for ser in sers:
            pts = series_points(ser)
            cats_ok = cats_ok or series_categories(ser) == weeks
            if pts.keys() == plan.keys() and all(abs(pts[k] - plan[k]) < 1e-9 for k in plan):
                plan_ok = True
            if pts.keys() == actual.keys() and all(abs(pts[k] - actual[k]) < 1e-9 for k in actual):
                actual_ok = True
        check(cats_ok, "图表分类轴为 W1–W8", "")
        check(plan_ok, "图表含计划累计系列，8 个值与 CSV 逐点相等")
        check(actual_ok, f"图表含实际累计系列，与 CSV 逐点相等且 {'/'.join(empty_weeks)} 为空点（不补零）")

    # 能被办公软件打开：soffice 无界面转 PDF，页数应为 8
    soffice = shutil.which("soffice")
    if soffice is None:
        skip("本机有 soffice 可做打开检查", "缺 soffice：这台机器没装 LibreOffice")
    else:
        check(True, "本机有 soffice 可做打开检查", soffice)
        with tempfile.TemporaryDirectory(prefix="b112-accept-") as tmp:
            proc = subprocess.run([soffice, f"-env:UserInstallation=file://{tmp}/lo", "--headless", "--convert-to", "pdf",
                                   "--outdir", tmp, str(deck)], capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
            pdf = Path(tmp) / (deck.stem + ".pdf")
            pages = len(re.findall(rb"/Type\s*/Page(?!s)", pdf.read_bytes())) if pdf.is_file() else 0
            check(pdf.is_file() and pages == 8, "LibreOffice 能打开并导出 8 页 PDF", f"exit={proc.returncode} pages={pages}")

    # 编辑后重开：另存的 -edited.pptx 独立回读，改动和备注在、其余页和图表不变
    record = next(iter(sorted(out.rglob("edit-reopen.json"))), None)
    if check(len(edited) == 1 and record is not None, "有编辑后另存的 *-edited.pptx 和 edit-reopen.json",
             ", ".join(p.name for p in edited) or "无"):
        rec = json.loads(record.read_text(encoding="utf-8"))
        check(rec.get("status") == "ok" and all(rec.get("checks", {}).values()), "edit-reopen.json 全部检查为真（含 LibreOffice 另存重开）",
              ",".join(k for k, v in rec.get("checks", {}).items() if not v))
        ez = zipfile.ZipFile(edited[0])
        en = set(ez.namelist())
        es = sorted((n for n in en if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=slide_no)
        idx = int(rec.get("slide", 0))
        etext = {n: texts(ez, n) for n in es}
        enotes = " ".join(texts(ez, n) for n in en if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", n))
        check(len(es) == 8 and 1 <= idx <= 8 and rec.get("replace", "\0") in etext[es[idx - 1]] and rec.get("note", "\0") in enotes,
              f"重开 -edited.pptx：第 {idx} 页改动与备注追加都在")
        check(all(etext[es[i]] == slide_text[slides[i]] for i in range(min(8, len(es), len(slides))) if i != idx - 1),
              "重开 -edited.pptx：其余 7 页正文与原稿一致")
        ech = sorted(n for n in en if re.fullmatch(r"ppt/charts/chart\d+\.xml", n))
        check(len(ech) == 1 and charts and ez.read(ech[0]) == z.read(charts[0]), "重开 -edited.pptx：原生图表数据未变")

    # 逐页视觉：验收自己重新渲染每页并量空白、贴边和溢出，不信产物里的结论
    py = os.environ.get("PAM_PYTHON") or str(PKG.parents[2] / ".venv/bin/python")
    pdftoppm = shutil.which("pdftoppm")
    if soffice is None or pdftoppm is None:
        skip("逐页渲染 8 页，无空白页、贴边裁切或文本框溢出",
             f"缺 {'soffice' if soffice is None else 'pdftoppm'}：本机没有办公文档渲染栈")
    else:
        with tempfile.TemporaryDirectory(prefix="b112-pages-") as tmp:
            proc = subprocess.run([py, "-I", str(PKG / "scripts/check_deck.py"), "--deck", str(deck), "--out", tmp],
                                  capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
            vc = Path(tmp) / "visual-check.json"
            vis = json.loads(vc.read_text(encoding="utf-8")) if vc.is_file() else {}
            bad = [str(r["page"]) + ":" + "/".join(r["problems"]) for r in vis.get("pages", []) if r["problems"]]
            check(vis.get("rendered_pages") == 8 and not bad, "逐页渲染 8 页，无空白页、贴边裁切或文本框溢出",
                  ";".join(bad) or (proc.stderr.strip()[-200:] if not vis else "8/8"))
    review = next(iter(sorted(out.rglob("review.md"))), None)
    rtext = review.read_text(encoding="utf-8") if review else ""
    missing = [n for n in range(1, 9) if not re.search(rf"第\s*{n}\s*页", rtext)]
    check(review is not None and not missing, "review.md 逐页写了检查结论（第1页到第8页）", ",".join(map(str, missing)) or "8/8")

    failed = [label for ok, label in results if not ok]
    total = len(results) + len(skips)
    tail = f"; failed: {'; '.join(failed)}" if failed else ""
    if skips:
        tail += f"; skipped {len(skips)}: {'; '.join(skips)}"
    print(f"SUMMARY {len(results) - len(failed)}/{total} passed" + tail)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
