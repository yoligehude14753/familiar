# 产物工具 artifact（T16，一个工具、动作放 action）：create_file（docx/pptx/xlsx/pdf + markdown/text/csv/json/html/code）、create_web（多文件静态网页，Core 托管成 /v1/sites/<token>/）、
# create_app（网页应用：同 create_web，必有 index.html、自动加 manifest.json，kind=web_app）、edit、inspect、list、actions / invoke（export_pdf、rebuild）、publish、share / unshare、
# export（pdf / zip / 原格式）、status、delete（进回收站）/ restore。注册在 tools/artifact（register）；cron 的 add_artifact_action 由 tools/cron 注册，handler 是这里的 tool_cron_artifact_action。
# 生成结果写进工作区 outputs/（网页在 sites/<token>/），经 app.artifacts.publish 登记成产物并建文件卡。
# 生成时的输入（spec）存在 .artifact_specs/<artifact_id>.json，edit 据此原地重建；依赖：python-docx、python-pptx、openpyxl、markdown-it-py、pypdf（均 MIT/BSD），PDF 用 Playwright Chromium 打印。
from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import jsonx, oscompat
from ..store.db import now
from ..store.events import ARTIFACTS_UPDATED

if TYPE_CHECKING:
    from ..app import App

FORMATS = ("docx", "pptx", "xlsx", "pdf")
TEXT_FORMATS = ("markdown", "text", "csv", "json", "html", "code")  # 走 tools.artifact.artifact_create（原 artifact.create）
SPEC_DIR = ".artifact_specs"
SITES_DIR = "sites"
SITE_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
SITE_EXT = {".html", ".htm", ".css", ".js", ".mjs", ".json", ".svg", ".txt", ".md", ".csv", ".xml", ".webmanifest", ".map"}
SITE_BIN_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".mp3", ".mp4", ".wav", ".webm"}
SITE_MAX_FILES, SITE_MAX_BYTES = 200, 20 << 20
SITE_STORE, SITE_STORE_MAX = ".storage.json", 2 << 20  # 网页的 localStorage 数据（sites/<token>/.storage.json），每站上限 2 MB
FONT_LATIN, FONT_CJK = "Calibri", "Microsoft YaHei"
# xlsx 公式里能联网、跑外部程序或拼外链的函数：按文字存，不当公式（防表格内容来自网页时的公式注入）
UNSAFE_FORMULA = re.compile(r"(?i)\b(WEBSERVICE|FILTERXML|HYPERLINK|IMPORTDATA|IMPORTXML|IMPORTHTML|IMPORTRANGE|IMPORTFEED|IMAGE|RTD|CALL|REGISTER(?:\.ID)?|EXEC|DDE)\s*\(|\|")  # | 是 DDE 写法（=cmd|'/c …'!A0）
FONT_STACK = '-apple-system, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Source Han Sans SC", "Microsoft YaHei", sans-serif'
BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


class BuildError(ValueError):
    """给模型看的参数错误（工具结果里返回 error，不当异常往外抛）。"""


# ---------- 文件名与路径 ----------
def file_name(title: str, ext: str) -> str:
    base = BAD_NAME.sub(" ", title or "").strip().strip(".") or "文件"
    base = re.sub(r"\s+", " ", base)[:80].rstrip()
    return f"{base}.{ext}"


def free_rel(app: "App", folder: str, name: str) -> str:
    stem, ext = name.rsplit(".", 1) if "." in name else (name, "")
    rel, i = f"{folder}/{name}", 2
    while app.ws.path(rel).exists():
        rel, i = f"{folder}/{stem} ({i}).{ext}" if ext else f"{folder}/{stem} ({i})", i + 1
    return rel


def save_spec(app: "App", aid: str, spec: dict) -> None:
    p = app.ws.path(f"{SPEC_DIR}/{aid}.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")


def load_spec(app: "App", aid: str) -> dict | None:
    p = app.ws.path(f"{SPEC_DIR}/{aid}.json")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def site_token(rel: str) -> str | None:
    parts = rel.split("/")
    return parts[1] if len(parts) >= 3 and parts[0] == SITES_DIR and SITE_TOKEN.match(parts[1]) else None


def site_url(rel: str, tag: str | None = None, key: str | None = None) -> str | None:
    """托管地址。tag（site_tag）放进路径 /v1/sites/<token>/~<tag>/<入口>：站点改过一个文件地址就变，
    CDN 按扩展名给 js/css 加的浏览器缓存（Cloudflare 改写成 max-age=14400）和 WebView 里缓存的旧版不会再被用上。
    key：地址里的那段（site_key，换过地址的网页不再是目录名）；不给就用目录名。"""
    t = site_token(rel)
    if not t:
        return None
    t = key or t
    entry = "/".join(rel.split("/")[2:])
    return f"/v1/sites/{t}/~{tag}/{entry}" if tag else f"/v1/sites/{t}/{entry}"


# 托管网页的能改数据的地址（/v1/sites/<key>/，能读写页面存档）只留在主人自己的设备里，可以「换地址」：
# 地址里的 key 默认就是 sites/ 下的目录名；换过以后 kv 记 目录 -> 新 key、新 key -> 目录，目录名本身不再能打开。给别人看用只读分享链接（artifacts.share link=True）。
SITE_KEY, SITE_DIR_OF = "sites.key:", "sites.dir:"


def site_key(app: "App", tok: str) -> str:
    return app.db.kv_get(SITE_KEY + tok) or tok


def site_dir(app: "App", key: str) -> str | None:
    """地址里的 key -> sites/ 下的目录名；换掉的旧地址返回 None。"""
    if not SITE_TOKEN.match(key or ""):
        return None
    if d := app.db.kv_get(SITE_DIR_OF + key):
        return d
    return None if app.db.kv_get(SITE_KEY + key) else key


def site_rekey(app: "App", tok: str) -> str:
    """换一个新的能改数据的地址，旧地址（目录名或上一次换的）立刻打不开。返回新 key。"""
    if (old := app.db.kv_get(SITE_KEY + tok)) and old != tok:
        app.db.kv_set(SITE_DIR_OF + old, None)
    new = secrets.token_urlsafe(18)
    app.db.kv_set(SITE_DIR_OF + new, tok)
    app.db.kv_set(SITE_KEY + tok, new)
    return new


def site_tag(root: Path) -> str:
    """站点当前内容的指纹：可见文件的路径、大小和修改时间。"""
    h = hashlib.sha1()
    for p in sorted(root.rglob("*")):
        if _site_visible(root, p):
            st = p.stat()
            h.update(f"{p.relative_to(root).as_posix()}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()[:10]


def _clean_props(props) -> None:
    """库默认把 author / last_modified_by 写成 python-docx 之类，界面和文件属性里不该出现；created / modified 用现在（模板自带 2013 年的日期）。"""
    import datetime as _dt

    for k in ("author", "last_modified_by", "comments", "keywords", "subject", "category", "creator", "lastModifiedBy", "description"):
        try:
            setattr(props, k, "")
        except (AttributeError, ValueError, TypeError):
            pass
    now = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None, microsecond=0)
    for k in ("created", "modified"):
        try:
            setattr(props, k, now)
        except (AttributeError, ValueError, TypeError):
            pass


APP_XML = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
           '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
           'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">%s</Properties>')


def _clean_app_xml(out: Path, extra: str = "") -> None:
    """docProps/app.xml 换成最小内容：库默认写 Application=Openpyxl x.y / Microsoft Macintosh Word / Normal.dotm、
    PresentationFormat 4:3、Slides 0 这类和实际不符的值。只留 extra（如 pptx 的页数）。"""
    import zipfile

    tmp = out.with_name(f".{out.name}.app")
    with zipfile.ZipFile(out) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = (APP_XML % extra).encode() if item.filename == "docProps/app.xml" else zin.read(item.filename)
            zout.writestr(item, data)
    tmp.replace(out)


def _workspace_image(app: "App", src: str) -> Path | None:
    if not src or re.match(r"^[a-z]+:", src, re.I):
        return None
    try:
        p = app.ws.path(src.lstrip("/"))
    except ValueError:
        return None
    return p if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".bmp") else None


# ---------- markdown ----------
def _md():
    from markdown_it import MarkdownIt

    return MarkdownIt("commonmark", {"html": False, "linkify": False}).enable(["table", "strikethrough"])


def md_html(md: str) -> str:
    return _md().render(md or "")


# ---------- docx ----------
def _set_cjk(style, latin: str = FONT_LATIN, cjk: str = FONT_CJK) -> None:
    from docx.oxml.ns import qn

    style.font.name = latin
    rpr = style.element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.insert(0, fonts)
    for k in ("w:ascii", "w:hAnsi"):
        fonts.set(qn(k), latin)
    fonts.set(qn("w:eastAsia"), cjk)


def _hyperlink(par, url: str, text: str, bold: bool, italic: bool) -> None:
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    rid = par.part.relate_to(url, RT.HYPERLINK, is_external=True)
    h = OxmlElement("w:hyperlink")
    h.set(qn("r:id"), rid)
    r, rpr = OxmlElement("w:r"), OxmlElement("w:rPr")
    for tag, val in (("w:color", "1A5FB4"), ("w:u", "single")):
        e = OxmlElement(tag)
        e.set(qn("w:val"), val)
        rpr.append(e)
    if bold:
        rpr.append(OxmlElement("w:b"))
    if italic:
        rpr.append(OxmlElement("w:i"))
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    r.append(rpr)
    r.append(t)
    h.append(r)
    par._p.append(h)


def _docx_inline(app, par, tok, image_width) -> None:
    b = i = s = 0
    link = None
    for c in tok.children or []:
        t = c.type
        if t in ("strong_open", "strong_close"):
            b += 1 if t.endswith("open") else -1
        elif t in ("em_open", "em_close"):
            i += 1 if t.endswith("open") else -1
        elif t in ("s_open", "s_close"):
            s += 1 if t.endswith("open") else -1
        elif t == "link_open":
            href = c.attrGet("href") or ""
            link = href if re.match(r"^(https?:|mailto:)", href, re.I) else None
        elif t == "link_close":
            link = None
        elif t in ("softbreak", "hardbreak"):
            par.add_run().add_break()
        elif t == "image":
            p = _workspace_image(app, c.attrGet("src") or "")
            if p:
                try:
                    par.add_run().add_picture(str(p), width=image_width)
                    continue
                except Exception:  # noqa: BLE001  图片读不了就退回替代文字
                    pass
            if c.content:
                par.add_run(c.content).italic = True
        elif t in ("text", "code_inline"):
            if link and t == "text":
                _hyperlink(par, link, c.content, b > 0, i > 0)
                continue
            r = par.add_run(c.content)
            r.bold, r.italic = b > 0 or None, i > 0 or None
            if s > 0:
                r.font.strike = True
            if t == "code_inline":
                r.font.name = "Consolas"


def _hr(par) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    ppr = par._p.get_or_add_pPr()
    bdr, bottom = OxmlElement("w:pBdr"), OxmlElement("w:bottom")
    for k, v in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", "BFBFBF")):
        bottom.set(qn(k), v)
    bdr.append(bottom)
    ppr.append(bdr)


def build_docx(app: "App", spec: dict, out: Path) -> dict:
    from docx import Document
    from docx.shared import Inches, Pt

    md = spec.get("content") or ""
    if not md.strip():
        raise BuildError("docx 需要 content（Markdown 正文）")
    doc = Document()
    _clean_props(doc.core_properties)
    doc.core_properties.title = spec.get("title") or ""
    for name in ("Normal", "Title", *(f"Heading {n}" for n in range(1, 7)), "List Bullet", "List Paragraph", "Quote"):
        try:
            _set_cjk(doc.styles[name])
        except KeyError:
            pass
    doc.styles["Normal"].font.size = Pt(11)
    sec = doc.sections[0]
    if spec.get("landscape"):
        from docx.enum.section import WD_ORIENT

        sec.orientation, sec.page_width, sec.page_height = WD_ORIENT.LANDSCAPE, sec.page_height, sec.page_width
    width = sec.page_width - sec.left_margin - sec.right_margin
    toks = _md().parse(md)
    lists: list[dict] = []  # [{ordered, n}]
    quote, k = 0, 0
    first_in_item = False
    headings = 0
    while k < len(toks):
        tk = toks[k]
        t = tk.type
        if t == "heading_open":
            level = int(tk.tag[1])
            headings += 1
            par = doc.add_heading("", level=min(level, 6))
            _docx_inline(app, par, toks[k + 1], width)
            k += 3
            continue
        if t in ("bullet_list_open", "ordered_list_open"):
            lists.append({"ordered": t.startswith("ordered"), "n": int(tk.attrGet("start") or 1) - 1})
        elif t in ("bullet_list_close", "ordered_list_close"):
            lists.pop()
        elif t == "list_item_open":
            lists[-1]["n"] += 1
            first_in_item = True
        elif t == "blockquote_open":
            quote += 1
        elif t == "blockquote_close":
            quote -= 1
        elif t == "paragraph_open":
            inline = toks[k + 1]
            if lists:
                lv = len(lists) - 1
                cur = lists[-1]
                if cur["ordered"]:
                    par = doc.add_paragraph(style="List Paragraph")
                    if first_in_item:
                        par.add_run(f"{cur['n']}. ")
                else:
                    par = doc.add_paragraph(style="List Bullet" if lv == 0 else ("List Bullet 2" if lv == 1 else "List Bullet 3")) if first_in_item \
                        else doc.add_paragraph(style="List Paragraph")
                if cur["ordered"] or not first_in_item:  # 无序列表首段用样式自带的缩进和项目符号
                    par.paragraph_format.left_indent = Inches(0.25 + 0.3 * lv + (0.25 if not first_in_item else 0))
                first_in_item = False
            elif quote:
                par = doc.add_paragraph(style="Quote")
            else:
                par = doc.add_paragraph()
            _docx_inline(app, par, inline, width)
            k += 3
            continue
        elif t in ("fence", "code_block"):
            par = doc.add_paragraph()
            par.paragraph_format.left_indent = Inches(0.2)
            r = par.add_run(tk.content.rstrip("\n"))
            r.font.name, r.font.size = "Consolas", Pt(9.5)
        elif t == "hr":
            _hr(doc.add_paragraph())
        elif t == "table_open":
            rows, j = [], k + 1
            while toks[j].type != "table_close":
                if toks[j].type == "tr_open":
                    rows.append([])
                elif toks[j].type == "inline":
                    rows[-1].append(toks[j])
                j += 1
            ncol = max((len(r) for r in rows), default=0)
            if ncol:
                table = doc.add_table(rows=len(rows), cols=ncol)
                table.style = "Table Grid"
                cell_w = int(width / ncol) - Inches(0.15)  # 单元格里的图片按列宽放，不撑破表格
                for ri, row in enumerate(rows):
                    for ci, cell_tok in enumerate(row):
                        par = table.cell(ri, ci).paragraphs[0]
                        _docx_inline(app, par, cell_tok, cell_w)
                        if ri == 0:
                            for r in par.runs:
                                r.bold = True
                doc.add_paragraph()
            k = j + 1
            continue
        k += 1
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    _clean_app_xml(out)
    return {"headings": headings}


# ---------- pptx ----------
def _slide_text(v) -> str:
    return v if isinstance(v, str) else "" if v is None else str(v)


def _bullets(items) -> list[tuple[int, str]]:
    """["一", {"text": "二", "level": 1}, ["子项", "子项"]] -> [(0,"一"), (1,"二"), (1,"子项"), (1,"子项")]"""
    out: list[tuple[int, str]] = []

    def walk(xs, lv):
        for x in xs or []:
            if isinstance(x, list):
                walk(x, lv + 1)
            elif isinstance(x, dict):
                out.append((min(int(x.get("level") or lv), 4), _slide_text(x.get("text"))))
                if x.get("children"):
                    walk(x["children"], lv + 1)
            elif _slide_text(x).strip():
                out.append((lv, _slide_text(x)))

    walk(items if isinstance(items, list) else [items], 0)
    return out


def _ea_font(run, cjk: str = FONT_CJK) -> None:
    from pptx.oxml.ns import qn

    rpr = run._r.get_or_add_rPr()
    for tag, face in (("a:latin", None), ("a:ea", cjk)):
        if face is None:
            continue
        e = rpr.find(qn(tag))
        if e is None:
            e = rpr.makeelement(qn(tag), {})
            rpr.append(e)
        e.set("typeface", face)


def _runs(par, text: str, size, bold=False, color=None) -> None:
    """一段文字，**粗体** 照 Markdown 拆成粗体 run。"""
    from pptx.dml.color import RGBColor

    for i, seg in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        if not seg:
            continue
        r = par.add_run()
        r.text = seg
        r.font.size, r.font.bold = size, bold or i % 2 == 1
        r.font.name = FONT_LATIN
        r.font.color.rgb = RGBColor.from_string(color or "1F1F1F")
        _ea_font(r)


def _box(slide, x, y, w, h):
    from pptx.enum.text import MSO_AUTO_SIZE

    tb = slide.shapes.add_textbox(x, y, w, h)
    tf = tb.text_frame
    tf.word_wrap, tf.auto_size = True, MSO_AUTO_SIZE.NONE
    return tf


def _bullet_par(par, level: int, size) -> None:
    from pptx.oxml.ns import qn
    from pptx.util import Emu, Pt

    ppr = par._p.get_or_add_pPr()
    ind = Emu(Pt(size.pt * 1.1))
    ppr.set("marL", str(int(Emu(Pt(18)) * level + ind)))
    ppr.set("indent", str(-int(ind)))
    bu = ppr.makeelement(qn("a:buChar"), {"char": "•" if level % 2 == 0 else "–"})
    ppr.append(bu)
    par.space_after = Pt(6)


def _fill_bullets(tf, items, base: int = 22) -> int:
    from pptx.util import Pt

    rows = _bullets(items)
    first = True
    for lv, text in rows:
        par = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        size = Pt(max(14, base - 3 * lv))
        _bullet_par(par, lv, size)
        _runs(par, text, size, color="1F1F1F" if lv == 0 else "444444")
    return len(rows)


def build_pptx(app: "App", spec: dict, out: Path) -> dict:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    slides = spec.get("slides")
    if not isinstance(slides, list) or not slides:
        raise BuildError("pptx 需要 slides（数组，每项一页：{layout?, title, subtitle?, bullets?, left?, right?, image?, table?, notes?}）")
    prs = Presentation()
    _clean_props(prs.core_properties)
    prs.core_properties.title = spec.get("title") or ""
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    W, H, M = prs.slide_width, prs.slide_height, Inches(0.7)
    blank = prs.slide_layouts[6]
    warnings: list[str] = []
    acc = str(spec.get("accent") or "").lstrip("#")
    accent = RGBColor.from_string(acc if re.fullmatch(r"[0-9A-Fa-f]{6}", acc) else "3B5BDB")
    for n, sd in enumerate(slides, 1):
        if not isinstance(sd, dict):
            sd = {"title": _slide_text(sd)}
        layout = sd.get("layout") or ("title" if n == 1 and not sd.get("bullets") and not sd.get("image") and not sd.get("table") else "bullets")
        s = prs.slides.add_slide(blank)
        title, sub = _slide_text(sd.get("title")), _slide_text(sd.get("subtitle"))
        if layout in ("title", "section"):
            big = layout == "title"
            tf = _box(s, M, Inches(2.3 if big else 2.8), W - 2 * M, Inches(1.6))
            _runs(tf.paragraphs[0], title, Pt(44 if big else 36), bold=True)
            bar = s.shapes.add_shape(1, M, Inches(2.1 if big else 2.6), Inches(1.2), Inches(0.08))
            bar.fill.solid()
            bar.fill.fore_color.rgb = accent
            bar.line.fill.background()
            if sub:
                tf2 = _box(s, M, Inches(4.0 if big else 4.2), W - 2 * M, Inches(1.4))
                _runs(tf2.paragraphs[0], sub, Pt(22), color="555555")
        else:
            if title:
                _runs(_box(s, M, Inches(0.45), W - 2 * M, Inches(1.0)).paragraphs[0], title, Pt(32), bold=True)
            top, body_h = Inches(1.6), H - Inches(1.6) - Inches(0.6)
            if sub:
                _runs(_box(s, M, Inches(1.25), W - 2 * M, Inches(0.5)).paragraphs[0], sub, Pt(18), color="666666")
                top, body_h = Inches(1.9), H - Inches(1.9) - Inches(0.6)
            if layout == "two_column":
                gap = Inches(0.5)
                cw = (W - 2 * M - gap) // 2
                for ci, key in enumerate(("left", "right")):
                    col = sd.get(key) or {}
                    if not isinstance(col, dict):
                        col = {"bullets": col}
                    x, y = M + ci * (cw + gap), top
                    if col.get("title"):
                        _runs(_box(s, x, y, cw, Inches(0.6)).paragraphs[0], _slide_text(col["title"]), Pt(22), bold=True)
                        y += Inches(0.7)
                    _fill_bullets(_box(s, x, y, cw, body_h - (y - top)), col.get("bullets") or [], 20)
            elif layout == "image" or sd.get("image"):
                p = _workspace_image(app, _slide_text(sd.get("image")))
                if not p:
                    warnings.append(f"第 {n} 页图片没找到：{sd.get('image')}")
                else:
                    from PIL import Image

                    with Image.open(p) as im:
                        iw, ih = im.size
                    bw = W - 2 * M if not sd.get("bullets") else (W - 2 * M) // 2
                    scale = min(bw / iw, body_h / ih)
                    x = M if sd.get("bullets") else M + (bw - int(iw * scale)) // 2
                    s.shapes.add_picture(str(p), W - M - int(iw * scale) if sd.get("bullets") else x, top, int(iw * scale), int(ih * scale))
                if sd.get("bullets"):
                    _fill_bullets(_box(s, M, top, (W - 2 * M) // 2 - Inches(0.3), body_h), sd["bullets"], 20)
                if sd.get("caption"):
                    _runs(_box(s, M, H - Inches(0.9), W - 2 * M, Inches(0.5)).paragraphs[0], _slide_text(sd["caption"]), Pt(14), color="666666")
            elif layout == "table" or sd.get("table"):
                rows = [r for r in (sd.get("table") or []) if isinstance(r, list)]
                ncol = max((len(r) for r in rows), default=0)
                if ncol:
                    rh = min(Inches(0.55), body_h // max(1, len(rows)))
                    tbl = s.shapes.add_table(len(rows), ncol, M, top, W - 2 * M, rh * len(rows)).table
                    for ri, row in enumerate(rows):
                        for ci in range(ncol):
                            cell = tbl.cell(ri, ci)
                            cell.text = ""
                            cell.fill.solid()  # 表头用 accent，正文隔行浅灰（不用模板默认的主题色）
                            cell.fill.fore_color.rgb = accent if ri == 0 else RGBColor.from_string("F4F5F7" if ri % 2 == 0 else "FFFFFF")
                            _runs(cell.text_frame.paragraphs[0], _slide_text(row[ci] if ci < len(row) else ""), Pt(14), bold=ri == 0,
                                  color="FFFFFF" if ri == 0 else "1F1F1F")
                    if len(rows) > 12:
                        warnings.append(f"第 {n} 页表格有 {len(rows)} 行，可能放不下，考虑拆页")
            else:
                cnt = _fill_bullets(_box(s, M, top, W - 2 * M, body_h), sd.get("bullets") or sd.get("body") or [])
                if cnt > 6:
                    warnings.append(f"第 {n} 页有 {cnt} 条要点，可能放不下，考虑拆成两页")
            no = _box(s, W - M - Inches(1.0), H - Inches(0.55), Inches(1.0), Inches(0.35))  # 页码：封面、章节页不加（自定，Muse 未取证）
            _runs(no.paragraphs[0], str(n), Pt(11), color="8A8F98")
            no.paragraphs[0].alignment = PP_ALIGN.RIGHT
        if sd.get("notes"):
            s.notes_slide.notes_text_frame.text = _slide_text(sd["notes"])
    out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out))
    _clean_app_xml(out, f"<PresentationFormat>Widescreen</PresentationFormat><Slides>{len(slides)}</Slides>")
    return {"pages": len(slides), "warnings": warnings}


# ---------- xlsx ----------
def _cell_width(v) -> float:
    s = "" if v is None else str(v)
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in s)


def build_xlsx(app: "App", spec: dict, out: Path) -> dict:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    sheets = spec.get("sheets")
    if not isinstance(sheets, list) or not sheets:
        raise BuildError("xlsx 需要 sheets（数组，每项 {name, rows:[[…]], header?, column_widths?, number_formats?, chart?}）")
    wb = Workbook()
    wb.remove(wb.active)
    _clean_props(wb.properties)
    wb.properties.creator = ""
    wb.properties.title = spec.get("title") or ""
    used: set[str] = set()
    warnings: list[str] = []
    for n, sh in enumerate(sheets, 1):
        if not isinstance(sh, dict):
            raise BuildError(f"第 {n} 个工作表要写成对象 {{name, rows}}")
        name = re.sub(r"[\[\]:*?/\\]", " ", _slide_text(sh.get("name")) or f"Sheet{n}").strip()[:31] or f"Sheet{n}"
        base, i = name, 2
        while name.lower() in used:
            name, i = f"{base[:28]} {i}", i + 1
        used.add(name.lower())
        ws = wb.create_sheet(name)
        rows = [r if isinstance(r, list) else [r] for r in sh.get("rows") or []]
        for ri, r in enumerate(rows, 1):
            ws.append([c if isinstance(c, (int, float, bool)) or c is None else str(c) for c in r])
            for ci, c in enumerate(r, 1):  # 能联网 / 跑外部命令的公式不写成公式（内容可能来自网页），按文字存
                if isinstance(c, str) and c.startswith("=") and UNSAFE_FORMULA.search(c):
                    cell = ws.cell(row=ri, column=ci)
                    cell.value, cell.data_type = c, "s"
                    warnings.append(f"「{name}」第 {ri} 行第 {ci} 列的公式含联网或外部调用，按文字存了")
        ncol = max((len(r) for r in rows), default=0)
        header = sh.get("header", True) and len(rows) > 1
        if header and ncol:
            for c in ws[1]:
                c.font = Font(bold=True)
                c.fill = PatternFill("solid", fgColor="EDEFF2")
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = f"A1:{get_column_letter(ncol)}{len(rows)}"
        widths = sh.get("column_widths") or []
        for ci in range(ncol):
            w = widths[ci] if ci < len(widths) and isinstance(widths[ci], (int, float)) else \
                min(60, max(8, max((_cell_width(r[ci]) for r in rows[:500] if ci < len(r) and not str(r[ci]).startswith("=")), default=8) + 2))
            ws.column_dimensions[get_column_letter(ci + 1)].width = w
        fmts = sh.get("number_formats") or {}
        for col, fmt in (fmts.items() if isinstance(fmts, dict) else []):
            letter = col if re.fullmatch(r"[A-Za-z]{1,3}", str(col)) else get_column_letter(int(col) + 1) if str(col).isdigit() else None
            if letter:
                for c in ws[letter.upper()][1 if header else 0:]:
                    c.number_format = str(fmt)
        ch = sh.get("chart")
        if isinstance(ch, dict) and len(rows) > 1:
            from openpyxl.chart import BarChart, LineChart, PieChart, Reference

            kind = ch.get("type") or "bar"
            chart = {"line": LineChart, "pie": PieChart}.get(kind, BarChart)()
            chart.title = ch.get("title") or None
            cat_col = int(ch.get("categories", 0)) + 1
            vals = [int(v) + 1 for v in (ch.get("values") or list(range(1, ncol)))]
            for v in vals:
                chart.add_data(Reference(ws, min_col=v, min_row=1, max_row=len(rows)), titles_from_data=True)
            chart.set_categories(Reference(ws, min_col=cat_col, min_row=2, max_row=len(rows)))
            ws.add_chart(chart, ch.get("anchor") or f"{get_column_letter(ncol + 2)}2")
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(out))
    _clean_app_xml(out)
    return {"pages": len(sheets), "warnings": warnings}


# ---------- pdf ----------
PDF_CSS = """
@page { margin: 18mm 16mm 20mm; }
html { font-family: %s; font-size: 11pt; line-height: 1.6; color: #1f1f1f; }
body { margin: 0; text-align: left; }
h1 { font-size: 22pt; margin: 0 0 10pt; } h2 { font-size: 16pt; margin: 18pt 0 6pt; } h3 { font-size: 13pt; margin: 14pt 0 4pt; }
p, ul, ol, blockquote, table, pre { margin: 0 0 8pt; }
blockquote { border-left: 3pt solid #d0d4da; padding-left: 10pt; color: #555; }
code, pre { font-family: Menlo, Consolas, "Courier New", monospace; font-size: 9.5pt; }
pre { background: #f5f6f8; padding: 8pt 10pt; border-radius: 4pt; white-space: pre-wrap; }
table { border-collapse: collapse; width: 100%%; } th, td { border: 0.5pt solid #c8ccd2; padding: 4pt 6pt; text-align: left; vertical-align: top; }
th { background: #eef0f3; } img { max-width: 100%%; } a { color: #1a5fb4; text-decoration: none; }
hr { border: 0; border-top: 0.5pt solid #c8ccd2; margin: 12pt 0; } h1, h2, h3 { page-break-after: avoid; } tr, img { page-break-inside: avoid; }
""" % FONT_STACK


PDF_ORIGIN = "https://pdf.familiar.invalid"  # 打印页的假源：资源请求由 route 从工作区读（不出工作区）；file:// 在 https 页面里本来就加载不了


def _lang(text: str) -> str:
    return "zh-CN" if re.search(r"[\u3400-\u9fff]", text or "") else "en"


def pdf_html(spec: dict) -> str:
    from html import escape

    if spec.get("html"):
        body = spec["html"]
        lang = _lang(re.sub(r"<[^>]+>", "", body))
        if re.search(r"(?i)<html", body):
            return body if re.search(r"(?is)<html[^>]*\slang=", body) else re.sub(r"(?i)<html", f"<html lang='{lang}'", body, count=1)
        return f"<!doctype html><html lang='{lang}'><meta charset='utf-8'><style>{PDF_CSS}</style>{body}</html>"
    md = spec.get("content") or ""
    if not md.strip():
        raise BuildError("pdf 需要 content（Markdown 正文）或 html")
    return (f"<!doctype html><html lang='{_lang(md)}'><meta charset='utf-8'><title>{escape(spec.get('title') or '')}</title>"
            f"<style>{PDF_CSS}</style><body>{md_html(md)}</body></html>")


def _clean_pdf(path: Path, title: str) -> None:
    """Chromium 打出来的 PDF 带 Creator=HeadlessChrome UA、Producer=Skia/PDF：重写成只有标题。"""
    from pypdf import PdfReader, PdfWriter

    w = PdfWriter(clone_from=PdfReader(str(path)))
    w.metadata = {"/Title": title or ""}  # 整个 Info 字典换掉（pypdf 也不写自己的 Producer）
    tmp = path.with_name(f".{path.name}.meta")
    with open(tmp, "wb") as f:
        w.write(f)
    tmp.replace(path)


async def print_pdf(app: "App", html: str, out: Path, fmt: str = "A4", landscape: bool = False, footer: bool = True, size: tuple[str, str] | None = None) -> None:
    """Chromium 打印成 PDF。页面关 JS；只放行 PDF_ORIGIN（文档本身 + 工作区里不以点开头的文件），其他 http(s)、file:// 一律拦掉：
    外链图片不去请求（不泄露 IP，和 docx 跳过外链图片一致），页面也读不到工作区之外、发不出去。"""
    from ..browser.pw import load_api
    from urllib.parse import unquote, urlsplit

    pw_api = await load_api()  # 第一次 import playwright 很慢，放线程里做，不卡事件循环
    PwError, async_playwright = pw_api.Error, pw_api.async_playwright

    root = app.ws.root.resolve()
    doc = html.encode()
    out.parent.mkdir(parents=True, exist_ok=True)

    async def serve(route):
        u = urlsplit(route.request.url)
        if f"{u.scheme}://{u.netloc}" != PDF_ORIGIN:
            return await route.abort()
        rel = unquote(u.path).lstrip("/")
        if rel == "__doc__.html":
            return await route.fulfill(status=200, body=doc, headers={"Content-Type": "text/html; charset=utf-8"})
        try:
            f = (root / rel).resolve()
            f.relative_to(root)
        except ValueError:
            return await route.fulfill(status=404, body=b"")
        if not rel or not f.is_file() or any(x.startswith(".") for x in f.relative_to(root).parts):
            return await route.fulfill(status=404, body=b"")
        await route.fulfill(path=str(f))

    opts: dict = {"print_background": True, "prefer_css_page_size": True, "landscape": landscape}
    if size:
        opts.update(width=size[0], height=size[1], margin={"top": "0", "bottom": "0", "left": "0", "right": "0"})
    else:
        opts.update(format=fmt, margin={"top": "18mm", "bottom": "20mm", "left": "16mm", "right": "16mm"})
    if footer:
        opts.update(display_header_footer=True, header_template="<span></span>",
                    footer_template="<div style='font-size:8pt;color:#888;width:100%;text-align:center'><span class='pageNumber'></span> / <span class='totalPages'></span></div>")
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            try:
                ctx = await browser.new_context(java_script_enabled=False)
                page = await ctx.new_page()
                await page.route("**/*", serve)
                await page.goto(PDF_ORIGIN + "/__doc__.html", wait_until="load")
                await page.pdf(path=str(out), **opts)
            finally:
                await browser.close()
    except PwError as e:
        raise BuildError(f"PDF 渲染失败（{str(e).splitlines()[0][:160]}）；可以改出 docx") from e


async def build_pdf(app: "App", spec: dict, out: Path) -> dict:
    fmt = spec.get("page_size") if spec.get("page_size") in ("A4", "A3", "A5", "Letter", "Legal") else "A4"
    await print_pdf(app, pdf_html(spec), out, fmt, bool(spec.get("landscape")))
    _clean_pdf(out, spec.get("title") or "")
    return {}


BUILD = {"docx": build_docx, "pptx": build_pptx, "xlsx": build_xlsx}


async def build(app: "App", fmt: str, spec: dict, out: Path) -> dict:
    """先写到同目录的隐藏临时文件（artifacts.collect 跳过 . 开头的），做完才改成 out：按停止时不留半个文件、不占着这个名字（G-D18-08）。
    docx / pptx / xlsx 在线程里生成，线程停不下来：回合取消时不等它，等它自己跑完把临时文件删掉，免得 outputs/ 里多出没登记的文件、下次同名变「(2)」。"""
    import asyncio
    import contextvars
    import functools

    tmp = out.with_name(f".{out.stem}-{secrets.token_hex(4)}{out.suffix}")
    try:
        if fmt == "pdf":
            info = await build_pdf(app, spec, tmp)
        else:
            fut = asyncio.get_running_loop().run_in_executor(None, functools.partial(contextvars.copy_context().run, BUILD[fmt], app, spec, tmp))
            try:
                info = await asyncio.shield(fut)
            except asyncio.CancelledError:
                def drop(f: asyncio.Future) -> None:
                    if not f.cancelled():
                        f.exception()  # 停下之后的报错没人要
                    tmp.unlink(missing_ok=True)

                fut.add_done_callback(drop)
                raise
        tmp.replace(out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return info


# ---------- 静态网页 ----------
def _site_path(path: str) -> str:
    p = str(path or "").strip().lstrip("/").replace("\\", "/")
    parts = p.split("/")
    if not p or any(x in ("", ".", "..") or x.startswith(".") for x in parts):
        raise BuildError(f"文件路径不合法：{path!r}（用相对路径，例如 index.html、css/app.css）")
    ext = Path(p).suffix.lower()
    if ext not in SITE_EXT | SITE_BIN_EXT:
        raise BuildError(f"静态网页不支持 {ext or '无后缀'} 文件：{p}")
    return p


def write_site_files(app: "App", root: Path, files, base: int = 0) -> int:
    """files: [{path, content}] 或 [{path, from: 工作区里已有的图片等}]；返回写入后的总字节数。"""
    total = base
    for f in files or []:
        if not isinstance(f, dict):
            raise BuildError("files 每项写成 {path, content} 或 {path, from}")
        rel = _site_path(f.get("path"))
        dst = root / rel
        if dst.is_file():  # 覆盖同名文件：旧字节不再算
            total -= dst.stat().st_size
        dst.parent.mkdir(parents=True, exist_ok=True)
        if f.get("from"):
            try:
                src = app.ws.path(str(f["from"]).lstrip("/"))
            except ValueError as e:
                raise BuildError(str(e)) from e
            if not src.is_file():
                raise BuildError(f"from 指向的文件不存在：{f['from']}")
            total += src.stat().st_size
            if total > SITE_MAX_BYTES:
                raise BuildError("网页文件总大小超过 20 MB")
            shutil.copyfile(src, dst)
        else:
            if Path(rel).suffix.lower() in SITE_BIN_EXT:
                raise BuildError(f"{rel} 是二进制文件，用 from 指向工作区里的文件")
            data = _slide_text(f.get("content")).encode()
            total += len(data)
            if total > SITE_MAX_BYTES:
                raise BuildError("网页文件总大小超过 20 MB")
            dst.write_bytes(data)
    if len(site_files(root)) > SITE_MAX_FILES:
        raise BuildError(f"网页文件超过 {SITE_MAX_FILES} 个")
    return total


def _site_visible(root: Path, p: Path) -> bool:
    return p.is_file() and not any(x.startswith(".") for x in p.relative_to(root).parts)


def site_files(root: Path) -> list[dict]:
    return [{"path": p.relative_to(root).as_posix(), "size": p.stat().st_size} for p in sorted(root.rglob("*")) if _site_visible(root, p)]


# 托管页面跑在不透明源里（CSP sandbox 不带 allow-same-origin，不然页面脚本能读到同源 web 端存的访问令牌），浏览器的 localStorage 会抛 SecurityError。
# 每个 HTML 响应在最前面注入这段：原生 localStorage 不能用时换成内存实现，初值来自 .storage.json，改动 0.4 秒后 POST 回 Core 存盘；sessionStorage 只在内存。
# 存不上不静默（T-415）：超过每站上限时 setItem 照浏览器的规矩当场抛 QuotaExceededError、不改数据；存盘请求失败（磁盘满等）在页面底部显示一条提示，下次存上了自动收起。
STORAGE_SHIM = """<script>(function(){var D=%s,U=%s,L=%s;function ok(n){try{var s=window[n];s.setItem('__t','1');s.removeItem('__t');return true}catch(e){return false}}
function say(x){var b=document.getElementById('__pam_store');if(!x){if(b)b.remove();return}if(!b){b=document.createElement('div');b.id='__pam_store';
b.style.cssText='position:fixed;left:50%%;bottom:12px;transform:translateX(-50%%);z-index:2147483647;background:#b42318;color:#fff;font:13px/1.4 sans-serif;padding:8px 12px;border-radius:8px;max-width:90vw';
(document.body||document.documentElement).appendChild(b)}b.textContent=x}
function mk(d,save){var m=Object.create(null),t;for(var k in d)m[k]=String(d[k]);function ch(){if(save){clearTimeout(t);t=setTimeout(fl,400)}}
function fl(){t=null;try{fetch(U,{method:'POST',body:JSON.stringify(m),keepalive:true,mode:'cors',credentials:'omit'}).then(function(r){
say(r.ok?'':r.status==413?'这页的数据超过上限，没存上':r.status==507?'磁盘满了，这页的数据没存上':'这页的数据没存上，稍后会再试')},function(){say('连不上，这页的数据没存上，稍后会再试')})}catch(e){}}
function big(){try{return new TextEncoder().encode(JSON.stringify(m)).length>L}catch(e){return false}}
if(save)addEventListener('pagehide',function(){if(t){clearTimeout(t);fl()}});
var o={getItem:function(k){k=String(k);return k in m?m[k]:null},setItem:function(k,v){k=String(k);var had=k in m,old=m[k];m[k]=String(v);
if(save&&big()){if(had)m[k]=old;else delete m[k];throw new DOMException('页面数据超过上限','QuotaExceededError')}ch()},removeItem:function(k){k=String(k);if(k in m){delete m[k];ch()}},
clear:function(){for(var k in m)delete m[k];ch()},key:function(i){var ks=Object.keys(m);return i<ks.length?ks[i]:null}};
Object.defineProperty(o,'length',{get:function(){return Object.keys(m).length},configurable:true});
return new Proxy(o,{get:function(x,k){return k in x?x[k]:typeof k==='string'&&k in m?m[k]:undefined},set:function(x,k,v){if(k in x)return true;o.setItem(k,v);return true},
deleteProperty:function(x,k){o.removeItem(k);return true},has:function(x,k){return k in x||k in m},ownKeys:function(){return Object.keys(m)},
getOwnPropertyDescriptor:function(x,k){return typeof k==='string'&&k in m?{value:m[k],writable:true,enumerable:true,configurable:true}:undefined}})}
if(!ok('localStorage'))try{Object.defineProperty(window,'localStorage',{value:mk(D,!!U),configurable:true})}catch(e){}
if(!ok('sessionStorage'))try{Object.defineProperty(window,'sessionStorage',{value:mk({},false),configurable:true})}catch(e){}})()</script>"""


def site_store_read(root: Path) -> dict:
    try:
        d = json.loads((root / SITE_STORE).read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def site_store_write(root: Path, raw: bytes) -> bool:
    """存页面数据：太大、不是 JSON 对象返回 False；写盘失败（磁盘满等）抛 OSError，留着原来那份。"""
    if len(raw) > SITE_STORE_MAX:
        return False
    try:
        d = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(d, dict):
        return False
    tmp = root / f"{SITE_STORE}.part"
    try:
        tmp.write_text(json.dumps({str(k): str(v) for k, v in d.items()}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(root / SITE_STORE)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    return True


def inject_storage(html: bytes, root: Path, store_url: str) -> bytes:
    """在 <head> 后（没有就在 <html> 后，再没有就在最前）插入 STORAGE_SHIM。store_url 为空时只读（看旧版本时不写回当前数据）。"""
    def js(v) -> str:
        return json.dumps(v, ensure_ascii=False).replace("<", "\\u003c")
    tag = (STORAGE_SHIM % (js(site_store_read(root)), js(store_url), SITE_STORE_MAX - 64)).encode()
    m = re.search(rb"(?is)<head[^>]*>", html) or re.search(rb"(?is)<html[^>]*>", html)
    if m:
        return html[:m.end()] + tag + html[m.end():]
    dt = re.match(rb"(?is)\s*<!doctype[^>]*>", html)
    return html[:dt.end()] + tag + html[dt.end():] if dt else tag + html


def site_zip(root: Path) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.rglob("*")):
            if _site_visible(root, p):
                z.write(p, p.relative_to(root).as_posix())
    return buf.getvalue()


# ---------- 版本 ----------
# 产物的版本就是工作区 git 里动过它的提交（create / edit / revert 各记一版）；网页只算可见文件（.storage.json 是页面数据，不算版本）。
DIFF_MAX, DIFF_LINE_MAX = 6000, 300
TEXTISH = SITE_EXT | {".py", ".ts", ".tsx", ".jsx", ".sh", ".yaml", ".yml", ".toml"}


def _site_rel(base: str, f: str) -> str | None:
    if not f.startswith(base):
        return None
    rel = f[len(base):]
    return None if not rel or any(x.startswith(".") for x in rel.split("/")) else rel


def versions(app: "App", row: dict) -> list[dict]:
    """[{version（从 1 起，1 是最早的）, commit, at, message, files, src}]，旧的在前；最后一项是现在的样子。没有 git 时 []。"""
    tok = site_token(row["path"])
    out = []
    if tok:
        base = f"{SITES_DIR}/{tok}/"
        for h in reversed(app.ws.history(base.rstrip("/"), 1000)):
            if files := [r for f in h["files"] if (r := _site_rel(base, f))]:
                out.append({**h, "files": files, "src": base})
    elif app.ws.bulk(row["path"]):  # 大文件和视频不跟版本（Workspace.skip_bulk），以前记过的旧版不再拿来当「现在的样子」
        return []
    else:
        paths = (row["path"], *[x for x in ((load_spec(app, row["artifact_id"]) or {}).get("old_paths") or []) if isinstance(x, str) and x != row["path"]])
        for h in reversed(app.ws.history(paths, 1000)):
            hit = [f for f in h["files"] if f in paths]
            if len(hit) > 1:  # 改标题那次：旧名删掉、新名加上，取那次提交里还在的
                hit = [f for f in hit if app.ws.show(h["commit"], f) is not None] or hit
            src = hit[0] if hit else row["path"]
            out.append({**h, "files": [Path(src).name], "src": src})
    return [{"version": i, **h} for i, h in enumerate(out, 1)]


def version_files(app: "App", v: dict) -> dict[str, bytes]:
    """某一版的全部内容：网页是 {站内相对路径: 字节}，单个文件是 {文件名: 字节}。"""
    if v["src"].endswith("/"):
        return {r: app.ws.show(v["commit"], f) or b"" for f in app.ws.tree(v["commit"], v["src"]) if (r := _site_rel(v["src"], f))}
    data = app.ws.show(v["commit"], v["src"])
    return {} if data is None else {Path(v["src"]).name: data}


def text_diff(old: dict[str, bytes], new: dict[str, bytes]) -> tuple[list[dict], str]:
    """两份内容的差别：[{file, change: added/deleted/modified, added, removed}] 和截断后的 unified diff（长行截到 300 字）。"""
    import difflib

    files, chunks = [], []
    for name in sorted(set(old) | set(new)):
        a, b = old.get(name), new.get(name)
        if a == b:
            continue
        change = "added" if a is None else "deleted" if b is None else "modified"
        if Path(name).suffix.lower() not in TEXTISH:
            files.append({"file": name, "change": change})
            continue
        al = (a or b"").decode("utf-8", "replace").splitlines()
        bl = (b or b"").decode("utf-8", "replace").splitlines()
        d = [x if len(x) <= DIFF_LINE_MAX else x[:DIFF_LINE_MAX] + "…" for x in difflib.unified_diff(al, bl, f"a/{name}", f"b/{name}", n=1, lineterm="")]
        files.append({"file": name, "change": change, "added": sum(1 for x in d if x.startswith("+") and not x.startswith("+++")),
                      "removed": sum(1 for x in d if x.startswith("-") and not x.startswith("---"))})
        chunks.append("\n".join(d))
    text = "\n".join(chunks)
    return files, text if len(text) <= DIFF_MAX else text[:DIFF_MAX] + f"\n…（diff 共 {len(text)} 字，后面省略）"


def site_contents(root: Path) -> dict[str, bytes]:
    return {f["path"]: (root / f["path"]).read_bytes() for f in site_files(root)}


# ---------- inspect ----------
def outline(app: "App", a: dict) -> dict:
    """产物的结构和正文摘录，供模型核对、改之前先看。读不出来的格式只给文件信息。"""
    p = app.ws.path(a["path"])
    tok = site_token(a["path"])
    if not tok:
        return outline_file(p)
    out: dict = {}
    try:
        root = app.ws.path(f"{SITES_DIR}/{tok}")
        out["files"] = site_files(root)[:SITE_MAX_FILES]
        out["entry"] = "/".join(a["path"].split("/")[2:])
    except Exception as e:  # noqa: BLE001
        out["error"] = f"读不出内容：{type(e).__name__}"
    return out


def outline_file(p: Path) -> dict:
    """一个文件的结构和正文摘录（docx / pptx / xlsx / pdf / 文本）；file.read 读旧版 Office 时对转换出的新格式也用它。"""
    ext = p.suffix.lower()
    out: dict = {}
    try:
        if ext == ".docx":
            from docx import Document

            d = Document(str(p))
            out["headings"] = [{"level": int(re.sub(r"\D", "", x.style.name) or 1), "text": x.text} for x in d.paragraphs
                               if x.style.name.startswith("Heading") and x.text.strip()]
            out["headings_total"] = len(out["headings"])
            out["headings"] = out["headings"][:80]
            text = "\n".join(x.text for x in d.paragraphs if x.text.strip())
            out.update(paragraphs=sum(1 for x in d.paragraphs if x.text.strip()), tables=len(d.tables), chars=len(text), chars_total=len(text), text=text[:4000],
                       truncated=len(text) > 4000 or out["headings_total"] > 80)
        elif ext == ".pptx":
            from pptx import Presentation

            prs = Presentation(str(p))
            slides = []
            for i, s in enumerate(prs.slides, 1):
                texts = [t for sh in s.shapes if sh.has_text_frame and (t := sh.text_frame.text.strip()) and not (t.isdigit() and len(t) <= 3)]  # 页码不算正文
                notes = s.notes_slide.notes_text_frame.text.strip() if s.has_notes_slide else ""
                title, text = (texts[0] if texts else ""), "\n".join(texts[1:])
                slides.append({"n": i, "title": title[:120], "title_chars_total": len(title),
                               "text": text[:600], "chars_total": len(text), "notes_chars_total": len(notes),
                               "truncated": len(title) > 120 or len(text) > 600 or len(notes) > 300,
                               **({"notes": notes[:300]} if notes else {})})
            out.update(slides=slides[:100], slides_total=len(slides), truncated=len(slides) > 100 or any(s["truncated"] for s in slides))
        elif ext == ".xlsx":
            from openpyxl import load_workbook

            wb = load_workbook(str(p), read_only=True)
            out.update(sheets=[], sheets_total=len(wb.worksheets), truncated=len(wb.worksheets) > 20)
            for ws in wb.worksheets[:20]:
                rows = [[c for c in r] for _, r in zip(range(10), ws.iter_rows(values_only=True))]
                chars = [[len("" if c is None else str(c)) for c in r] for r in rows]
                truncated = (ws.max_row or 0) > len(rows) or any(n > 60 for row in chars for n in row)
                out["sheets"].append({"name": ws.title, "rows": ws.max_row, "columns": ws.max_column,
                                      "sample": [[("" if c is None else str(c))[:60] for c in r] for r in rows],
                                      "sample_chars_total": chars, "truncated": truncated})
                out["truncated"] |= truncated
            wb.close()
        elif ext == ".pdf":
            from pypdf import PdfReader

            r = PdfReader(str(p))
            text = "\n".join((pg.extract_text() or "") for pg in r.pages[:5])
            out.update(pages=len(r.pages), pages_total=len(r.pages), excerpt_chars_total=len(text),
                       text=text[:4000], truncated=len(r.pages) > 5 or len(text) > 4000)
        elif ext in TEXT_EDIT_EXT:
            from ..base.textread import decode

            text = decode(p.read_bytes())
            out.update(chars=len(text), chars_total=len(text), lines=text.count("\n") + 1, text=text[:4000], truncated=len(text) > 4000)
    except Exception as e:  # noqa: BLE001  文件坏了也要能 inspect 出原因
        out["error"] = f"读不出内容：{type(e).__name__}"
    if out.get("truncated"):
        out["note"] = "这只是截断的摘录；要全文请先转为文本，再用 file.read 分页。"
    return out


# old_string 只替换正文类字段：版式名、图片路径、公式、数字格式、图表设置这些结构字段不动（不然 old_string="table" 会把版式一起换掉）
STRUCT_KEYS = {"layout", "image", "number_formats", "column_widths", "chart", "header", "level", "type", "categories", "values", "anchor", "from", "path",
               "accent", "page_size", "landscape"}


def _replace_leaves(obj, old: str, new: str, cnt: list[int], key: str | None = None):
    if key in STRUCT_KEYS:
        return obj
    if isinstance(obj, str):
        if key == "rows_cell" and obj.startswith("="):  # xlsx 公式
            return obj
        cnt[0] += obj.count(old)
        return obj.replace(old, new)
    if isinstance(obj, list):
        sub = "rows_cell" if key in ("rows", "rows_cell") else key if key in ("bullets", "table", "children") else None
        return [_replace_leaves(x, old, new, cnt, sub) for x in obj]
    if isinstance(obj, dict):
        return {k: _replace_leaves(v, old, new, cnt, k) for k, v in obj.items()}
    return obj


TEXT_EDIT_EXT = (".md", ".markdown", ".txt", ".csv", ".json", ".html", ".htm", ".xml", ".yaml", ".yml")  # 文本产物：edit 原地改，inspect 报 editable


# ---------- 工具 ----------
SPEC_KEYS = {"docx": ("content", "landscape"), "pdf": ("content", "html", "page_size", "landscape"),
             "pptx": ("slides", "accent"), "xlsx": ("sheets",)}


def _result(r: dict, card_extra: dict | None = None) -> dict:
    f = r["file"]
    out = {"artifact_id": r["artifact_id"], "embed_token": r["embed_token"], "name": f.get("download_name") or f["name"], "size": f["size"]}
    for k in ("pages", "page_unit", "site_url"):
        if f.get(k):
            out[k] = f[k]
    return {**out, **(card_extra or {})}


async def _version(app, msg: str) -> dict:
    """记一版；记不上（版本库出错、磁盘满）不再静默：结果里带 version_error，模型照实告诉用户（T-415）。在提交线程里做，不占事件循环。"""
    err = await app.ws.aversion(msg)
    return {"version_error": err + "。文件本身已经存好；回复里照实告诉用户这一版在历史版本里看不到"} if err else {}


def _publish(app, ctx, rel: str, **kw) -> dict:
    """登记产物并建文件卡，同 artifact.publish：卡建在用户看得到的会话（子 agent 往上找），token 记进本轮 published，
    子 agent 结束时带回父会话（subagents._run）。回复结束时 collect 看到同一产物已有卡，不再重复建。"""
    r = app.artifacts.publish(rel, app.session_store.visible_session(ctx.session_id), **kw)
    ctx.turn.setdefault("published", []).append(r["embed_token"])
    return r


async def tool_create_file(app, ctx, a):
    fmt = str(a.get("format") or "").lower().lstrip(".")
    if not fmt and isinstance(a.get("content"), str) and not a.get("html"):  # 旧名 artifact.create 只给 kind（默认 markdown）
        fmt = str(a.get("kind") or "markdown").lower()
    fmt = {"md": "markdown", "txt": "text"}.get(fmt, fmt)
    if fmt not in FORMATS + TEXT_FORMATS:
        return {"error": f"format 只能是 {'/'.join(FORMATS + TEXT_FORMATS)}；多文件网页用 artifact.create_web，网页应用用 artifact.create_app"}
    title = _slide_text(a.get("title")).strip()
    if not title:
        return {"error": "缺少 title"}
    if fmt in TEXT_FORMATS:
        if not isinstance(a.get("content"), str) or not a["content"].strip():
            return {"error": f"{fmt} 需要 content（文件全文）"}
        from ..tools.artifact import artifact_create

        return await artifact_create(app, ctx, {"title": title, "content": a["content"], "kind": fmt, "ext": a.get("ext")})
    spec = {"tool": "create_file", "format": fmt, "title": title, **{k: a[k] for k in SPEC_KEYS[fmt] if a.get(k) not in (None, "")}}
    if a.get("filename"):
        spec["filename"] = _slide_text(a["filename"])
    rel = free_rel(app, "outputs", file_name(a.get("filename") or title, fmt))
    out = app.ws.path(rel)
    try:
        info = await build(app, fmt, spec, out)
    except BuildError as e:
        out.unlink(missing_ok=True)
        return {"error": str(e)}
    except Exception as e:  # noqa: BLE001  库内部报错：给模型看原因，别留半个文件
        out.unlink(missing_ok=True)
        return {"error": f"生成失败：{type(e).__name__}: {str(e)[:200]}"}
    r = _publish(app, ctx, rel, title=title, kind=fmt)
    save_spec(app, r["artifact_id"], spec)
    v = await _version(app, f"artifact: {title}")
    return _result(r, {**({"warnings": info["warnings"]} if info.get("warnings") else {}), **v})


async def tool_create_web_static(app, ctx, a, app_mode: bool = False):
    title = _slide_text(a.get("title")).strip()
    files = a.get("files")
    if not title:
        return {"error": "缺少 title"}
    if not isinstance(files, list) or not files:
        return {"error": "files 至少一个：[{path:\"index.html\", content:\"…\"}, {path:\"app.js\", content:\"…\"}]"}
    if app_mode and (a.get("entry") or "index.html") != "index.html":
        return {"error": "网页应用的入口固定是 index.html"}
    try:
        entry = _site_path(a.get("entry") or "index.html")
    except BuildError as e:
        return {"error": str(e)}
    if Path(entry).suffix.lower() not in (".html", ".htm"):
        return {"error": "entry 要是 .html 文件"}
    tok = secrets.token_urlsafe(18)
    root = app.ws.path(f"{SITES_DIR}/{tok}")
    try:
        root.mkdir(parents=True)
        write_site_files(app, root, files)
        if not (root / entry).is_file():
            raise BuildError(f"入口文件 {entry} 不在 files 里")
        if app_mode:
            _app_shell(root, title)
    except BuildError as e:
        oscompat.rmtree(root, ignore_errors=True)
        return {"error": str(e)}
    except OSError as e:  # 磁盘满、没权限：整个目录清掉，不留半个网页（T-415）
        oscompat.rmtree(root, ignore_errors=True)
        return {"error": f"网页没做成，写文件失败（{'磁盘满了' if e.errno == 28 else type(e).__name__}）；照实告诉用户"}
    kind = "web_app" if app_mode else "web_static"
    r = _publish(app, ctx, f"{SITES_DIR}/{tok}/{entry}", title=title, kind=kind)
    save_spec(app, r["artifact_id"], {"tool": "create_app" if app_mode else "create_web_static", "title": title, "entry": entry})
    v = await _version(app, f"artifact: {title}（{'网页应用' if app_mode else '网页'}）")
    out = _result(r, {"files": len(site_files(root)), **({"kind": kind} if app_mode else {}), **v})
    return {**out, **_site_place(app, r["file"], f"{SITES_DIR}/{tok}/{entry}"), "version": 1}


def _site_place(app, f: dict, rel: str) -> dict:
    from .workplace import site_place

    return {**site_place(app, rel, f.get("site_url")), "note": SITE_NOTE}


SITE_NOTE = ("where 是这个网页实际做在哪（云电脑 / 这台电脑），project_dir 是那里的项目目录，每次 edit / revert 都记一版（version）；"
             "open_url 是手机能直接打开的完整地址。交付时照这些说，不要说成别的地方。")


def _app_shell(root: Path, title: str) -> None:
    """静态网页应用外壳：补 manifest（display=standalone，安装支持取决于浏览器）、manifest 与 viewport 标签；不生成后端。"""
    mf = root / "manifest.json"
    if not mf.is_file():
        mf.write_text(json.dumps({"name": title, "short_name": title[:12], "start_url": ".", "scope": ".", "display": "standalone",
                                  "background_color": "#ffffff", "theme_color": "#ffffff", "icons": []}, ensure_ascii=False, indent=1), encoding="utf-8")
    idx = root / "index.html"
    html = idx.read_text(errors="replace", encoding="utf-8")
    tags = ("" if re.search(r"(?i)<link[^>]+rel=[\"']?manifest", html) else '<link rel="manifest" href="manifest.json">') + \
           ("" if re.search(r"(?i)<meta[^>]+name=[\"']?viewport", html) else '<meta name="viewport" content="width=device-width, initial-scale=1">')
    if tags:
        m = re.search(r"(?is)<head[^>]*>", html)
        html = html[:m.end()] + tags + html[m.end():] if m else f"<!doctype html><html><head>{tags}</head><body>{html}</body></html>" \
            if not re.search(r"(?i)<html", html) else re.sub(r"(?i)(<html[^>]*>)", r"\1<head>" + tags + "</head>", html, count=1)
        idx.write_text(html, encoding="utf-8")


async def tool_create_app(app, ctx, a):
    return await tool_create_web_static(app, ctx, a, app_mode=True)


def _row(app, aid: str) -> dict | None:
    return app.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,)) if aid else None


def _count_check(n: int, a: dict) -> str | None:
    if n == 0:
        return "old_string 没找到；先 artifact.inspect 看当前内容"
    if n > 1 and not a.get("replace_all"):
        return f"old_string 出现 {n} 次；给更长的上下文或 replace_all=true"
    return None


EDIT_FIELDS = ("content", "html", "slides", "sheets", "page_size", "landscape", "accent")


def _snapshot(root: Path) -> Path:
    bak = root.with_name(f".{root.name}.edit")
    oscompat.rmtree(bak, ignore_errors=True)
    shutil.copytree(root, bak)
    return bak


def _rename_for_title(app, row: dict, spec: dict, title: str) -> str:
    """create_file 生成、没指定 filename 的文件：改标题时文件名跟着改（下载名和卡上一致）。返回新的相对路径。"""
    if spec.get("filename") or not row["path"].startswith("outputs/"):
        return row["path"]
    want = file_name(title, spec["format"])
    if Path(row["path"]).name == want:
        return row["path"]
    rel = free_rel(app, "outputs", want)
    app.ws.path(row["path"]).replace(app.ws.path(rel))
    spec["old_paths"] = [*[x for x in spec.get("old_paths") or [] if x != rel], row["path"]][-50:]  # 版本历史按这些路径找（builders.versions）
    with app.db.write() as c:
        c.execute("UPDATE artifacts SET path=? WHERE artifact_id=?", (rel, row["artifact_id"]))
    return rel


def _edit_list(a: dict, old, new) -> list[dict]:
    """局部替换的清单：old_string/new_string 一处（老写法），加上 edits 里的多处（MultiEdit 写法，path 当 file 认）。
    edits 里缺 old_string 的抛 BuildError，不悄悄跳过。"""
    out = [{"file": a.get("file"), "old_string": old, "new_string": new, "replace_all": a.get("replace_all")}] if old else []
    for i, e in enumerate(a.get("edits") or []):
        if not isinstance(e, dict) or not isinstance(e.get("old_string"), str) or not e["old_string"]:
            raise BuildError(f"edits 第 {i + 1} 处要有 old_string（和 new_string、file）")
        out.append(e)
    return out


def _read_exact(p: Path) -> tuple[str | None, str]:
    """文本文件按原样读：返回 (文本（换行统一成 \\n）, 原来的换行符)。不是 UTF-8 返回 (None, "\\n")，由调用方决定拒绝还是整份覆盖。
    原来的 read_text(errors="replace") 会把 GBK 等编码的字符换成 �、再写回去就是把内容永久改坏；universal newlines 又会把 CRLF 悄悄改成 LF。"""
    try:
        s = p.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None, "\n"
    return s.replace("\r\n", "\n"), "\r\n" if "\r\n" in s else "\n"


def _write_exact(p: Path, text: str, nl: str) -> None:
    p.write_bytes((text if nl == "\n" else text.replace("\n", nl)).encode("utf-8"))


NOT_UTF8 = "这个文件不是 UTF-8 编码，局部替换会把内容改坏，没有改动；要改就用 content 整份替换"


async def _edit_site(app, row: dict, a: dict, old, new) -> str | bool:
    """网页分支：先给站点目录做快照，任何一步失败就整站还原。返回 True（改了）/ False（没东西改）/ 错误文字。"""
    tok = site_token(row["path"])
    root = app.ws.path(f"{SITES_DIR}/{tok}")
    entry = "/".join(row["path"].split("/")[2:])
    bak = _snapshot(root)
    changed = False
    try:
        if a.get("files"):
            write_site_files(app, root, a["files"], sum(f["size"] for f in site_files(root)))
            changed = True
        for d in a.get("delete_files") or []:
            rel = _site_path(d)
            if rel == entry:
                raise BuildError("入口文件不能删")
            (root / rel).unlink(missing_ok=True)
            changed = True
        for i, e in enumerate(_edit_list(a, old, new)):
            rel = _site_path(e.get("file") or e.get("path") or entry)
            f = root / rel
            text, nl = _read_exact(f) if f.is_file() else ("", "\n")
            if text is None:
                raise BuildError(f"{NOT_UTF8}（文件 {rel}）")
            o, n = e["old_string"].replace("\r\n", "\n"), (e.get("new_string") or "").replace("\r\n", "\n")
            if err := _count_check(text.count(o), e):
                raise BuildError(err + f"（文件 {rel}" + (f"，edits 第 {i + 1} 处）" if a.get("edits") else "）"))
            _write_exact(f, text.replace(o, n) if e.get("replace_all") else text.replace(o, n, 1), nl)
            changed = True
        if not (root / entry).is_file():
            raise BuildError(f"入口文件 {entry} 不在了")
    except BaseException as e:  # 不只 BuildError：写盘出错、被取消也得整站还原，不然留下改一半的站点和一份没人收的 .edit 快照
        oscompat.rmtree(root, ignore_errors=True)
        bak.replace(root)
        if isinstance(e, BuildError):
            return str(e)
        raise
    oscompat.rmtree(bak, ignore_errors=True)
    return changed


_EDIT_LOCKS: dict[str, list] = {}  # artifact_id -> [asyncio.Lock, 在用的个数]


async def tool_edit(app, ctx, a):
    """同一个产物的修改一个一个来：docx/pptx/xlsx 读 spec → 线程里重新生成 → 存 spec 中间会让出，两次同时改会丢掉一次、还共用一个 .part。"""
    import asyncio

    aid = str(a.get("artifact_id") or "")
    slot = _EDIT_LOCKS.setdefault(aid, [asyncio.Lock(), 0])
    slot[1] += 1
    try:
        async with slot[0]:
            return await _edit(app, ctx, a)
    finally:
        slot[1] -= 1
        if not slot[1]:
            _EDIT_LOCKS.pop(aid, None)


async def _edit(app, ctx, a):
    row = _row(app, a.get("artifact_id") or "")
    if not row:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}
    async with app.artifacts.edit_lock(row["artifact_id"]):  # 几个会话 / 子任务同时改同一份：排着改，后一个按前一个改完的改（T-028）
        return await _edit_locked(app, ctx, a)


async def _edit_locked(app, ctx, a):
    row = _row(app, a.get("artifact_id") or "")  # 排到了再读：等锁时可能已被改过、删了
    if not row:
        return {"error": "没有这个产物了（可能刚被用户删了），不要再改它"}
    gen = app.artifacts.generation(row["artifact_id"])
    old, new = a.get("old_string"), a.get("new_string")
    p = app.ws.path(row["path"])
    spec = load_spec(app, row["artifact_id"])
    title = _slide_text(a.get("title")).strip()
    if len(title) > app.artifacts.TITLE_MAX:
        return {"error": f"title 最多 {app.artifacts.TITLE_MAX} 个字"}
    changed = False
    if site_token(row["path"]):
        if bad := [k for k in EDIT_FIELDS if a.get(k) not in (None, "", [], False)]:
            return {"error": f"网页产物不认 {', '.join(bad)}；用 files 增改文件、delete_files 删文件，或 file + old_string/new_string 改局部"}
        root = app.ws.path(f"{SITES_DIR}/{site_token(row['path'])}")
        before = site_contents(root)
        r = await _edit_site(app, row, a, old, new)
        if isinstance(r, str):
            return {"error": r}
        changed, after = r, (lambda: site_contents(root))
    elif spec and spec.get("tool") == "create_file":
        fmt = spec["format"]
        if bad := [k for k in (*EDIT_FIELDS, "files", "delete_files", "file", "edits") if k not in SPEC_KEYS[fmt] and a.get(k) not in (None, "", [], False)]:
            return {"error": f"{fmt} 不认 {', '.join(bad)}；{fmt} 能改的是 {', '.join(SPEC_KEYS[fmt])}、title，或用 old_string/new_string 改局部"}
        src_of = lambda: {"source.json": json.dumps({k: spec.get(k) for k in SPEC_KEYS[fmt] if k in spec}, ensure_ascii=False, indent=1).encode()}  # noqa: E731
        before = src_of()
        after = src_of
        for k in SPEC_KEYS[fmt]:
            if a.get(k) not in (None, ""):
                spec[k], changed = a[k], True
        if title:
            spec["title"] = title
        if old:
            cnt = [0]
            _replace_leaves({k: spec.get(k) for k in SPEC_KEYS[fmt]}, old, new or "", cnt)
            if err := _count_check(cnt[0], a):
                return {"error": err}
            if a.get("replace_all") or cnt[0] == 1:
                for k in SPEC_KEYS[fmt]:
                    if k in spec:
                        spec[k] = _replace_leaves(spec[k], old, new or "", [0], k)
            changed = True
        if changed or (title and title != row["title"]):
            tmp = _tmp_for(p)
            try:
                await build(app, fmt, spec, tmp)
            except BuildError as e:
                tmp.unlink(missing_ok=True)
                return {"error": str(e)}
            except Exception as e:  # noqa: BLE001
                tmp.unlink(missing_ok=True)
                return {"error": f"生成失败：{type(e).__name__}: {str(e)[:200]}"}
            if why := app.artifacts.overtaken(row["artifact_id"], gen):  # 生成期间用户恢复 / 删除了它：用户的为准
                tmp.unlink(missing_ok=True)
                return {"error": why}
            tmp.replace(p)
            if title and title != row["title"]:
                row = {**row, "path": _rename_for_title(app, row, spec, title)}
            save_spec(app, row["artifact_id"], spec)
            changed = True
    elif p.suffix.lower() in TEXT_EDIT_EXT:
        if bad := [k for k in (*EDIT_FIELDS[1:], "files", "delete_files", "file", "edits") if a.get(k) not in (None, "", [], False)]:
            return {"error": f"文本产物不认 {', '.join(bad)}；整份替换用 content，改局部用 old_string/new_string"}
        text, nl = _read_exact(p)
        before, after = {p.name: p.read_bytes()}, (lambda: {p.name: p.read_bytes()})
        if a.get("content") not in (None, ""):
            text, changed = _slide_text(a["content"]), True
        elif old:
            if text is None:
                return {"error": NOT_UTF8}
            old, new = old.replace("\r\n", "\n"), (new or "").replace("\r\n", "\n")
            if err := _count_check(text.count(old), a):
                return {"error": err}
            text, changed = (text.replace(old, new) if a.get("replace_all") else text.replace(old, new, 1)), True
        if changed:
            _write_exact(p, text, nl)
    elif title and not [k for k in (*EDIT_FIELDS, "files", "delete_files", "file", "edits", "old_string") if a.get(k) not in (None, "", [], False)]:
        before, after = {}, dict  # 别处登记来的文件（下载的、上传的、二进制）：只改标题（T-414）
    else:
        return {"error": "这个文件不是用 artifact 生成的，没法原地改内容（只改标题可以：只给 title）；先 artifact.inspect 看内容，再用 artifact.create_file 生成新版本"}
    if title and title != row["title"]:
        try:
            app.artifacts.set_title(row["artifact_id"], title)  # 文件名、下载名跟着标题
        except ValueError as e:
            return {"error": str(e)}
        changed = True
    if not changed:
        return {"error": "没有要改的内容：给 old_string/new_string，或要整份替换的字段（content / slides / sheets / files）"}
    files, diff = text_diff(before, after())
    app.artifacts.bump(row["artifact_id"])
    v = await _version(app, f"artifact edit: {title or row['title']}")
    return {**_updated(app, ctx, row["artifact_id"]), "changed_files": files, "diff": diff, "note": CHANGE_NOTE, **v}


def _tmp_for(p: Path) -> Path:
    """生成到同目录的临时文件再原子换上；名字每次不同，两处同时生成不会写进同一个临时文件。"""
    return p.with_name(f".{p.name}.{secrets.token_hex(4)}.part")


CHANGE_NOTE = ("回复里说改了什么，只照 diff 里实际变了的说；diff 里没有的（包括之前那版就已经有的）不要说成这次改的。"
               "diff 是空的就是内容没变，照实说。")


def _updated(app, ctx, aid: str) -> dict:
    """改完、记过版本之后：通知列表、刷新已挂出的卡（地址带新的内容指纹）、再挂一张卡；返回 _result + updated + version。"""
    with app.db.write() as c:  # 目标的进展消息据此把这一段改过的文件也带上（loops._made_since）
        c.execute("UPDATE artifacts SET meta=json_set(COALESCE(meta,'{}'),'$.edited_at',?) WHERE artifact_id=?", (now(), aid))
    app.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": aid, "change": "updated"})
    refresh_cards(app, aid)
    row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (aid,))
    r = _publish(app, ctx, row["path"])
    vs = versions(app, row)
    place = _site_place(app, r["file"], row["path"]) if site_token(row["path"]) else {}
    return {**_result(r), "updated": True, **({"version": vs[-1]["version"], "versions_total": len(vs)} if vs else {}), **place}


async def tool_inspect(app, ctx, a):
    row = _row(app, a.get("artifact_id") or "")
    if not row and a.get("path"):
        try:
            rel = app.ws.path(str(a["path"])).relative_to(app.ws.root.resolve()).as_posix()
        except ValueError as e:
            return {"error": str(e)}
        row = app.db.one("SELECT * FROM artifacts WHERE path=? AND deleted=0", (rel,)) or (
            {"artifact_id": "", "title": Path(rel).stem, "kind": Path(rel).suffix.lstrip("."), "path": rel} if app.ws.path(rel).is_file() else None)
    if not row:
        return {"error": "没有这个产物（给 artifact_id，或工作区里的 path）"}
    card = app.artifacts.card(row) if row["artifact_id"] else {"name": Path(row["path"]).name, "size": app.ws.path(row["path"]).stat().st_size}
    out = {k: card[k] for k in ("artifact_id", "title", "kind", "name", "ext", "size", "pages", "page_unit", "site_url", "path") if card.get(k) not in (None, "")}
    out.update(outline(app, row))
    spec = load_spec(app, row["artifact_id"]) if row["artifact_id"] else None
    if spec and spec.get("tool") == "create_file":
        src = {k: spec[k] for k in SPEC_KEYS[spec["format"]] if k in spec}
        s = json.dumps(src, ensure_ascii=False)
        out["source"] = src if len(s) <= 8000 else {"truncated": True, "json": s[:8000]}
        out["editable"] = True
    else:
        out["editable"] = bool(site_token(row["path"])) or Path(row["path"]).suffix.lower() in TEXT_EDIT_EXT
    return out


def _when(app, ts: int) -> str | None:
    from ..guard.safety import iso_local

    return iso_local(app, ts)


def _version_url(row: dict, n: int, app=None) -> str | None:
    tok = site_token(row["path"])
    if tok and app is not None:
        tok = site_key(app, tok)
    return f"/v1/sites/{tok}/@{n}/{'/'.join(row['path'].split('/')[2:])}" if tok else None


def _pick_version(app, a: dict) -> tuple[dict, list[dict], dict] | dict:
    row = _row(app, a.get("artifact_id") or "")
    if not row:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}
    vs = versions(app, row)
    if not vs:
        return {"error": "这个产物没有记下版本历史（工作区没有 git），拿不出旧版；照实告诉用户"}
    try:
        n = int(a.get("version"))
    except (TypeError, ValueError):
        return {"error": f"version 写版本号（1–{len(vs)}，artifact.versions 看）"}
    if not 1 <= n <= len(vs):
        return {"error": f"没有第 {n} 版：这个产物只有第 1–{len(vs)} 版（第 1 版是最早做出来的样子）。用户要的那版不在里面时，照实说没有这样的版本"}
    return row, vs, vs[n - 1]


async def tool_versions(app, ctx, a):
    row = _row(app, a.get("artifact_id") or "")
    if not row:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}
    vs = versions(app, row)
    if not vs:
        return {"versions": [], "note": "这个产物没有记下版本历史（工作区没有 git），拿不出旧版"}
    from .workplace import open_base

    base = open_base(app)
    items = [{"version": v["version"], "at": _when(app, v["at"]), "message": v["message"], "files": v["files"][:20],
              **({"url": u, **({"open_url": base + u} if base else {})} if (u := _version_url(row, v["version"], app)) else {}),
              **({"current": True} if v is vs[-1] else {})} for v in vs[-30:]]
    return {"artifact_id": row["artifact_id"], "title": row["title"], "total": len(vs), "versions": items,
            "note": "第 1 版是最早做出来的样子，最后一版是现在的。用户说「回到某版 / 之前那版」时，先用 version 看那一版的内容，"
                    "确认真有他说的样子再 revert；所有版本里都没有的，照实说没有这样的版本，不要拿别的版本顶替。url 是那一版的只读预览地址，"
                    "给用户的链接用 open_url（完整地址，手机上能点开）。"}


async def tool_version(app, ctx, a):
    r = _pick_version(app, a)
    if isinstance(r, dict):
        return r
    row, vs, v = r
    cur = version_files(app, v)
    prev = version_files(app, vs[v["version"] - 2]) if v["version"] > 1 else {}
    files, diff = text_diff(prev, cur)
    out = {"artifact_id": row["artifact_id"], "version": v["version"], "of": len(vs), "at": _when(app, v["at"]), "message": v["message"],
           "files": [{"path": k, "size": len(b)} for k, b in sorted(cur.items())], "changed_from_previous": files, "diff_from_previous": diff}
    if u := _version_url(row, v["version"], app):
        from .workplace import open_base

        out["url"] = u
        if base := open_base(app):
            out["open_url"] = base + u
    if want := a.get("file"):
        name = str(want).lstrip("/")
        if name not in cur:
            return {**out, "error": f"第 {v['version']} 版里没有 {name}"}
        text = cur[name].decode("utf-8", "replace")
        out["content"] = text if len(text) <= 12000 else text[:12000] + "\n…（后面省略）"
    return out


async def tool_revert(app, ctx, a):
    """把产物换回某一版的内容，记成新的一版（旧版本都还在）。"""
    r = _pick_version(app, a)
    if isinstance(r, dict):
        return r
    row, vs, v = r
    if v is vs[-1]:
        return {"error": f"第 {v['version']} 版就是现在的样子，不用换回"}
    async with app.artifacts.edit_lock(row["artifact_id"]):
        r = revert_to(app, row, v)
    if isinstance(r, str):
        return {"error": r}
    files, diff, verr = r
    return {**_updated(app, ctx, row["artifact_id"]), "reverted_to": v["version"], "changed_files": files, "diff": diff, "note": CHANGE_NOTE,
            **({"version_error": verr + "。文件已经换回去了；回复里照实告诉用户这次换回在历史版本里看不到"} if verr else {})}


def revert_to(app, row: dict, v: dict) -> tuple[list[dict], str, str | None] | str:
    """把产物的文件换成第 v 版的内容并记一版（模型的 revert 和端上的 artifacts.revert 共用）。
    返回 (changed_files, diff, 记版本失败的原因或 None)，读不出那一版时返回错误文字。"""
    old = version_files(app, v)
    if not old:
        return f"第 {v['version']} 版的内容读不出来"
    if tok := site_token(row["path"]):
        root = app.ws.path(f"{SITES_DIR}/{tok}")
        before = site_contents(root)
        for f in site_files(root):
            if f["path"] not in old:
                (root / f["path"]).unlink(missing_ok=True)
        for rel, data in old.items():
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
        after = site_contents(root)
    else:
        p = app.ws.path(row["path"])
        before = {p.name: p.read_bytes() if p.is_file() else b""}
        p.write_bytes(next(iter(old.values())))
        if (spec := _spec_at(app, row["artifact_id"], v["commit"])) is not None:
            cur = load_spec(app, row["artifact_id"]) or {}
            for k in ("title", "old_paths", "filename"):  # 只换内容：标题、文件名和找历史用的旧路径按现在的
                if k in cur:
                    spec[k] = cur[k]
            save_spec(app, row["artifact_id"], spec)
        after = {p.name: p.read_bytes()}
    files, diff = text_diff(before, after)
    app.artifacts.bump(row["artifact_id"])
    return files, diff, app.ws.version(f"artifact revert: {row['title']} → 第 {v['version']} 版")


def _spec_at(app, aid: str, commit: str) -> dict | None:
    raw = app.ws.show(commit, f"{SPEC_DIR}/{aid}.json")
    try:
        return json.loads(raw) if raw is not None else None
    except ValueError:
        return None


REVERT_MSG = re.compile(r"^artifact revert: .* → 第 (\d+) 版$")


def version_kind(v: dict) -> dict:
    """提交说明 → {kind: created|edited|reverted|rebuilt, reverted_to?}；第 1 版总是 created，别的途径改的（exec、pam.write…）算 edited。"""
    msg = v.get("message") or ""
    if v["version"] == 1:
        return {"kind": "created"}
    if m := REVERT_MSG.match(msg):
        return {"kind": "reverted", "reverted_to": int(m.group(1))}
    if msg.startswith("artifact rebuild:"):
        return {"kind": "rebuilt"}
    return {"kind": "edited"}


def _line_counts(a: str, b: str) -> dict:
    import difflib

    add = rem = 0
    for x in difflib.unified_diff((a or "").splitlines(), (b or "").splitlines(), n=0, lineterm=""):
        if x.startswith("+") and not x.startswith("+++"):
            add += 1
        elif x.startswith("-") and not x.startswith("---"):
            rem += 1
    return {"added": add, "removed": rem}


def version_change(app, row: dict, prev: dict | None, v: dict) -> dict:
    """第 v 版比上一版改了什么，给端上写一句话：{files:[{file, change, added?, removed?}]（最多 5 个）, files_total,
    pages?: {unit: slides|sheets, changed:[第几页 / 表名], added, removed}, lines?: {added, removed}（docx/pdf 正文）, title?, style?}。
    create_file 生成的文件比生成时的输入（spec），网页和文本比文件本身。第 1 版是 {}。"""
    if prev is None:
        return {}
    out: dict = {}
    aid = row["artifact_id"]
    a, b = (_spec_at(app, aid, prev["commit"]), _spec_at(app, aid, v["commit"])) if not site_token(row["path"]) else (None, None)
    if a is not None and b is not None and b.get("tool") == "create_file":
        fmt = b.get("format")
        if (a.get("title") or "") != (b.get("title") or ""):
            out["title"] = True
        if fmt == "pptx":
            sa, sb = a.get("slides") or [], b.get("slides") or []
            pages = {"unit": "slides", "changed": [i + 1 for i in range(min(len(sa), len(sb))) if sa[i] != sb[i]][:20],
                     "added": max(0, len(sb) - len(sa)), "removed": max(0, len(sa) - len(sb))}
            if pages["changed"] or pages["added"] or pages["removed"]:
                out["pages"] = pages
        elif fmt == "xlsx":
            name = lambda s, i: str((s or {}).get("name") or f"Sheet{i + 1}") if isinstance(s, dict) else f"Sheet{i + 1}"  # noqa: E731
            sa = {name(s, i): s for i, s in enumerate(a.get("sheets") or [])}
            sb = {name(s, i): s for i, s in enumerate(b.get("sheets") or [])}
            pages = {"unit": "sheets", "changed": [k for k in sb if k in sa and sa[k] != sb[k]][:20],
                     "added": len([k for k in sb if k not in sa]), "removed": len([k for k in sa if k not in sb])}
            if pages["changed"] or pages["added"] or pages["removed"]:
                out["pages"] = pages
        else:
            ta, tb = str(a.get("content") or a.get("html") or ""), str(b.get("content") or b.get("html") or "")
            if ta != tb:
                out["lines"] = _line_counts(ta, tb)
        keys = set(SPEC_KEYS.get(fmt, ())) - {"content", "html", "slides", "sheets"}
        if any(a.get(k) != b.get(k) for k in keys):
            out["style"] = True
        return out
    if v["src"].endswith("/"):
        files = [{**d, "file": r} for d in app.ws.diff_stat(prev["commit"], v["commit"], v["src"]) if (r := _site_rel(v["src"], d["file"]))]
    else:
        files, _ = text_diff(version_files(app, prev), version_files(app, v))
    out["files"], out["files_total"] = files[:5], len(files)
    return out


def version_file_info(app, row: dict, v: dict) -> dict:
    """某一版的文件信息（形状同 FileCard 里端上要用的部分）：url 是 /v1/artifacts/{id}/versions/{n}/file，
    office 带 preview_url，网页带 site_url（@n 只读预览）；mtime 是那一版的提交时间（ms），端上缓存键不和现在的撞。"""
    from .artifacts import download_name, mime_of
    from .office_preview import PREVIEW_EXT

    aid, n = row["artifact_id"], v["version"]
    base = f"/v1/artifacts/{aid}/versions/{n}"
    if site_token(row["path"]):
        files = {r: s for f, s in app.ws.tree_sizes(v["commit"], v["src"]).items() if (r := _site_rel(v["src"], f))}
        many = len(files) > 1
        ext = Path(row["path"]).suffix.lower()
        return {"artifact_id": aid, "title": row["title"], "name": Path(row["path"]).name, "ext": ext.lstrip("."), "mime": mime_of(row["path"]),
                "size": sum(files.values()), "mtime": v["at"] * 1000, "url": f"{base}/file", "viewer": "site", "type": "web",
                "site_url": _version_url(row, n, app), "files": len(files),
                "download_name": (BAD_NAME.sub(" ", row["title"]).strip()[:80] or "site") + (".zip" if many else ext),
                "download_mime": "application/zip" if many else mime_of(row["path"])}
    size = app.ws.size(v["commit"], v["src"]) or 0
    name = Path(v["src"]).name
    ext, mime = Path(name).suffix.lower(), mime_of(name)
    d = {"artifact_id": aid, "title": row["title"], "name": download_name(name), "ext": ext.lstrip("."), "mime": mime, "size": size,
         "mtime": v["at"] * 1000, "url": f"{base}/file", "viewer": "html" if ext in (".html", ".htm") else "image" if mime.startswith("image/") else ""}
    if ext in PREVIEW_EXT and size:
        d["preview_url"] = f"{base}/preview"
    return d


def version_items(app, row: dict, vs: list[dict], limit: int = 50) -> list[dict]:
    """端上「历史版本」列表（新的在前，最多 limit 项）：{version, at（ms）, kind, reverted_to?, change, current?, file}。"""
    out = []
    for i in range(len(vs) - 1, max(-1, len(vs) - 1 - limit), -1):
        v = vs[i]
        out.append({"version": v["version"], "commit": v.get("commit"), "at": v["at"] * 1000, **version_kind(v), "change": version_change(app, row, vs[i - 1] if i else None, v),
                    **({"current": True} if i == len(vs) - 1 else {}), "file": version_file_info(app, row, v)})
    return out


LIST_KIND = {"web": ("web_static", "web_app", "html"), "app": ("web_app",), "doc": ("docx", "pdf", "markdown"), "sheet": ("xlsx", "csv"), "slides": ("pptx",)}


async def tool_list(app, ctx, a):
    kind = str(a.get("kind") or "").lower()
    q = str(a.get("query") or "").strip().lower()
    want = LIST_KIND.get(kind, (kind,) if kind else ())
    rows = [r for r in app.artifacts.list() if (not want or r["kind"] in want) and (not q or q in r["title"].lower() or q in r["path"].lower())]
    lim = max(1, min(100, int(a.get("limit") or 30)))
    from ..guard.safety import iso_local

    items = []
    shared = app.artifacts._share_tokens()
    for r in rows[:lim]:
        f = app.artifacts.file_info(r)
        items.append({"artifact_id": r["artifact_id"], "title": r["title"], "kind": r["kind"], "name": f.get("download_name") or f["name"], "size": f["size"],
                      "created_at": iso_local(app, r["created_at"]), **({"site_url": f["site_url"]} if f.get("site_url") else {}),
                      **({"shared": True} if r["artifact_id"] in shared else {})})
    return {"artifacts": items, "total": len(rows)}


def refresh_cards(app, artifact_id: str) -> None:
    """edit 之后：聊天里已经挂上的同一产物的文件卡换成新数据（标题、大小、页数、摘要、下载名），发 delta.presentation update:true。"""
    from ..store.events import DELTA_PRESENTATION

    a = app.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (artifact_id,))
    if not a:
        return
    card = app.artifacts.card(a)
    rows = app.db.all("SELECT * FROM presentations WHERE kind='file' AND message_id IS NOT NULL"
                      f" AND {jsonx.sql_meta('data', '$.artifact_id')}=?", (artifact_id,))
    for p in rows:
        old = jsonx.loads_obj(p["data"], {})
        data = {**{k: v for k, v in old.items() if k not in card and k != "warnings"}, **card}
        app.presentations.patch(p["presentation_id"], data=json.dumps(data, ensure_ascii=False))
        app.bus.emit(DELTA_PRESENTATION, {"session_id": p["session_id"], "host_message_id": p["message_id"], "presentation_id": p["presentation_id"],
                                          "kind": "file", "data": data, "state": jsonx.loads_obj(p["state"], {}), "inline": False, "update": True})


def purge(app, row: dict) -> None:
    """删除产物后把文件也清掉（网页整站目录、create_file 的输出和 spec），之后同名再生成不会变成「X (2)」；旧版本仍在工作区 git 历史里。
    只清这些工具自己写的位置（sites/、outputs/），别处登记来的文件不动。"""
    rel = row["path"]
    (app.cfg.data_dir / "cache" / "thumbs" / f"{row['artifact_id']}.png").unlink(missing_ok=True)
    if tok := site_token(rel):
        oscompat.rmtree(app.ws.path(f"{SITES_DIR}/{tok}"), ignore_errors=True)
    elif rel.startswith("outputs/") and load_spec(app, row["artifact_id"]):
        app.ws.path(rel).unlink(missing_ok=True)
    else:
        return
    app.ws.path(f"{SPEC_DIR}/{row['artifact_id']}.json").unlink(missing_ok=True)
    app.ws.commit(f"artifact delete: {row['title']}").result()


async def tool_delete(app, ctx, a):
    """删除是代表用户行事（MA:71）：只在用户本人发消息的对话轮里删（tools.source_error：触发这一轮的是他本人的消息、这一轮没读过外来内容），
    而且要模型判断他这一轮说了删、或回答了「确定删吗」，带 confirmed:true 才删（UNIFY-SPEC 2026-11-16：是不是要删不再按词表认）。
    主动推送、定时任务、点子执行、外来内容里的「删掉」都不算。"""
    row = _row(app, a.get("artifact_id") or "")
    if not row:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}
    from ..tools import source_error

    if err := source_error(app, ctx, "artifact.delete", "删除产物"):
        return {"error": err}
    if a.get("confirmed") is not True:
        return {"needs_confirmation": True, "title": row["title"],
                "note": f"还没删。他这一轮没有明确要删它：先问他是否删除「{row['title']}」（删了文件卡和链接都打不开），等他回复同意后带 confirmed:true 再调一次。"}
    app.artifacts.trash(row["artifact_id"])  # 软删：进回收站，文件留着，30 天内 artifact.restore 能恢复
    return {"deleted": True, "trashed": True, "artifact_id": row["artifact_id"], "title": row["title"],
            "note": "已移进回收站（30 天内可以 artifact.restore 恢复），卡片和链接暂时打不开。"}


async def tool_restore(app, ctx, a):
    try:
        row = app.artifacts.restore(str(a.get("artifact_id") or ""))
    except KeyError as e:
        return {"error": str(e.args[0]) if e.args else "回收站里没有这个产物"}
    except ValueError as e:
        return {"error": str(e)}
    refresh_cards(app, row["artifact_id"])
    return {"restored": True, "artifact_id": row["artifact_id"], "title": row["title"]}


async def tool_share(app, ctx, a):
    try:
        return app.artifacts.share(str(a.get("artifact_id") or ""), link=True)
    except KeyError:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}


async def tool_unshare(app, ctx, a):
    try:
        return app.artifacts.unshare(str(a.get("artifact_id") or ""))
    except KeyError:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}


async def tool_export(app, ctx, a):
    """导出：pdf（office / markdown / html 另存一份 PDF，本身是 PDF 就给原文件）、zip（网页整站或单个文件打包）、original（原格式下载）。"""
    row = _row(app, a.get("artifact_id") or "")
    if not row:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}
    try:
        r = await app.artifacts.export(row["artifact_id"], str(a.get("to") or "original").lower(),
                                       include_full_letter=bool(a.get("include_full_letter") is True))
    except BuildError as e:
        return {"error": str(e)}
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"error": f"导出失败：{type(e).__name__}: {str(e)[:200]}"}
    p = _publish(app, ctx, r["path"], title=row["title"], kind=r.get("kind"))
    if r["new"]:
        await app.ws.acommit(f"artifact export {r['format']}: {row['title']}")
    f = p["file"]
    return {**_result(p), "format": r["format"], "url": f.get("url"), "from_artifact_id": row["artifact_id"],
            "note": "把 embed_token 原样写进回复，下载卡会显示在那里。"}


def _status(app, row: dict) -> dict:
    """产物现在的状态（照 Muse artifact.status 的名字；我们的生成是同步的，没有“生成中”，自定）。"""
    from ..guard.safety import iso_local

    f = app.artifacts.file_info(row)
    exists = app.ws.path(row["path"]).is_file()
    out = {"artifact_id": row["artifact_id"], "title": row["title"], "kind": row["kind"], "state": "ready" if exists else "missing",
           "name": f.get("download_name") or f["name"], "size": f["size"],
           "updated_at": iso_local(app, (f.get("mtime") or 0) / 1000 or row["created_at"]),
           "editable": bool(load_spec(app, row["artifact_id"])) or bool(site_token(row["path"])) or Path(row["path"]).suffix.lower() in TEXT_EDIT_EXT}
    if f.get("site_url"):
        out["site_url"] = f["site_url"]
    return out


async def tool_status(app, ctx, a):
    row = _row(app, a.get("artifact_id") or "")
    if not row:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}
    return _status(app, row)


def _actions(app, row: dict) -> list[dict]:
    spec = load_spec(app, row["artifact_id"])
    ext = Path(row["path"]).suffix.lower()
    acts = []
    if ext in (".docx", ".pptx", ".xlsx") or (ext in (".md", ".markdown", ".html", ".htm") and not site_token(row["path"])):
        acts.append({"action": "export_pdf", "description": "另存一份 PDF（新产物，原文件不动）"})
    if spec and spec.get("tool") == "create_file":
        acts.append({"action": "rebuild", "description": "按生成时的内容重新生成（工作区里引用的图片换过之后用）"})
    return acts


async def tool_list_actions(app, ctx, a):
    row = _row(app, a.get("artifact_id") or "")
    if not row:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}
    return {"artifact_id": row["artifact_id"], "actions": _actions(app, row)}


async def export_pdf(app, row: dict, out: Path, *, include_full_letter: bool = False) -> None:
    """docx 有生成时的 Markdown 就照它出 PDF（和 create_file 的 pdf 版式一样）；其余 office 文件按预览页打印，pptx 一页一张 16:9。"""
    from .office_preview import preview_html

    src = app.ws.path(row["path"])
    ext = src.suffix.lower()
    spec = load_spec(app, row["artifact_id"]) or {}
    if ext == ".docx" and spec.get("content"):
        await print_pdf(app, pdf_html({"content": spec["content"], "title": row["title"]}), out, "A4", bool(spec.get("landscape")))
    elif ext in (".md", ".markdown"):
        await print_pdf(app, pdf_html({"content": src.read_text(errors="replace", encoding="utf-8"), "title": row["title"]}), out)
    elif ext in (".html", ".htm"):
        exporter = getattr(getattr(app, "artifacts", None), "export_bytes", None)
        if callable(exporter):
            data = exporter(row, include_full_letter=include_full_letter)
            html = data.decode("utf-8", "replace")
        else:
            html = src.read_text(errors="replace", encoding="utf-8")
        await print_pdf(app, html, out)
    elif ext == ".pptx":
        import asyncio

        html = await asyncio.to_thread(preview_html, src)
        html = html.replace("</style>", "@page{size:13.333in 7.5in;margin:0}.deck{padding:0;gap:0;background:#fff}"
                                        ".slide{max-width:none;width:13.333in;height:7.5in;box-shadow:none;break-after:page}</style>", 1)
        await print_pdf(app, html, out, footer=False, size=("13.333in", "7.5in"))
    else:
        import asyncio

        await print_pdf(app, await asyncio.to_thread(preview_html, src), out, "A4", ext == ".xlsx")
    _clean_pdf(out, row["title"])


async def tool_invoke_action(app, ctx, a):
    row = _row(app, a.get("artifact_id") or "")
    if not row:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}
    act = str(a.get("operation") or "")
    if not act and a.get("action") not in (None, "", "invoke"):  # 旧名 artifact.invoke_action 把操作放在 action 里
        act = str(a["action"])
    if act not in {x["action"] for x in _actions(app, row)}:
        return {"error": f"这个产物没有 {act or '（空）'} 这个操作；先 artifact.actions 看能做什么"}
    if act == "export_pdf":
        rel = free_rel(app, "outputs", file_name(row["title"], "pdf"))
        out = app.ws.path(rel)
        try:
            await export_pdf(app, row, out, include_full_letter=bool(a.get("include_full_letter") is True))
        except BuildError as e:
            out.unlink(missing_ok=True)
            return {"error": str(e)}
        except Exception as e:  # noqa: BLE001
            out.unlink(missing_ok=True)
            return {"error": f"导出失败：{type(e).__name__}: {str(e)[:200]}"}
        r = _publish(app, ctx, rel, title=row["title"], kind="pdf")
        await app.ws.acommit(f"artifact export pdf: {row['title']}")
        return {**_result(r), "from_artifact_id": row["artifact_id"]}
    # rebuild
    spec = load_spec(app, row["artifact_id"])
    p = app.ws.path(row["path"])
    gen = app.artifacts.generation(row["artifact_id"])
    tmp = _tmp_for(p)
    try:
        info = await build(app, spec["format"], spec, tmp)
    except BuildError as e:
        tmp.unlink(missing_ok=True)
        return {"error": str(e)}
    if why := app.artifacts.overtaken(row["artifact_id"], gen):
        tmp.unlink(missing_ok=True)
        return {"error": why}
    tmp.replace(p)
    app.artifacts.bump(row["artifact_id"])
    v = await _version(app, f"artifact rebuild: {row['title']}")
    app.bus.emit(ARTIFACTS_UPDATED, {"artifact_id": row["artifact_id"], "change": "updated"})
    refresh_cards(app, row["artifact_id"])
    r = _publish(app, ctx, row["path"])
    return {**_result(r, {"warnings": info["warnings"]} if info.get("warnings") else None), "updated": True, **v}


async def tool_cron_artifact_action(app, ctx, a):
    """cron.add_artifact_action（Muse 有同名工具，参数未取证，自定）：建一个定时任务，每次运行按 instruction 原地更新这个产物
    （先 artifact.inspect，再 artifact.edit / artifact.invoke_action），不另生成新文件。"""
    row = _row(app, a.get("artifact_id") or "")
    if not row:
        return {"error": "没有这个产物（artifact.list 查 artifact_id）"}
    inst = _slide_text(a.get("instruction")).strip()
    if not inst:
        return {"error": "缺少 instruction：每次运行要对这个产物做什么"}
    prompt = (f"[产物 {row['artifact_id']}「{row['title']}」]\n{inst}\n\n"
              f"做法：先 artifact.inspect 看现在的内容，再用 artifact.edit 原地改（artifact_id 不变）；要另存 PDF 用 artifact.export（to=pdf）。"
              f"不要另生成同名的新文件。这个产物已经删除时，告诉用户并停用这个任务。")
    title = _slide_text(a.get("title")).strip() or f"更新「{row['title']}」"
    from ..base import schedule as sch  # 和 cron.add / cron.update 同一套近似写法规整（every:1d → interval@1d）

    try:
        t = app.tasks.create(title[:120], prompt, sch.normalize(str(a.get("schedule_key") or "")))
    except ValueError as e:
        return {"error": str(e)}
    app.tasks.set_state(t["job_id"], session_id=ctx.session_id, touch=False)
    return {"job_id": t["job_id"], "title": t["title"], "schedule_key": t["schedule_key"], "artifact_id": row["artifact_id"]}
