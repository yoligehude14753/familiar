# 文件解析器（C0 设计 §2.1 F）：pdf / docx / pptx / xlsx / md / txt / 代码 → 一条 kind=file 的观察（文件名、类型、修改时间 + 抽出的正文）。
# 依赖 pypdf、python-docx、python-pptx、openpyxl（已在 core 依赖里）。凭证目录、密码管理器、浏览器 Cookies / Login Data 一律不读（设计 §2.2），返回空列表。
# 用法：parse("/Users/me/Documents/路书.pdf") 或 parse({"path": ..., "max_chars": 8000, "tz": tz})
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from . import clip, observation, stamp, tidy

TEXT_EXT = {".md", ".markdown", ".txt", ".text", ".rst", ".org", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml", ".ini", ".log", ".tex", ".html", ".htm"}
CODE_EXT = {".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript",
            ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin", ".swift": "Swift", ".c": "C", ".h": "C",
            ".cc": "C++", ".cpp": "C++", ".hpp": "C++", ".m": "Objective-C", ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".scala": "Scala",
            ".sh": "Shell", ".zsh": "Shell", ".bash": "Shell", ".sql": "SQL", ".lua": "Lua", ".r": "R", ".dart": "Dart", ".vue": "Vue",
            ".svelte": "Svelte", ".css": "CSS", ".scss": "SCSS"}
TYPE_LABEL = {".pdf": "PDF", ".docx": "Word 文档", ".pptx": "演示文稿", ".xlsx": "表格"}
MAX_BYTES = 50 * 1024 * 1024  # 大于这个的文件只记元数据，不抽正文
PDF_PAGES = 40
XLSX_ROWS = 200  # 每个工作表最多读几行
# 硬拒绝（设计 §2.2）：名单和 Core 读文件、跑命令共用（credpaths）；另外任何一段是 .ssh / .gnupg / .aws / Keychains 的也不读（不在家目录下的拷贝）
DENY_PARTS = {".ssh", ".gnupg", ".aws", "keychains", "login keychain"}


def denied(path: Path) -> bool:
    from ...guard import credpaths

    p = path.expanduser()
    return credpaths.denied(p) or bool(DENY_PARTS & {x.lower() for x in p.parts}) or p.suffix.lower() in (".keychain", ".keychain-db")


def _pdf(p: Path) -> str:
    from pypdf import PdfReader

    r = PdfReader(str(p))
    return "\n\n".join((pg.extract_text() or "") for pg in r.pages[:PDF_PAGES])


def _docx(p: Path) -> str:
    import docx

    d = docx.Document(str(p))
    out = [para.text for para in d.paragraphs if para.text.strip()]
    for t in d.tables:
        for row in t.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                out.append(" | ".join(cells))
    return "\n".join(out)


def _pptx(p: Path) -> str:
    from pptx import Presentation

    out = []
    for i, slide in enumerate(Presentation(str(p)).slides, 1):
        texts = [sh.text_frame.text.strip() for sh in slide.shapes if getattr(sh, "has_text_frame", False) and sh.text_frame.text.strip()]
        notes = slide.notes_slide.notes_text_frame.text.strip() if slide.has_notes_slide and slide.notes_slide.notes_text_frame else ""
        if texts or notes:
            out.append(f"[第 {i} 页] " + " / ".join(texts) + (f"（备注：{notes}）" if notes else ""))
    return "\n".join(out)


def _xlsx(p: Path) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(str(p), read_only=True, data_only=True)
    out = []
    try:
        for ws in wb.worksheets:
            out.append(f"[工作表 {ws.title}]")
            for n, row in enumerate(ws.iter_rows(values_only=True)):
                if n >= XLSX_ROWS:
                    out.append("…")
                    break
                cells = ["" if v is None else str(v) for v in row]
                if any(c.strip() for c in cells):
                    out.append(" | ".join(cells).rstrip(" |"))
    finally:
        wb.close()
    return "\n".join(out)


def _text(p: Path, limit: int) -> str:
    with p.open("rb") as f:
        raw = f.read(limit * 4)
    if b"\0" in raw[:4096]:
        return ""  # 二进制
    s = raw.decode("utf-8", errors="replace")
    if p.suffix.lower() in (".html", ".htm"):
        from . import html_to_text

        s = html_to_text(s)
    return s


def extract(p: Path, limit: int) -> tuple[str, str]:
    """(类型说明, 正文)。认不出的类型正文为空。"""
    ext = p.suffix.lower()
    if ext == ".pdf":
        return TYPE_LABEL[ext], _pdf(p)
    if ext == ".docx":
        return TYPE_LABEL[ext], _docx(p)
    if ext == ".pptx":
        return TYPE_LABEL[ext], _pptx(p)
    if ext == ".xlsx":
        return TYPE_LABEL[ext], _xlsx(p)
    if ext in CODE_EXT:
        return f"{CODE_EXT[ext]} 代码", _text(p, limit)
    if ext in TEXT_EXT:
        return ("Markdown" if ext in (".md", ".markdown") else "文本"), _text(p, limit)
    return (ext[1:].upper() + " 文件") if ext else "文件", ""


def parse(raw: Any, *, max_chars: int = 12000, tz=None, root: str | None = None) -> list[dict]:
    """一个文件 → 0 或 1 条观察。raw：路径字符串 / Path / {"path", "max_chars"?, "tz"?}。读不了（不存在、被拒、损坏）返回空列表。"""
    if isinstance(raw, dict):
        max_chars = int(raw.get("max_chars") or max_chars)
        tz = raw.get("tz") or tz
        raw = raw.get("path")
    p = Path(str(raw or "")).expanduser()
    if not raw or denied(p) or not p.is_file():
        return []
    st = p.stat()
    label, body, note = TYPE_LABEL.get(p.suffix.lower(), ""), "", ""
    if st.st_size <= MAX_BYTES:
        try:
            label, body = extract(p, max_chars)
        except Exception as e:  # noqa: BLE001  损坏的文件只记元数据
            note = f"（正文读不出：{type(e).__name__}）"
    else:
        note = "（文件太大，只记元数据）"
    shown = p.as_posix()
    if root:
        try:
            shown = p.relative_to(Path(root).expanduser()).as_posix()
        except ValueError:
            pass
    size = f"{st.st_size / 1024 / 1024:.1f} MB" if st.st_size >= 1024 * 1024 else f"{max(1, st.st_size // 1024)} KB"
    head = f"文件「{p.name}」（{label or '文件'}，{size}，修改于 {stamp(st.st_mtime, tz)}）\n路径：{shown}{note}"
    body = tidy(body)
    text = head + (f"\n\n{clip(body, max_chars)}" if body else "")
    digest = hashlib.sha1(f"{st.st_size}:{int(st.st_mtime)}".encode()).hexdigest()[:12]
    ents = [{"type": "file", "value": p.as_posix()}, {"type": "project", "value": p.parent.name} if p.parent.name not in ("", os.sep) else {}]
    return [observation("file", text, st.st_mtime, ents, raw_ref=p.resolve().as_uri(), dedup_key=f"file:{p.as_posix()}:{digest}", max_chars=max_chars + 600)]
