# file.read 读到 PDF：先抽文本层（pdftotext -layout，本机没有就用 pypdf），按行分页把正文整段给模型；
# 抽不出文本（扫描件 / 没有文本层 / 加密 / 坏了）返回 source="pdf_scan"，由调用方退回 outline 的结构摘要并说明「只能给结构」。
# （6F V2-M11 报销制度：fact:600 / fact:150 / 2 间夜 都在 PDF 里，模型 file.read 只拿到摘录，判据侧记 evidence_gap:preview_truncated。）
# 用法：await pdfread.read_pdf(p, offset, limit) -> {"source": "pdf_text", "extractor": "pdftotext", "chars": n, "content": ..., "total_lines": n, "next_offset": ...}
#      分页复用 textread.read_lines：同样的字节上限、同样的「只给整行」和续读说明（offset/limit/total_lines/next_offset/truncated 一套字段和读文本一致）。
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from . import textread

PDF_LINE_LIMIT = 200  # PDF 默认一次给 200 行（正文一页十几行，200 行差不多十来页；要更多用 offset 接着读）
MIN_TEXT_CHARS = 20  # 抽出来不到这么多字的不算有文本层（扫描件常常只剩页码 / 页眉几个字），按扫描件处理
EXTRACT_TIMEOUT = 60.0  # 抽一次文本最多等这么久（大 PDF 慢，但不能一直挂着）
EXTRACT_CAP = 8 << 20  # pdftotext 的 stdout 最多留这么多字节（subproc.run 默认 256KB，几页表格就超了）
_CACHE_MAX = 8  # 抽出来的正文按 mtime/size 缓存几份：模型连着翻页不用每次重抽
_cache: dict[tuple[str, int, int], tuple[str | None, str]] = {}


def _normalize(text: str) -> str:
    """留版式的正文再收一下：行尾空白去掉，连续空行并成一行，首尾空行去掉。PDF 分页处常留一串空行，白占分页额度。"""
    out: list[str] = []
    blank = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line:
            if out and not blank:
                out.append("")
            blank = True
            continue
        blank = False
        out.append(line)
    while out and not out[-1]:
        out.pop()
    return "\n".join(out)


def _key(p: Path) -> tuple[str, int, int]:
    st = p.stat()
    return str(p), st.st_mtime_ns, st.st_size


def _remember(key: tuple[str, int, int], text: str | None, how: str) -> None:
    if len(_cache) >= _CACHE_MAX:
        _cache.pop(next(iter(_cache)))
    _cache[key] = (text, how)


async def _via_pdftotext(p: Path) -> str | None:
    """poppler 的 pdftotext -layout（连表格列位置一起留着）；本机没装就当没有这一路。"""
    from ..guard import subproc  # 延迟导入：pam.base 被 pam.guard.subproc 依赖，模块级导入会成环

    exe = shutil.which("pdftotext")
    if not exe:
        return None
    try:
        code, out, _err, _ = await subproc.run([exe, "-layout", "-enc", "UTF-8", "-q", str(p), "-"], EXTRACT_TIMEOUT,
                                              stderr=asyncio.subprocess.DEVNULL, output_cap=EXTRACT_CAP)
    except (asyncio.TimeoutError, TimeoutError, OSError):  # 超时 / 起不来：交给 pypdf 那一路
        return None
    if code != 0:  # 加密、坏了：也交给 pypdf
        return None
    return out.decode("utf-8", "replace")


def _via_pypdf(p: Path) -> str | None:
    """纯 Python 那一路（core 依赖里已有 pypdf）：逐页 extract_text，抽不出字形的页给空串。
    同步跑、不套 asyncio.to_thread：和 read_local 里 outline() 读 PDF 一样直接在事件循环里抽（to_thread 的处数有闸门）；
    pdftotext 那一路在的时候它只兜底，几页的 PDF 是几十毫秒级。"""
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        r = PdfReader(str(p))
        return "\n".join((pg.extract_text() or "") for pg in r.pages)
    except (PyPdfError, OSError, ValueError, EOFError, NotImplementedError):  # 无法解析或解密时返回结构摘要
        return None


async def extract(p: Path) -> tuple[str | None, str]:
    """PDF -> (正文, 抽法)；没有文本层返回 (None, "")。按 mtime/size 缓存，翻页不重抽。"""
    key = _key(p)
    if (hit := _cache.get(key)) is not None:
        return hit
    how = "pdftotext"
    raw = await _via_pdftotext(p)
    if raw is None:
        how = "pypdf"
        raw = _via_pypdf(p)
    text = _normalize(raw or "")
    if len(text) < MIN_TEXT_CHARS and how == "pdftotext":  # 版式那一路抽不出字时再问 pypdf（有些 PDF 的字形只有它能解）
        alt = _normalize(_via_pypdf(p) or "")
        if len(alt) > len(text):
            text, how = alt, "pypdf"
    if len(text) < MIN_TEXT_CHARS:  # 扫描件：整份只有页码 / 页眉几个字
        _remember(key, None, "")
        return None, ""
    _remember(key, text, how)
    return text, how


async def read_pdf(p: Path, offset: int = 1, limit: int | None = PDF_LINE_LIMIT) -> dict:
    """读 PDF：有文本层就给正文分页（source="pdf_text"）；没有就给 source="pdf_scan"，调用方退回结构摘要。"""
    text, how = await extract(p)
    if text is None:
        return {"source": "pdf_scan", "chars": 0, "truncated": False, "next_offset": None,
                "note": "这是扫描件：PDF 里没有文本层，只能给结构（页数和每页开头的摘录），正文读不到。要正文得先 OCR 一遍。"}
    got = textread.read_lines(text, offset, limit or PDF_LINE_LIMIT)
    return {"source": "pdf_text", "extractor": how, "chars": len(text), **got,
            "truncated": bool(got.get("truncated")), "next_offset": got.get("next_offset")}
