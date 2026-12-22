#!/usr/bin/env python3
"""Render the reviewed 14-page research master with checked fields, a native chart and per-page source notes.
Run: python3 render_deck.py --template ib_master.pptx --data deck-data.json --out outputs/research-deck.pptx [--preview outputs/research-deck.pdf]
Needs: Python 3.10+ standard library; --preview also needs LibreOffice (soffice) on PATH. No network.
deck-data.json keys: fields (27 template fields), static_text (exact old text -> new text), page_notes ("1".."14" -> note),
chart {slide, title, unit, categories[], series[{name, values[]}]}.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

LIMITS = {"cover_title": 28, "cover_subtitle": 80, "disclaimer_body": 600,
          **{f"es_b{i}": 90 for i in range(1, 4)}, **{f"kpi{i}_value": 12 for i in range(1, 5)},
          "th_lead": 70, **{f"th_b{i}": 110 for i in range(1, 4)}, "mk_lead": 70,
          **{f"mk_b{i}": 110 for i in range(1, 3)}, **{f"cp_r{i}": 95 for i in range(1, 4)},
          **{f"rk_b{i}": 110 for i in range(1, 4)}, "rec_action": 4, "rec_target": 8, "rec_upside": 8, "closing_tagline": 60}
SLIDE = re.compile(r"ppt/slides/slide(\d+)\.xml")
CHART_CT = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
XLSX_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
NOTE_LIMIT = 90


def fail(errors: list[str]) -> int:
    print(json.dumps({"status": "blocked", "errors": errors, "outputs": []}, ensure_ascii=False, indent=2))
    return 2


def check(data: dict, slide_count: int) -> list[str]:
    errors = []
    fields = data.get("fields")
    if not isinstance(fields, dict):
        return ["fields 必须是对象"]
    if set(fields) != set(LIMITS):
        errors.append(f"27字段不匹配: missing={sorted(set(LIMITS) - set(fields))} extra={sorted(set(fields) - set(LIMITS))}")
    for key, limit in LIMITS.items():
        value = fields.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{key} 为空或不是字符串")
        elif len(value) > limit:
            errors.append(f"{key} 超长 {len(value)}>{limit}，会溢出版面")
        elif re.search(r"[{}]", value):
            errors.append(f"{key} 含花括号")
    notes = data.get("page_notes")
    if not isinstance(notes, dict):
        errors.append("page_notes 必须是对象")
    else:
        for n in range(1, slide_count + 1):
            note = notes.get(str(n))
            if not isinstance(note, str) or not note.strip():
                errors.append(f"第{n}页缺来源说明 page_notes['{n}']")
            elif len(note) > NOTE_LIMIT:
                errors.append(f"第{n}页来源说明超长 {len(note)}>{NOTE_LIMIT}")
    static = data.get("static_text", {})
    if not isinstance(static, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in static.items()):
        errors.append("static_text 必须是 旧文字->新文字 的字符串映射")
    chart = data.get("chart")
    if not isinstance(chart, dict):
        errors.append("chart 必须是对象")
    else:
        cats, series = chart.get("categories"), chart.get("series")
        if not isinstance(cats, list) or len(cats) < 2 or not all(isinstance(c, str) for c in cats):
            errors.append("chart.categories 至少两个字符串")
        if not isinstance(series, list) or not series:
            errors.append("chart.series 不能为空")
        else:
            for s in series:
                vals = s.get("values") if isinstance(s, dict) else None
                if not isinstance(vals, list) or not isinstance(cats, list) or len(vals) != len(cats) \
                        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
                    errors.append("chart.series.values 必须是与 categories 等长的数字数组")
        if not isinstance(chart.get("slide"), int) or not 1 <= chart["slide"] <= slide_count:
            errors.append("chart.slide 必须是页码")
        for key in ("title", "unit"):
            if not isinstance(chart.get(key), str) or not chart[key].strip():
                errors.append(f"chart.{key} 必填")
    return errors


def replace_texts(xml: str, fields: dict, static: dict) -> tuple[str, set[str]]:
    used = set()

    def sub(match: re.Match) -> str:
        text = match.group(2)
        raw = (text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">"))
        if raw in static:
            used.add(raw)
            raw = static[raw]
        raw = re.sub(r"\{([a-z0-9_]+)\}", lambda m: fields.get(m.group(1), m.group(0)), raw)
        lines = raw.split("\n")
        return match.group(1) + escape(lines[0]) + match.group(3) if len(lines) == 1 else \
            match.group(1) + escape(" ".join(lines)) + match.group(3)

    fitted: list[str] = []

    def per_shape(m: re.Match) -> str:
        sp = m.group(0)
        has_field = re.search(r"\{[a-z0-9_]+\}", sp) is not None
        sp = re.sub(r"(<a:t>)([^<]*)(</a:t>)", sub, sp)
        if has_field:
            sp, note = fit_shape(sp)
            if note:
                fitted.append(note)
        return sp

    xml = re.sub(r"<p:sp>.*?</p:sp>", per_shape, xml, flags=re.S)
    xml = re.sub(r"(<a:t>)([^<]*)(</a:t>)", sub, xml)  # table cells and other frames
    FITTED.extend(fitted)
    return xml, used


FITTED: list[str] = []


NOTE_X, NOTE_CX, NOTE_CY, SLIDE_CY = 4206240, 6217920, 200000, 6858000


def note_y(xml: str) -> int:
    """Footer row by default; move below any shape that would overlap the note box."""
    y = 6492240
    for m in re.finditer(r'<a:off x="(\d+)" y="(\d+)"/><a:ext cx="(\d+)" cy="(\d+)"', xml):
        x0, y0, cx, cy = map(int, m.groups())
        if cx >= 12000000 or cy >= SLIDE_CY - 10:  # full-slide backgrounds
            continue
        if x0 < NOTE_X + NOTE_CX and x0 + cx > NOTE_X and y0 < y + NOTE_CY and y0 + cy > y:
            y = max(y, y0 + cy + 9144)
    return min(y, SLIDE_CY - NOTE_CY)


EMU_PER_PT = 12700


def text_width_pt(text: str, size_pt: float) -> float:
    """Rough advance width: CJK and full-width glyphs ~1em, others ~0.55em."""
    return sum(size_pt if ord(ch) > 0x2E7F else size_pt * 0.55 for ch in text)


def fit_shape(sp: str) -> tuple[str, str | None]:
    """Shrink run font sizes in one text shape until its text fits the box; returns (xml, note)."""
    ext = re.search(r'<a:ext cx="(\d+)" cy="(\d+)"', sp)
    sizes = [int(x) for x in re.findall(r'<a:rPr[^>]* sz="(\d+)"', sp)]
    if not ext or not sizes:
        return sp, None
    width_pt, height_pt = int(ext.group(1)) / EMU_PER_PT, int(ext.group(2)) / EMU_PER_PT
    paragraphs = ["".join(re.findall(r"<a:t>([^<]*)</a:t>", para)) for para in re.findall(r"<a:p>.*?</a:p>", sp, re.S)]
    size = max(sizes) / 100

    def needed(sz: float) -> float:
        lines = sum(max(1, -(-text_width_pt(t, sz) // width_pt)) for t in paragraphs if t) or 1
        return lines * sz * 1.2

    scale = 1.0
    # Allow the box to grow downwards a little (spAutoFit), but never past 1.6x its height.
    while needed(size * scale) > height_pt * 1.6 and scale > 0.3:
        scale -= 0.05
    if scale >= 1.0:
        return sp, None
    sp = re.sub(r'(<a:rPr[^>]* sz=")(\d+)(")', lambda m: f"{m.group(1)}{int(int(m.group(2)) * scale)}{m.group(3)}", sp)
    return sp, f"字号缩至{round(scale * 100)}%以免溢出: {''.join(paragraphs)[:20]}"


def note_shape(text: str, shape_id: int, y: int) -> str:
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{shape_id}" name="Source Note"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{NOTE_X}" y="{y}"/><a:ext cx="{NOTE_CX}" cy="{NOTE_CY}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>'
            '<p:txBody><a:bodyPr wrap="square" anchor="t" lIns="0" rIns="0" tIns="0" bIns="0"><a:normAutofit/></a:bodyPr><a:lstStyle/>'
            '<a:p><a:pPr algn="ctr"/><a:r><a:rPr lang="zh-CN" sz="700" b="0" i="0"><a:solidFill><a:srgbClr val="7A8293"/></a:solidFill>'
            '<a:latin typeface="Helvetica Neue"/><a:ea typeface="PingFang SC"/></a:rPr>'
            f'<a:t>{escape(text)}</a:t></a:r></a:p></p:txBody></p:sp>')


def chart_frame(shape_id: int, rid: str) -> str:
    return (f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{shape_id}" name="Financial Chart"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>'
            '<p:xfrm><a:off x="6400800" y="3474720"/><a:ext cx="5334000" cy="2880360"/></p:xfrm>'
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
            f'<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="{rid}"/>'
            '</a:graphicData></a:graphic></p:graphicFrame>')


def col(i: int) -> str:
    return chr(ord("A") + i)


def chart_xml(chart: dict) -> str:
    cats, series = chart["categories"], chart["series"]
    n = len(cats)
    cat_pts = "".join(f'<c:pt idx="{i}"><c:v>{escape(c)}</c:v></c:pt>' for i, c in enumerate(cats))
    colors = ["001E3C", "C4953A", "7A8293"]
    sers = []
    for si, s in enumerate(series):
        vals = "".join(f'<c:pt idx="{i}"><c:v>{v}</c:v></c:pt>' for i, v in enumerate(s["values"]))
        c = col(si + 1)
        sers.append(
            f'<c:ser><c:idx val="{si}"/><c:order val="{si}"/>'
            f'<c:tx><c:strRef><c:f>Sheet1!${c}$1</c:f><c:strCache><c:ptCount val="1"/><c:pt idx="0"><c:v>{escape(s["name"])}</c:v></c:pt></c:strCache></c:strRef></c:tx>'
            f'<c:spPr><a:solidFill><a:srgbClr val="{colors[si % 3]}"/></a:solidFill></c:spPr><c:invertIfNegative val="0"/>'
            '<c:dLbls><c:numFmt formatCode="0.0" sourceLinked="0"/><c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>'
            '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="800"/></a:pPr><a:endParaRPr lang="en-US"/></a:p></c:txPr>'
            '<c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/><c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
            f'<c:cat><c:strRef><c:f>Sheet1!$A$2:$A${n + 1}</c:f><c:strCache><c:ptCount val="{n}"/>{cat_pts}</c:strCache></c:strRef></c:cat>'
            f'<c:val><c:numRef><c:f>Sheet1!${c}$2:${c}${n + 1}</c:f><c:numCache><c:formatCode>General</c:formatCode><c:ptCount val="{n}"/>{vals}</c:numCache></c:numRef></c:val>'
            '</c:ser>')
    title = escape(f'{chart["title"]}（{chart["unit"]}）')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<c:roundedCorners val="0"/><c:chart>'
            f'<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="1000" b="1"/></a:pPr><a:r><a:rPr lang="zh-CN" sz="1000" b="1"/><a:t>{title}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>'
            '<c:autoTitleDeleted val="0"/><c:plotArea><c:layout/>'
            '<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/><c:varyColors val="0"/>'
            + "".join(sers) +
            '<c:gapWidth val="60"/><c:axId val="111"/><c:axId val="222"/></c:barChart>'
            '<c:catAx><c:axId val="111"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="b"/>'
            '<c:numFmt formatCode="General" sourceLinked="0"/><c:tickLblPos val="nextTo"/>'
            '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="800"/></a:pPr><a:endParaRPr lang="en-US"/></a:p></c:txPr>'
            '<c:crossAx val="222"/><c:crosses val="autoZero"/><c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/></c:catAx>'
            '<c:valAx><c:axId val="222"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="l"/>'
            '<c:majorGridlines><c:spPr><a:ln w="3175"><a:solidFill><a:srgbClr val="E0E0E0"/></a:solidFill></a:ln></c:spPr></c:majorGridlines>'
            '<c:numFmt formatCode="General" sourceLinked="1"/><c:tickLblPos val="nextTo"/>'
            '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="800"/></a:pPr><a:endParaRPr lang="en-US"/></a:p></c:txPr>'
            '<c:crossAx val="111"/><c:crosses val="autoZero"/><c:crossBetween val="between"/></c:valAx></c:plotArea>'
            + ('<c:legend><c:legendPos val="b"/><c:overlay val="0"/></c:legend>' if len(series) > 1 else '') +
            '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>'
            '<c:externalData r:id="rId1"><c:autoUpdate val="0"/></c:externalData></c:chartSpace>')


def workbook(chart: dict) -> bytes:
    """Minimal editable workbook behind the chart, so PowerPoint 'Edit Data' opens the same numbers."""
    rows = [["期间"] + [s["name"] for s in chart["series"]]]
    rows += [[c] + [s["values"][i] for s in chart["series"]] for i, c in enumerate(chart["categories"])]

    def cell(ref: str, v) -> str:
        if isinstance(v, str):
            return f'<c r="{ref}" t="inlineStr"><is><t>{escape(v)}</t></is></c>'
        return f'<c r="{ref}"><v>{v}</v></c>'

    sheet = "".join(f'<row r="{r + 1}">' + "".join(cell(f"{col(ci)}{r + 1}", v) for ci, v in enumerate(row)) + "</row>"
                    for r, row in enumerate(rows))
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{sheet}</sheetData></worksheet>',
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name, body)
    return buf.getvalue()


def narrow_text_boxes(xml: str, width: int) -> str:
    """Make room for the chart on the right half: shrink full-width body text boxes that sit below the lead banner."""
    def sub(m: re.Match) -> str:
        x, y, cx, cy = map(int, m.groups())
        if y >= 3474720 and x >= 1300000 and cx > width:
            cx = width
        return f'<a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"'
    return re.sub(r'<a:off x="(\d+)" y="(\d+)"/><a:ext cx="(\d+)" cy="(\d+)"', sub, xml)


def render(template: Path, data: dict, out: Path) -> dict:
    with zipfile.ZipFile(template) as zin:
        names = zin.namelist()
        slides = sorted((int(SLIDE.fullmatch(n).group(1)), n) for n in names if SLIDE.fullmatch(n))
        errors = check(data, len(slides))
        if len(slides) != 14:
            errors.append(f"母版不是14页: {len(slides)}")
        if errors:
            return {"errors": errors}
        fields, static, notes, chart = data["fields"], data.get("static_text", {}), data["page_notes"], data["chart"]
        used: set[str] = set()
        parts: dict[str, bytes] = {n: zin.read(n) for n in names}
    for number, name in slides:
        xml = parts[name].decode("utf-8")
        xml, hit = replace_texts(xml, fields, static)
        used |= hit
        ids = [int(i) for i in re.findall(r'<p:cNvPr id="(\d+)"', xml)]
        next_id = max(ids, default=1) + 1
        extra = note_shape(notes[str(number)], next_id, note_y(xml))
        if number == chart["slide"]:
            rels_name = f"ppt/slides/_rels/slide{number}.xml.rels"
            rels = parts[rels_name].decode("utf-8")
            rid = "rIdChart1"
            rels = rels.replace("</Relationships>", f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="../charts/chart1.xml"/></Relationships>')
            parts[rels_name] = rels.encode("utf-8")
            xml = narrow_text_boxes(xml, 5029200)
            extra += chart_frame(next_id + 1, rid)
        xml = xml.replace("</p:spTree>", extra + "</p:spTree>", 1)
        leftover = re.findall(r"\{[a-z0-9_]+\}", xml)
        if leftover:
            return {"errors": [f"第{number}页仍有占位符 {leftover}"]}
        parts[name] = xml.encode("utf-8")
    unused = sorted(set(static) - used)
    if unused:
        return {"errors": [f"static_text 中这些旧文字在母版里找不到（要逐字复制原文）: {unused}"]}
    parts["ppt/charts/chart1.xml"] = chart_xml(chart).encode("utf-8")
    parts["ppt/charts/_rels/chart1.xml.rels"] = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/package" Target="../embeddings/chart1-data.xlsx"/></Relationships>').encode("utf-8")
    parts["ppt/embeddings/chart1-data.xlsx"] = workbook(chart)
    ct = parts["[Content_Types].xml"].decode("utf-8")
    if 'Extension="xlsx"' not in ct:
        ct = ct.replace("<Default ", f'<Default Extension="xlsx" ContentType="{XLSX_CT}"/><Default ', 1)
    ct = ct.replace("</Types>", f'<Override PartName="/ppt/charts/chart1.xml" ContentType="{CHART_CT}"/></Types>')
    parts["[Content_Types].xml"] = ct.encode("utf-8")
    parts.pop("docProps/thumbnail.jpeg", None)  # stale preview of the old example
    rels = parts["_rels/.rels"].decode("utf-8")
    parts["_rels/.rels"] = re.sub(r'<Relationship [^>]*thumbnail[^>]*/>', "", rels).encode("utf-8")
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in ["[Content_Types].xml"] + [n for n in parts if n != "[Content_Types].xml"]:
            zout.writestr(name, parts[name])
    return {"errors": [], "slides": len(slides), "static_replaced": len(used), "font_fitted": FITTED}


def preview(pptx: Path, pdf: Path) -> str | None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return "找不到 soffice，无法逐页渲染"
    with tempfile.TemporaryDirectory() as tmp:
        result = subprocess.run([soffice, f"-env:UserInstallation=file://{tmp}/profile", "--headless", "--convert-to", "pdf",
                                 "--outdir", tmp, str(pptx)], capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
        produced = Path(tmp) / (pptx.stem + ".pdf")
        if result.returncode or not produced.is_file():
            return f"soffice 渲染失败: {result.stderr.strip()[-300:]}"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(produced, pdf)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--template", type=Path, required=True)
    ap.add_argument("--data", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--preview", type=Path)
    ap.add_argument("--list-text", action="store_true", help="print every slide's fixed text and placeholders, then exit")
    a = ap.parse_args()
    if a.list_text:
        with zipfile.ZipFile(a.template) as z:
            pages = sorted((int(SLIDE.fullmatch(n).group(1)), n) for n in z.namelist() if SLIDE.fullmatch(n))
            listing = {str(k): [t.replace("&amp;", "&") for t in re.findall(r"<a:t>([^<]*)</a:t>", z.read(n).decode("utf-8"))]
                       for k, n in pages}
        print(json.dumps({"slides": len(pages), "limits": LIMITS, "note_limit": NOTE_LIMIT, "text": listing}, ensure_ascii=False, indent=1))
        return 0
    if not a.data or not a.out:
        return fail(["--data 与 --out 必填"])
    missing = [str(p) for p in (a.template, a.data) if not p.is_file()]
    if missing:
        return fail([f"缺输入文件 {m}" for m in missing])
    try:
        data = json.loads(a.data.read_text(encoding="utf-8"))
    except ValueError as exc:
        return fail([f"deck-data.json 不是合法 JSON: {exc}"])
    result = render(a.template, data, a.out)
    if result["errors"]:
        return fail(result["errors"])
    summary = {"status": "rendered", "pptx": str(a.out), "slides": result["slides"], "static_replaced": result["static_replaced"], "font_fitted": result["font_fitted"],
               "chart_slide": data["chart"]["slide"]}
    if a.preview:
        problem = preview(a.out, a.preview)
        if problem:
            return fail([problem])
        summary["preview"] = str(a.preview)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
