# 干什么：按人工复核记录（review JSON）把 PDF 候选行、拍照转文字 txt 和 App 导出 CSV 整理成 analyze.py 可读的已核对 CSV 与别名文件。
# 怎么跑：python3 -I build_reviewed.py --review REVIEW.json --package-root PACKAGE_DIR --out-csv RECORDS.csv --out-aliases ALIASES.json
# 需要什么：Python 3.10+标准库；PDF 来源另需本机 Poppler（经 extract_pdf.py 调用）。复核记录必须由人逐行对照原文写成，本脚本只核对其与原文一致，不替人判断。
from __future__ import annotations

import argparse
import csv
import io
import json
import runpy
import sys
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
FIELDS = (
    "report_id", "date", "metric", "value", "unit", "reference", "reference_unit",
    "method", "source_file", "source_location", "raw_text", "review_status",
)


class ReviewError(ValueError):
    pass


def safe_source(root: Path, rel: str) -> Path:
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts:
        raise ReviewError(f"来源路径须为包内相对路径: {rel}")
    path = (root / pure).resolve(strict=True)
    if root.resolve() not in path.parents:
        raise ReviewError(f"来源越界: {rel}")
    return path


def pdf_lines(path: Path):
    """Return {"page P, line L": raw_line} using the same extraction path as extract_pdf.py."""
    extractor = runpy.run_path(str(HERE / "extract_pdf.py"))
    result = extractor["extract"](path, "review", "2000-01-01")
    lines = {}
    for page in result["page_text"]:
        for line_no, line in enumerate(page["text"].splitlines(), start=1):
            lines[f"page {page['page']}, line {line_no}"] = line.strip()
    candidates = {row["source_location"]: row for row in result["candidates"]}
    return lines, candidates


def text_lines(path: Path):
    text = path.read_bytes().decode("utf-8-sig")
    return {f"line {no}": line.strip() for no, line in enumerate(text.splitlines(), start=1)}, {}


def build(review: dict, root: Path):
    method_default = review.get("method_default", "").strip()
    rows, seen_sources = [], set()
    for report in review["reports"]:
        source = safe_source(root, report["source"])
        kind = report["kind"]
        if kind == "pdf":
            lines, candidates = pdf_lines(source)
        elif kind in ("txt", "csv"):
            lines, candidates = text_lines(source)
        else:
            raise ReviewError(f"未知来源类型: {kind}")
        seen_sources.add(report["source"])
        for item in report["keep"]:
            loc = item["loc"]
            if loc not in lines:
                raise ReviewError(f"{report['source']} 找不到 {loc}")
            raw = lines[loc]
            base = dict(candidates.get(loc, {}))
            if kind == "pdf" and not base and not item.get("manual"):
                raise ReviewError(f"{report['source']} {loc} 不是提取候选行，需标 manual 并逐项填写")
            row = {
                "report_id": item.get("report_id", report["report_id"]),
                "date": report["date"],
                "metric": item.get("metric", base.get("metric", "")),
                "value": item.get("value", base.get("value", "")),
                "unit": item.get("unit", base.get("unit", "")),
                "reference": item.get("reference", base.get("reference", "")),
                "reference_unit": item.get("reference_unit", item.get("unit", base.get("unit", ""))),
                "method": item.get("method", report.get("method", method_default)),
                "source_file": source.name,
                "source_location": loc,
                "raw_text": raw,
                "review_status": item.get("review_status", "confirmed"),
            }
            for key in ("metric", "value", "unit", "reference"):
                if not row[key]:
                    raise ReviewError(f"{report['source']} {loc} 缺少 {key}")
            # 复核记录里的数值、单位必须原样出现在原文行，防止抄错或擅自修正。
            for key in ("value", "unit"):
                if row[key] not in raw:
                    raise ReviewError(f"{report['source']} {loc} 的 {key}={row[key]!r} 不在原文行中")
            if item.get("reference_in_raw", True) and row["reference"] not in raw:
                raise ReviewError(f"{report['source']} {loc} 的参考范围不在原文行中")
            rows.append(row)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description="按人工复核记录生成已核对体检 CSV")
    parser.add_argument("--review", required=True, type=Path)
    parser.add_argument("--package-root", required=True, type=Path, help="复核记录中来源路径的根目录")
    parser.add_argument("--out-csv", required=True, type=Path)
    parser.add_argument("--out-aliases", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        review = json.loads(args.review.read_text(encoding="utf-8"))
        rows = build(review, args.package_root)
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        args.out_csv.parent.mkdir(parents=True, exist_ok=True)
        args.out_csv.write_text(buffer.getvalue(), encoding="utf-8")
        aliases = {"basis": review["alias_basis"], "aliases": review["aliases"]}
        args.out_aliases.write_text(json.dumps(aliases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        statuses = {}
        for row in rows:
            statuses[row["review_status"]] = statuses.get(row["review_status"], 0) + 1
        print(f"rows={len(rows)} " + " ".join(f"{k}={v}" for k, v in sorted(statuses.items())))
        return 0
    except (OSError, ValueError, KeyError, ReviewError) as exc:
        print(f"review error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
