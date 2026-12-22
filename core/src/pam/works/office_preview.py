# Office 文件的应用内预览与缩略图（照 Muse：Android 用 WebView 在应用内看 docx / pptx / sheet，MD:220；web 有 slides 卡、fs.thumbnail，MA:224、MG:186）。
# 自定（Muse 的 viewer 未取证）：Core 用 python-docx / python-pptx / openpyxl 把文件转成一页静态 HTML（不带脚本、图片内嵌 data:），
# GET /v1/artifacts/{id}/preview 给端上放进不跑脚本的 iframe / WebView；GET /v1/artifacts/{id}/thumb 用 Chromium（关 JS、断网）截第一页做 PNG 缩略图。
from __future__ import annotations

import base64
import re
from html import escape
from pathlib import Path

PREVIEW_EXT = (".docx", ".pptx", ".xlsx")
THUMB_EXT = (".pptx", ".docx", ".pdf")  # pdf 首页用 pypdfium2（Apache-2.0 / BSD-3）直接渲染，不经 Chromium
# 预览页：不跑脚本、不出网，只认内嵌图片和行内样式
PREVIEW_CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:; sandbox"
FONT = '-apple-system, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif'
MAX_ROWS, MAX_COLS, MAX_SHEETS, MAX_SLIDES = 500, 50, 20, 200
IMG_MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "bmp": "image/bmp", "webp": "image/webp"}

BASE_CSS = """
*{box-sizing:border-box}html{font-family:%s;color:#1f1f1f;background:#fff}body{margin:0;text-align:left}
.doc{max-width:760px;margin:0 auto;padding:28px 24px 48px;font-size:15px;line-height:1.65}
.doc h1{font-size:26px;margin:0 0 14px}.doc h2{font-size:20px;margin:22px 0 8px}.doc h3{font-size:17px;margin:18px 0 6px}
.doc h4,.doc h5,.doc h6{font-size:15px;margin:14px 0 4px}.doc p{margin:0 0 10px}.doc ul,.doc ol{margin:0 0 10px;padding-left:24px}
.doc blockquote{margin:0 0 10px;padding-left:12px;border-left:3px solid #d0d4da;color:#555}
.doc pre{background:#f5f6f8;padding:10px 12px;border-radius:6px;white-space:pre-wrap;font:13px Menlo,Consolas,monospace}
.doc img{max-width:100%%;height:auto}.doc a{color:#1a5fb4}
table{border-collapse:collapse;margin:0 0 12px}th,td{border:1px solid #d5d9de;padding:5px 8px;vertical-align:top;text-align:left;font-size:13px}
th{background:#eef0f3;font-weight:600}.wrap{overflow-x:auto}
.deck{padding:16px;background:#fffaf2;display:flex;flex-direction:column;gap:16px;align-items:center}
.slide{position:relative;width:100%%;max-width:1100px;aspect-ratio:var(--ar);background:#fff;overflow:hidden;container-type:inline-size;box-shadow:0 1px 3px rgba(0,0,0,.15)}
.slide .sp{position:absolute;overflow:hidden;line-height:1.2;font-size:1.875cqw}.slide .sp p{margin:0 0 .35em}.slide img{position:absolute;object-fit:contain}
.slide .sp.tb{overflow:visible}.slide table{width:100%%;height:100%%;margin:0}.slide td,.slide th{font-size:1.15cqw;padding:.4cqw .6cqw}
.sheet{padding:16px}.sheet h2{font-size:15px;margin:0 0 8px}.sheet td.f{color:#5f6368;font-family:Menlo,Consolas,monospace}
.sheet .more,.deck .more{font-size:12px;color:#795d49}
""" % FONT


def page(body: str, title: str = "", lang: str = "zh-CN") -> str:
    return (f"<!doctype html><html lang='{lang}'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<meta http-equiv='Content-Security-Policy' content=\"{PREVIEW_CSP.replace('; sandbox', '')}\"><title>{escape(title)}</title>"
            f"<style>{BASE_CSS}</style></head><body>{body}</body></html>")


def _data_uri(blob: bytes, ext: str) -> str:
    return f"data:{IMG_MIME.get(ext.lower().lstrip('.'), 'image/png')};base64,{base64.b64encode(blob).decode()}"


# ---------- docx ----------
def _docx_runs(par) -> str:
    from docx.text.hyperlink import Hyperlink
    from docx.text.run import Run

    out = []

    def run_html(r: Run) -> str:
        parts = []
        for blip in r._r.xpath(".//a:blip"):  # 内嵌图片
            rid = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
            try:
                img = r.part.related_parts[rid]
                parts.append(f"<img alt='' src='{_data_uri(img.blob, Path(img.partname).suffix)}'>")
            except (KeyError, AttributeError):
                pass
        t = escape(r.text or "").replace("\n", "<br>")
        if t:
            if r.font.name and re.search(r"(?i)consolas|courier|menlo|mono", r.font.name):
                t = f"<code>{t}</code>"
            for on, tag in ((r.bold, "b"), (r.italic, "i"), (r.underline, "u"), (r.font.strike, "s")):
                if on:
                    t = f"<{tag}>{t}</{tag}>"
            parts.append(t)
        return "".join(parts)

    for item in par.iter_inner_content():
        if isinstance(item, Hyperlink):
            href = item.address or ""
            inner = "".join(run_html(r) for r in item.runs)
            out.append(f"<a href='{escape(href)}'>{inner}</a>" if re.match(r"^(https?:|mailto:)", href, re.I) else inner)
        else:
            out.append(run_html(item))
    return "".join(out)


def docx_html(p: Path) -> str:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = Document(str(p))
    out, lst = [], None  # lst: 当前打开的 ul/ol

    def close():
        nonlocal lst
        if lst:
            out.append(f"</{lst}>")
            lst = None

    for block in d.iter_inner_content():
        if isinstance(block, Table):
            close()
            rows = []
            for ri, row in enumerate(block.rows[:MAX_ROWS]):
                tag = "th" if ri == 0 else "td"
                rows.append("<tr>" + "".join(f"<{tag}>{'<br>'.join(_docx_runs(x) for x in c.paragraphs)}</{tag}>" for c in row.cells[:MAX_COLS]) + "</tr>")
            out.append(f"<div class='wrap'><table>{''.join(rows)}</table></div>")
            continue
        if not isinstance(block, Paragraph):
            continue
        style = block.style.name if block.style is not None else ""
        inner = _docx_runs(block)
        m = re.match(r"Heading (\d)", style)
        if m or style == "Title":
            close()
            lv = min(int(m.group(1)) if m else 1, 6)
            out.append(f"<h{lv}>{inner}</h{lv}>")
        elif style.startswith("List Bullet") or style.startswith("List Number") or (style == "List Paragraph" and re.match(r"^\d+\.\s", block.text or "")):
            want = "ol" if style.startswith("List Number") else "ul"
            if style == "List Paragraph":  # 生成器写的有序列表：“1. ” 开头的 List Paragraph
                want, inner = "ol", re.sub(r"^\d+\.\s", "", inner, count=1)
            if lst != want:
                close()
                out.append(f"<{want}>")
                lst = want
            out.append(f"<li>{inner}</li>")
        elif style == "List Paragraph" and lst:  # 列表项的后续段
            out.append(f"<li style='list-style:none'>{inner}</li>")
        else:
            close()
            if style in ("Quote", "Intense Quote"):
                out.append(f"<blockquote>{inner}</blockquote>")
            elif inner.strip():
                out.append(f"<p>{inner}</p>")
            elif block._p.xpath(".//w:pBdr"):
                out.append("<hr>")
    close()
    title = d.core_properties.title or p.stem
    return page(f"<div class='doc'>{''.join(out)}</div>", title)


# ---------- pptx ----------
def _pct(v, total) -> str:
    return f"{(v or 0) / total * 100:.3f}%"


def _color(font) -> str:
    try:
        return f"#{font.color.rgb}" if font.color and font.color.type is not None and font.color.rgb is not None else ""
    except (AttributeError, ValueError):
        return ""


def _pptx_text(tf, slide_w) -> str:
    from pptx.oxml.ns import qn

    pars = []
    for par in tf.paragraphs:
        runs = []
        size = next((r.font.size for r in par.runs if r.font.size and r.text), None)
        for r in par.runs:
            t = escape(r.text or "")
            if not t:
                continue
            st = []
            if r.font.size:
                st.append(f"font-size:{r.font.size / slide_w * 100:.3f}cqw")
            if c := _color(r.font):
                st.append(f"color:{c}")
            if r.font.bold:
                st.append("font-weight:700")
            if r.font.italic:
                st.append("font-style:italic")
            runs.append(f"<span style='{';'.join(st)}'>{t}</span>" if st else t)
        ppr = par._p.find(qn("a:pPr"))
        bullet = ppr is not None and ppr.find(qn("a:buChar")) is not None
        mar = int(ppr.get("marL") or 0) if ppr is not None else 0
        style = f"padding-left:{mar / slide_w * 100:.3f}cqw" if mar else ""
        if size:  # 段落的行高、段距跟着字号缩放；不设就按网页 16px 算，窄屏上行距撑出文本框
            style += f";font-size:{size / slide_w * 100:.3f}cqw"
        algn = {"r": "right", "ctr": "center"}.get(ppr.get("algn") if ppr is not None else "")
        if algn:
            style += f";text-align:{algn}"
        text = "".join(runs)
        if bullet and text:
            ch = escape(ppr.find(qn("a:buChar")).get("char") or "•")
            text = f"<span style='display:inline-block;width:1.1em;margin-left:-1.1em'>{ch}</span>{text}"
        pars.append(f"<p style='{style}'>{text or '&nbsp;'}</p>")
    return "".join(pars)


def _pptx_slide(s, n: int, W: int, H: int) -> str:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    parts = []
    for sh in s.shapes:
        box = f"left:{_pct(sh.left, W)};top:{_pct(sh.top, H)};width:{_pct(sh.width, W)};height:{_pct(sh.height, H)}"
        if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
            try:
                parts.append(f"<img alt='' style='{box}' src='{_data_uri(sh.image.blob, sh.image.ext)}'>")
            except (AttributeError, ValueError):
                pass
            continue
        if getattr(sh, "has_table", False) and sh.has_table:
            rows = []
            for ri, row in enumerate(sh.table.rows):
                cells = []
                for c in row.cells:
                    bg = ""
                    try:
                        if c.fill.type == 1:  # solid
                            bg = f"background:#{c.fill.fore_color.rgb};"
                    except (AttributeError, ValueError, TypeError):
                        pass
                    tag = "th" if ri == 0 else "td"
                    cells.append(f"<{tag} style='{bg}'>{_pptx_text(c.text_frame, W)}</{tag}>")
                rows.append("<tr>" + "".join(cells) + "</tr>")
            parts.append(f"<div class='sp tb' style='{box}'><table>{''.join(rows)}</table></div>")
            continue
        fill = ""
        try:
            if sh.fill.type == 1:
                fill = f"background:#{sh.fill.fore_color.rgb};"
        except (AttributeError, ValueError, TypeError):
            pass
        text = _pptx_text(sh.text_frame, W) if getattr(sh, "has_text_frame", False) and sh.has_text_frame and sh.text_frame.text.strip() else ""
        if text or fill:
            parts.append(f"<div class='sp' style='{box};{fill}'>{text}</div>")
    return f"<section class='slide' aria-label='{n}'>{''.join(parts)}</section>"


def pptx_html(p: Path) -> str:
    from pptx import Presentation

    prs = Presentation(str(p))
    W, H = int(prs.slide_width or 12192000), int(prs.slide_height or 6858000)
    slides = list(prs.slides)
    body = "".join(_pptx_slide(s, i, W, H) for i, s in enumerate(slides[:MAX_SLIDES], 1))
    more = f"<p class='more'>+{len(slides) - MAX_SLIDES}</p>" if len(slides) > MAX_SLIDES else ""
    return page(f"<div class='deck' style='--ar:{W}/{H}'>{body}{more}</div>", prs.core_properties.title or p.stem)


# ---------- xlsx ----------
def xlsx_html(p: Path) -> str:
    """每张工作表一张表。公式没有缓存值时（我们生成的文件没经过 Excel 计算）显示公式本身，灰色等宽。"""
    from openpyxl import load_workbook
    vals = load_workbook(str(p), read_only=True, data_only=True)
    raw = load_workbook(str(p), read_only=True)
    out = []
    for ws_v, ws_r in list(zip(vals.worksheets, raw.worksheets))[:MAX_SHEETS]:
        rows = []
        for ri, (rv, rr) in enumerate(zip(ws_v.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLS, values_only=True),
                                           ws_r.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLS, values_only=True))):
            tag = "th" if ri == 0 else "td"
            cells = []
            for v, f in zip(rv, rr):
                if v is None and isinstance(f, str) and f.startswith("="):
                    cells.append(f"<{tag} class='f'>{escape(f)}</{tag}>")
                else:
                    cells.append(f"<{tag}>{'' if v is None else escape(str(v))}</{tag}>")
            rows.append("<tr>" + "".join(cells) + "</tr>")
        more = f"<p class='more'>1–{MAX_ROWS} / {ws_r.max_row}</p>" if (ws_r.max_row or 0) > MAX_ROWS else ""
        out.append(f"<section class='sheet'><h2>{escape(ws_r.title)}</h2><div class='wrap'><table>{''.join(rows)}</table></div>{more}</section>")
    vals.close()
    raw.close()
    return page("".join(out), p.stem)


def preview_html(p: Path) -> str:
    ext = p.suffix.lower()
    return {".docx": docx_html, ".pptx": pptx_html, ".xlsx": xlsx_html}[ext](p)


# ---------- 缩略图 ----------
async def render_png(html: str, out: Path, width: int, height: int, selector: str | None = None) -> None:
    """Chromium 截图：关 JS、除了这一页全部断网（预览页本来只有 data: 图片）。"""
    from ..browser.pw import load_api

    async_playwright = (await load_api()).async_playwright  # 第一次 import playwright 很慢，放线程里做，不卡事件循环
    doc = html.encode()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            ctx = await browser.new_context(java_script_enabled=False, viewport={"width": width, "height": height}, device_scale_factor=1)
            page_ = await ctx.new_page()

            async def route(r):
                if r.request.url == "https://thumb.familiar.invalid/":
                    return await r.fulfill(status=200, body=doc, headers={"Content-Type": "text/html; charset=utf-8"})
                await r.abort()

            await page_.route("**/*", route)
            await page_.goto("https://thumb.familiar.invalid/", wait_until="load")
            out.parent.mkdir(parents=True, exist_ok=True)
            el = await page_.query_selector(selector) if selector else None
            if el:
                await el.screenshot(path=str(out), type="png")
            else:
                await page_.screenshot(path=str(out), type="png", clip={"x": 0, "y": 0, "width": width, "height": height})
        finally:
            await browser.close()


def pdf_png(src: Path, out: Path, width: int = 640) -> None:
    """PDF 第一页渲染成宽 width 的 PNG（照 Muse 聊天里 PDF 卡上方的首页内容，ios-01）。加密 / 损坏时抛异常，端上不显示缩略图。"""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(src))
    try:
        pg = doc[0]
        w = pg.get_width() or 1
        img = pg.render(scale=width / w).to_pil()
        out.parent.mkdir(parents=True, exist_ok=True)
        img.convert("RGB").save(out, "PNG")
        pg.close()
    finally:
        doc.close()


PLACEHOLDER_TONE = {".docx": (43, 87, 154), ".pptx": (196, 75, 39), ".xlsx": (33, 115, 70), ".pdf": (180, 40, 40)}


def placeholder_png(ext: str) -> bytes:
    """画不出缩略图（Chromium 缺失、文件坏了）时的占位图：类型色底 + 文件图标（design/icons file.svg 的轮廓）+ 扩展名。pptx 16:9，其余 3:4。"""
    import io

    from PIL import Image, ImageDraw, ImageFont

    ext = ext.lower()
    w, h = (640, 360) if ext == ".pptx" else (480, 640)
    tone = PLACEHOLDER_TONE.get(ext, (95, 99, 104))
    img = Image.new("RGB", (w, h), tuple(c + (255 - c) * 7 // 8 for c in tone))  # 淡色底
    d = ImageDraw.Draw(img)
    s = min(w, h) // 4  # 图标边长
    x0, y0 = (w - s * 3 // 4) // 2, h // 2 - s * 2 // 3
    x1, y1, fold = x0 + s * 3 // 4, y0 + s, s // 4
    lw = max(3, s // 20)
    d.line([(x0, y0), (x1 - fold, y0), (x1, y0 + fold), (x1, y1), (x0, y1), (x0, y0)], fill=tone, width=lw, joint="curve")
    d.line([(x1 - fold, y0), (x1 - fold, y0 + fold), (x1, y0 + fold)], fill=tone, width=lw, joint="curve")
    label = ext.lstrip(".").upper() or "FILE"
    try:
        font = ImageFont.load_default(size=s // 3)
    except TypeError:  # Pillow < 10.1 没有 size 参数
        font = ImageFont.load_default()
    tw = d.textlength(label, font=font)
    d.text(((w - tw) / 2, y1 + s // 6), label, fill=tone, font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


async def thumbnail(src: Path, out: Path) -> Path:
    """pptx 截第一页（16:9），docx / xlsx 截第一屏（3:4 竖版），pdf 渲染第一页。out 已存在且比源文件新就直接用。"""
    if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    import asyncio

    import uuid

    tmp = out.with_name(f".{out.name}.{uuid.uuid4().hex[:8]}.part")  # 每次调用自己一份：同一个文件同时出缩略图时共用一个临时名，先完成的 replace 走了后者就 FileNotFoundError 或读到半张图
    try:
        if src.suffix.lower() == ".pdf":
            await asyncio.to_thread(pdf_png, src, tmp)
        else:
            html = await asyncio.to_thread(preview_html, src)
            if src.suffix.lower() == ".pptx":
                await render_png(html.replace("max-width:1100px", "max-width:none").replace(".deck{padding:16px", ".deck{padding:0"), tmp, 640, 360, "section.slide")
            else:
                await render_png(html, tmp, 480, 640)
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)  # 渲染失败 / 被取消时不留半张图
    return out
