#!/usr/bin/env python3
"""把模型写好的演示稿大纲 JSON 渲染成可编辑 PPTX（原生文本框、原生折线图、逐页备注）。
Run: "$PAM_PYTHON" render_deck.py --outline outline.json --out outputs/deck.pptx [--csv progress.csv]
Needs: python-pptx（Familiar Core 虚拟环境自带；PAM_PYTHON 指向它）。
大纲格式：{"title": str, "slides": [{"title": str, "bullets": [str], "notes": str,
          "chart": {"category_column": str, "series": [{"name": str, "column": str}], "percent": bool}}]}
图表数据只从 --csv 读取，空单元格保持空值（不补零、不预测）。
"""
import argparse
import csv
import json
import sys
from pathlib import Path

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.util import Emu, Pt

W, H = Emu(12192000), Emu(6858000)  # 16:9


def fail(msg: str) -> int:
    print(json.dumps({"status": "error", "error": msg}, ensure_ascii=False))
    return 2


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def number(cell: str):
    cell = (cell or "").strip()
    return float(cell) if cell else None


def add_text(slide, left, top, width, height, lines, size, bold=False):
    box = slide.shapes.add_textbox(left, top, width, height)
    tf = box.text_frame
    tf.word_wrap = True
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = line
        p.font.size = Pt(size)
        p.font.bold = bold
    return box


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outline", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--csv", type=Path)
    a = ap.parse_args()
    try:
        outline = json.loads(a.outline.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return fail(f"大纲读不了: {exc}")
    slides = outline.get("slides")
    if not isinstance(slides, list) or not slides:
        return fail("slides 必须是非空列表")
    rows = read_csv(a.csv) if a.csv else None
    prs = Presentation()
    prs.slide_width, prs.slide_height = W, H
    blank = prs.slide_layouts[6]
    charts = 0
    for i, spec in enumerate(slides, 1):
        if not isinstance(spec, dict) or not str(spec.get("title", "")).strip():
            return fail(f"第{i}页缺 title")
        notes = str(spec.get("notes", "")).strip()
        if not notes:
            return fail(f"第{i}页缺 notes")
        bullets = [str(b) for b in spec.get("bullets") or []]
        slide = prs.slides.add_slide(blank)
        add_text(slide, Emu(457200), Emu(300000), W - Emu(914400), Emu(800000), [spec["title"]], 28, bold=True)
        chart_spec = spec.get("chart")
        body_width = W - Emu(914400)
        if chart_spec:
            if rows is None:
                return fail("有图表页但没给 --csv")
            cat = chart_spec.get("category_column")
            if not rows or cat not in rows[0]:
                return fail(f"CSV 没有列 {cat}")
            data = CategoryChartData()
            data.categories = [r[cat] for r in rows]
            for s in chart_spec.get("series") or []:
                if s.get("column") not in rows[0]:
                    return fail(f"CSV 没有列 {s.get('column')}")
                data.add_series(s.get("name") or s["column"], [number(r[s["column"]]) for r in rows])
            gf = slide.shapes.add_chart(XL_CHART_TYPE.LINE_MARKERS, Emu(457200), Emu(1250000), Emu(6600000), Emu(5000000), data)
            chart = gf.chart
            chart.has_legend = True
            chart.legend.position = XL_LEGEND_POSITION.BOTTOM
            chart.legend.include_in_layout = False
            if chart_spec.get("percent"):
                chart.value_axis.tick_labels.number_format = "0%"
                chart.value_axis.tick_labels.number_format_is_linked = False
            charts += 1
            body_left, body_width = Emu(7300000), W - Emu(7300000) - Emu(457200)
        else:
            body_left = Emu(457200)
        if bullets:
            add_text(slide, body_left, Emu(1250000), body_width, H - Emu(1650000), ["• " + b for b in bullets], 16)
        slide.notes_slide.notes_text_frame.text = notes
    a.out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(a.out)
    print(json.dumps({"status": "ok", "out": str(a.out), "slides": len(slides), "native_charts": charts}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
