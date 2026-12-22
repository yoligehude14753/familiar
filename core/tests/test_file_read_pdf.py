# file.read 读 PDF：先抽文本层给正文并按 offset/limit 分页（source="pdf_text" + chars），抽不出文本的扫描件退回 outline 结构摘要并说明
# 「这是扫描件、没有文本层」（source="pdf_scan"），非 PDF 的读法一个字都不变。（6F V2-M11 报销制度只拿到摘录 -> evidence_gap:preview_truncated）
# 用法：cd core && uv run pytest tests/test_file_read_pdf.py
from __future__ import annotations

from pathlib import Path

from pam.base import pdfread
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext

import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "core" / "catalog" / "inspiration" / "a-352" / "fixtures" / "report-2025-kangtai.pdf"


def _read(app, **a):
    t = app.tools.get("file.read", a)
    return t.handler(app, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


def _copy(app, src: Path, rel: str) -> str:
    dest = app.ws.path(rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(src.read_bytes())
    return rel


def _blank_pdf(app, rel: str) -> str:
    """扫描件：有页、没有文本层（只有图，抽不出字）。"""
    from pypdf import PdfWriter


    w = PdfWriter()
    w.add_blank_page(width=595, height=842)
    w.add_blank_page(width=595, height=842)
    dest = app.ws.path(rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as f:
        w.write(f)
    return rel


async def test_pdf_gives_body_text_not_excerpt(app):
    rel = _copy(app, FIXTURE, "uploads/2026-12-11/体检报告.pdf")
    r = await _read(app, path=rel)
    assert "error" not in r, r
    assert r["source"] == "pdf_text" and r["chars"] > 500
    assert r["extractor"] in ("pdftotext", "pypdf")
    assert "康泰健康体检中心" in r["content"] and "总胆固醇" in r["content"]  # 正文里的关键字真给到了
    assert r["chars"] >= len(r["content"]) and r["total_lines"] >= 20
    assert r["lines"].endswith(f"/{r['total_lines']}") and r["truncated"] is False and r["next_offset"] is None


async def test_pdf_uppercase_suffix_also_reads_text(app):
    rel = _copy(app, FIXTURE, "uploads/2026-12-11/制度.PDF")
    r = await _read(app, path=rel)
    assert r["source"] == "pdf_text" and "康泰健康体检中心" in r["content"]


async def test_pdf_reads_without_pdftotext_via_pypdf(app, monkeypatch):
    rel = _copy(app, FIXTURE, "uploads/2026-12-11/无-pdftotext.pdf")  # 本机没装 poppler 的那一路
    monkeypatch.setattr(pdfread.shutil, "which", lambda name: None)
    r = await _read(app, path=rel)
    assert r["source"] == "pdf_text" and r["extractor"] == "pypdf" and r["chars"] > 500
    assert "康泰健康体检中心" in r["content"]


async def test_pdf_pages_by_offset_without_overlap(app):
    rel = _copy(app, FIXTURE, "uploads/2026-12-11/体检报告.pdf")
    total = (await _read(app, path=rel))["total_lines"]
    one = await _read(app, path=rel, offset=1, limit=5)
    assert one["first"] == 1 and one["last"] == 5 and one["total_lines"] == total
    assert one["truncated"] is True and one["next_offset"] == 6
    assert "offset=6" in one["note"] and f"后面还有 {total - 5} 行" in one["note"]
    two = await _read(app, path=rel, offset=one["next_offset"], limit=5)
    assert two["first"] == 6 and two["last"] == 10 and two["next_offset"] == 11
    a, b = one["content"].splitlines(), two["content"].splitlines()
    assert not set(x for x in a if x.strip()) & set(x for x in b if x.strip())  # 连续两页不重叠（空行不算）
    assert (one["last"] - one["first"] + 1, two["last"] - two["first"] + 1) == (5, 5)  # 每页正好 5 行


async def test_pdf_default_page_is_200_lines(app, monkeypatch):
    rows = "\n".join(f"第 {i} 行：报销上限 600 元" for i in range(1, 401))

    async def fake_extract(p):
        return rows, "pdftotext"

    monkeypatch.setattr(pdfread, "extract", fake_extract)
    got = await pdfread.read_pdf(Path("big.pdf"))
    assert got["lines"] == "1-200/400" and got["total_lines"] == 400 and got["next_offset"] == 201 and got["truncated"] is True
    assert got["content"].splitlines()[0] == "第 1 行：报销上限 600 元" and len(got["content"].splitlines()) == 200


async def test_scanned_pdf_falls_back_to_outline_with_note(app):
    rel = _blank_pdf(app, "uploads/2026-12-11/扫描件.pdf")
    r = await _read(app, path=rel)
    assert "error" not in r, r
    assert r["source"] == "pdf_scan" and r["chars"] == 0
    assert "content" not in r  # 没有正文，别让模型以为读到了
    assert "扫描件" in r["note"] and "没有文本层" in r["note"] and "只能给结构" in r["note"]
    assert r["pages"] == 2 and r["pages_total"] == 2  # 退回的是 outline 的结构摘要


async def test_non_pdf_read_is_unchanged(app):
    app.ws.path("uploads/2026-12-11").mkdir(parents=True)
    app.ws.path("uploads/2026-12-11/说明.md").write_text("# 说明\n只有两行\n")
    md = await _read(app, path="uploads/2026-12-11/说明.md")
    assert "source" not in md and "extractor" not in md and "chars" not in md
    assert md["content"] == "# 说明\n只有两行" and md["lines"] == "1-2/2" and "truncated" not in md
    txt = await _read(app, path="uploads/2026-12-11/说明.md", offset=2, limit=1)
    assert txt["content"] == "只有两行" and txt["next_offset"] is None and "truncated" not in txt
