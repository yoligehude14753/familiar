#!/usr/bin/env python3
"""编辑后重开检查：改一页正文里的一段文字并在该页备注末尾加一句，另存，再用 python-pptx 和 LibreOffice 各重开一次。
Run: "$PAM_PYTHON" edit_reopen.py --deck outputs/deck.pptx --slide 7 --find "原文字" --replace "新文字" --note "备注追加句" --out outputs/deck-edited.pptx
Needs: python-pptx（Familiar Core 虚拟环境自带）、soffice。只写 --out 和同目录的 edit-reopen.json，原稿不改。
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from pptx import Presentation


def summary(path: Path) -> dict:
    prs = Presentation(path)
    charts, texts, notes = [], [], []
    for slide in prs.slides:
        texts.append("\n".join(s.text_frame.text for s in slide.shapes if s.has_text_frame))
        notes.append(slide.notes_slide.notes_text_frame.text if slide.has_notes_slide else "")
        for s in slide.shapes:
            if s.has_chart:
                charts.append([[p for p in ser.values] for ser in s.chart.plots[0].series])
    return {"slides": len(prs.slides), "texts": texts, "notes": notes, "charts": charts}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deck", type=Path, required=True)
    ap.add_argument("--slide", type=int, required=True, help="从 1 开始的页码")
    ap.add_argument("--find", required=True)
    ap.add_argument("--replace", required=True)
    ap.add_argument("--note", required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    if a.out.resolve() == a.deck.resolve():
        print(json.dumps({"status": "error", "error": "--out 不能覆盖原稿"}, ensure_ascii=False))
        return 2
    before = summary(a.deck)
    prs = Presentation(a.deck)
    if not 1 <= a.slide <= len(prs.slides):
        print(json.dumps({"status": "error", "error": f"没有第 {a.slide} 页"}, ensure_ascii=False))
        return 2
    slide = prs.slides[a.slide - 1]
    hit = False
    for shape in slide.shapes:
        if not shape.has_text_frame:
            continue
        for p in shape.text_frame.paragraphs:
            for r in p.runs:
                if a.find in r.text:
                    r.text = r.text.replace(a.find, a.replace, 1)
                    hit = True
                    break
            if hit:
                break
        if hit:
            break
    if not hit:
        print(json.dumps({"status": "error", "error": f"第 {a.slide} 页正文里找不到「{a.find}」（须在同一段文字里）"}, ensure_ascii=False))
        return 2
    tf = slide.notes_slide.notes_text_frame
    tf.text = (tf.text.rstrip() + "\n" + a.note).strip()
    a.out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(a.out)
    reopened = summary(a.out)
    checks = {
        "edit_visible_after_reopen": a.replace in reopened["texts"][a.slide - 1] and a.find not in reopened["texts"][a.slide - 1].replace(a.replace, ""),
        "note_visible_after_reopen": a.note in reopened["notes"][a.slide - 1],
        "other_slides_unchanged": all(reopened["texts"][i] == before["texts"][i] for i in range(before["slides"]) if i != a.slide - 1),
        "slide_count_unchanged": reopened["slides"] == before["slides"],
        "chart_data_unchanged": reopened["charts"] == before["charts"],
    }
    soffice = shutil.which("soffice")
    if soffice:
        with tempfile.TemporaryDirectory(prefix="b112-reopen-") as tmp:
            src = Path(tmp) / "in" / a.out.name
            src.parent.mkdir()
            shutil.copy2(a.out, src)
            proc = subprocess.run([soffice, f"-env:UserInstallation=file://{tmp}/lo", "--headless", "--convert-to", "pptx",
                                   "--outdir", str(Path(tmp) / "lo-out"), str(src)], capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
            saved = Path(tmp) / "lo-out" / a.out.name
            lo = summary(saved) if saved.is_file() else None
            checks["libreoffice_resave_opens"] = lo is not None and proc.returncode == 0
            checks["libreoffice_keeps_edit"] = bool(lo) and a.replace in lo["texts"][a.slide - 1]
            checks["libreoffice_keeps_chart"] = bool(lo) and len(lo["charts"]) == len(before["charts"])
    else:
        checks["libreoffice_resave_opens"] = False
    ok = all(checks.values())
    record = {"status": "ok" if ok else "failed", "source": a.deck.name, "edited": a.out.name, "slide": a.slide,
              "find": a.find, "replace": a.replace, "note": a.note, "checks": checks}
    (a.out.parent / "edit-reopen.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": record["status"], **checks}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
