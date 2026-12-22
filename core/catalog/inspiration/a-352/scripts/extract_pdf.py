# 干什么：对用户显式指定的单个PDF提取可读文本行，产出待人工确认CSV候选。
# 怎么跑：python3 -I extract_pdf.py --input REPORT.pdf --report-id ID --date YYYY-MM-DD --out CANDIDATES.csv
# 需要什么：Python 3.10+标准库和Poppler的pdfinfo、pdffonts、pdftotext；扫描件需另行OCR并人工核对。
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

FIELDS = (
    "report_id", "date", "metric", "value", "unit", "reference", "reference_unit",
    "method", "source_file", "source_location", "raw_text", "review_status",
)
# Candidate only: visibly separated columns, not a medical report parser.
# Accepted shapes: metric/value/unit/reference, optionally with one printed flag
# column right after value or after reference (H, L, ↑, ↓, 偏高, 偏低).
CELL_SPLIT = re.compile(r"\s{2,}")
FLAGS = {"H", "L", "HH", "LL", "↑", "↓", "偏高", "偏低", "*"}
HEADERS = {"test", "项目", "项目名称", "指标", "检验项目"}
PAGES = re.compile(r"^Pages:\s+(\d+)\s*$", re.MULTILINE)


class ExtractionError(ValueError):
    pass


def split_cells(line: str):
    """Return (metric, value, unit, reference, flag) for a plain separated row, else None."""
    cells = CELL_SPLIT.split(line.strip())
    flag = ""
    if len(cells) == 5 and cells[2] in FLAGS:
        flag = cells.pop(2)
    elif len(cells) == 5 and cells[4] in FLAGS:
        flag = cells.pop(4)
    if len(cells) != 4 or any(not cell for cell in cells):
        return None
    if cells[2] in FLAGS:
        return None
    return cells[0], cells[1], cells[2], cells[3], flag


def candidate_rows(page_text: str, *, report_id: str, report_date: str, filename: str, page: int):
    rows = []
    for line_no, line in enumerate(page_text.splitlines(), start=1):
        parts = split_cells(line)
        if parts is None:
            continue
        metric, value, unit, reference, _flag = parts
        if metric.lower() in HEADERS:
            continue
        rows.append({
            "report_id": report_id,
            "date": report_date,
            "metric": metric,
            "value": value,
            "unit": unit,
            "reference": reference,
            "reference_unit": "",
            "method": "",
            "source_file": filename,
            "source_location": f"page {page}, line {line_no}",
            "raw_text": line.strip(),
            "review_status": "needs_review",
        })
    return rows


def run(command):
    result = subprocess.run(command, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace")
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise ExtractionError(f"{Path(command[0]).name} failed: {detail or 'no details'}")
    return result.stdout


def extract(pdf: Path, report_id: str, report_date: str):
    pdfinfo, pdffonts, pdftotext = (shutil.which(name) for name in ("pdfinfo", "pdffonts", "pdftotext"))
    if not all((pdfinfo, pdffonts, pdftotext)):
        raise ExtractionError("Poppler pdfinfo, pdffonts, and pdftotext are required")
    info = run([pdfinfo, str(pdf)])
    match = PAGES.search(info)
    if not match:
        raise ExtractionError("could not read page count from pdfinfo")
    page_count = int(match.group(1))
    if page_count < 1:
        raise ExtractionError("PDF has no pages")
    fonts = run([pdffonts, str(pdf)])
    if not any(line.strip() for line in fonts.splitlines()[2:]):
        raise ExtractionError("PDF has no discoverable text fonts; scanned/raster input needs separate OCR and human review")
    all_text = []
    candidates = []
    for page in range(1, page_count + 1):
        text = run([pdftotext, "-layout", "-enc", "UTF-8", "-f", str(page), "-l", str(page), str(pdf), "-"])
        all_text.append({"page": page, "text": text})
        candidates.extend(candidate_rows(text, report_id=report_id, report_date=report_date,
                                         filename=pdf.name, page=page))
    if not any(item["text"].strip() for item in all_text):
        raise ExtractionError("PDF has no extractable text layer; do not treat it as an empty report")
    return {"pages": page_count, "fonts": fonts, "page_text": all_text, "candidates": candidates}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Extract PDF text into unreviewed CSV candidates")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--report-id", required=True, help="user-assigned unique report identifier")
    parser.add_argument("--date", required=True, help="user-confirmed YYYY-MM-DD examination date")
    parser.add_argument("--out", required=True, type=Path, help="new UTF-8 CSV output, written exclusively")
    parser.add_argument("--pages-json", type=Path, help="optional full extracted text; may contain sensitive data")
    args = parser.parse_args(argv)
    try:
        pdf = args.input.resolve(strict=True)
        if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
            raise ExtractionError("input must be one existing PDF file")
        if not args.report_id.strip():
            raise ExtractionError("report-id cannot be empty")
        if date.fromisoformat(args.date).isoformat() != args.date:
            raise ExtractionError("date must be YYYY-MM-DD confirmed by the user")
        targets = [args.out.resolve()] + ([args.pages_json.resolve()] if args.pages_json else [])
        if pdf in targets or len(set(targets)) != len(targets):
            raise ExtractionError("outputs must be distinct new paths and cannot overwrite input")
        if any(path.exists() for path in targets):
            raise ExtractionError("output already exists; choose a new path")
        result = extract(pdf, args.report_id.strip(), args.date)
        with args.out.open("x", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(result["candidates"])
        if args.pages_json:
            payload = {"source_file": pdf.name, "page_count": result["pages"],
                       "fonts_inventory": result["fonts"], "pages": result["page_text"],
                       "review_status": "needs_review", "ocr_performed": False}
            with args.pages_json.open("x", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
        print(f"pages={result['pages']} candidate_rows={len(result['candidates'])} review_status=needs_review")
        print("Extracted text is not verified; compare every row and page against the visible source before analysis.")
        return 0
    except (OSError, ValueError, ExtractionError, subprocess.SubprocessError) as exc:
        print(f"PDF extraction error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
