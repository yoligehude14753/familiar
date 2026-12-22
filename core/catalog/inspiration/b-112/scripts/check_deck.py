#!/usr/bin/env python3
"""逐页视觉检查：LibreOffice 把 PPTX 转 PDF，pdftoppm 出每页 PNG，再逐页量空白页、贴边裁切和文本框溢出。
Run: "$PAM_PYTHON" check_deck.py --deck outputs/deck.pptx --out outputs/pages
Needs: soffice、pdftoppm、python-pptx、Pillow（Familiar Core 虚拟环境自带后两者）。
输出 pages/page-NN.png 和 pages/visual-check.json；有任何一页不合格时 status=problems，退出码 1。
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageStat
from pptx import Presentation
from pptx.util import Emu

DPI = 60          # 16:9 页面出 800×450 左右，够看清版式
EDGE = 0.012      # 页面四边这一圈不该有内容（贴边多半是被裁）
MIN_INK = 0.004   # 非背景像素占比低于它算空白页


def est_lines(text: str, width_emu: int, size_pt: float) -> int:
    # 中文按 1 个字号宽、ASCII 按 0.55 个字号宽估算每行能放多少，换行后合计行数
    per_line = max(1.0, Emu(width_emu).pt / size_pt)
    lines = 0
    for para in text.split("\n"):
        units = sum(1.0 if ord(c) > 0x2E7F else 0.55 for c in para)
        lines += max(1, int(-(-units // per_line)))
    return lines


def text_overflow(deck: Path) -> dict[int, list[str]]:
    found: dict[int, list[str]] = {}
    for i, slide in enumerate(Presentation(deck).slides, 1):
        for shape in slide.shapes:
            if not shape.has_text_frame or not shape.text_frame.text.strip():
                continue
            size = max((r.font.size.pt for p in shape.text_frame.paragraphs for r in p.runs if r.font.size), default=18.0)
            need = est_lines(shape.text_frame.text, shape.width, size) * size * 1.2
            if need > Emu(shape.height).pt * 1.05 or shape.top + shape.height > Presentation(deck).slide_height:
                found.setdefault(i, []).append(f"文本框「{shape.text_frame.text[:12]}…」约需 {need:.0f}pt，框高 {Emu(shape.height).pt:.0f}pt")
    return found


def render(deck: Path, out: Path) -> list[Path]:
    soffice, pdftoppm = shutil.which("soffice"), shutil.which("pdftoppm")
    if not soffice or not pdftoppm:
        raise SystemExit(json.dumps({"status": "error", "error": "缺 soffice 或 pdftoppm"}, ensure_ascii=False))
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("page-*.png"):
        old.unlink()
    with tempfile.TemporaryDirectory(prefix="b112-check-") as tmp:
        subprocess.run([soffice, f"-env:UserInstallation=file://{tmp}/lo", "--headless", "--convert-to", "pdf", "--outdir", tmp, str(deck)],
                       capture_output=True, text=True, timeout=180, check=True, encoding="utf-8", errors="replace")
        pdf = Path(tmp) / (deck.stem + ".pdf")
        subprocess.run([pdftoppm, "-r", str(DPI), "-png", str(pdf), str(out / "page")], check=True, timeout=120)
    pages = sorted(out.glob("page-*.png"), key=lambda p: int(re.search(r"(\d+)\.png$", p.name).group(1)))
    for n, p in enumerate(pages, 1):  # pdftoppm 按总页数补零，统一成两位
        p.rename(out / f"page-{n:02d}.png")
    return sorted(out.glob("page-*.png"))


def page_metrics(png: Path) -> dict:
    img = Image.open(png).convert("L")
    w, h = img.size
    bg = Image.new("L", img.size, 255)
    diff = ImageChops.difference(img, bg).point(lambda v: 255 if v > 40 else 0)
    ink = ImageStat.Stat(diff).mean[0] / 255
    ew, eh = max(1, int(w * EDGE)), max(1, int(h * EDGE))
    edges = [diff.crop(b) for b in ((0, 0, w, eh), (0, h - eh, w, h), (0, 0, ew, h), (w - ew, 0, w, h))]
    edge_ink = max(ImageStat.Stat(e).mean[0] / 255 for e in edges)
    return {"size": [w, h], "ink_ratio": round(ink, 4), "edge_ink": round(edge_ink, 4)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deck", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    slides = len(Presentation(a.deck).slides)
    pages = render(a.deck, a.out)
    overflow = text_overflow(a.deck)
    rows = []
    for n, png in enumerate(pages, 1):
        m = page_metrics(png)
        problems = []
        if m["ink_ratio"] < MIN_INK:
            problems.append("空白页")
        if m["edge_ink"] > 0.02:
            problems.append("内容贴到页面边缘，可能被裁切")
        problems += overflow.get(n, [])
        rows.append({"page": n, "png": png.name, **m, "problems": problems})
    ok = len(pages) == slides and not any(r["problems"] for r in rows)
    report = {"status": "ok" if ok else "problems", "deck": a.deck.name, "slides": slides, "rendered_pages": len(pages), "pages": rows}
    (a.out / "visual-check.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("status", "slides", "rendered_pages")} |
                     {"problem_pages": [r["page"] for r in rows if r["problems"]]}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
