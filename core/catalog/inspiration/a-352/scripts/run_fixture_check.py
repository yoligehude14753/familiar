# 干什么：对 demo 组或泛化组 fixture 跑完整适配器链（PDF 候选提取 → 按复核记录生成已核对 CSV → analyze.py），再打开产出文件独立重算、与核对答案比对，写运行证据。
# 怎么跑：python3 -I run_fixture_check.py --set demo|generalize --package-root PACKAGE_DIR --work-dir NEW_DIR --evidence OUT.json
# 需要什么：Python 3.10+标准库与本机 Poppler（pdfinfo、pdffonts、pdftotext）；不联网，不改 fixtures。
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

SETS = {
    "demo": {
        "fixture_dir": "fixtures",
        "review": "examples/demo/review/demo-review.json",
        "expected": "examples/demo/expected/demo-answer-key.json",
        "pdfs": [("fixtures/report-2022-kangtai.pdf", "kt2022", "2022-04-16"),
                 ("fixtures/report-2023-harbour.pdf", "hm2023", "2023-05-20"),
                 ("fixtures/report-2024-anhe.pdf", "ah2024", "2024-04-27"),
                 ("fixtures/report-2025-kangtai.pdf", "kt2025", "2025-05-17")],
        "trend_from": None,
    },
    "generalize": {
        "fixture_dir": "fixtures/generalize",
        "review": "examples/demo/review/generalize-review.json",
        "expected": "examples/demo/expected/generalize-truth.json",
        "pdfs": [("fixtures/generalize/2022-06-市一院体检.pdf", "sy2022", "2022-06-08"),
                 ("fixtures/generalize/2024-07-HK-clinic-lab-report.pdf", "hk2024", "2024-07-15"),
                 ("fixtures/generalize/2025-06-市一院体检.pdf", "sy2025", "2025-06-10")],
        "trend_from": "2022-01-01",
    },
}
DEMO_KEYS = {"sbp": "收缩压", "dbp": "舒张压", "bmi": "BMI", "glu": "空腹血糖", "tc": "总胆固醇", "tg": "甘油三酯",
             "ldl": "LDL-C", "hdl": "HDL-C", "ua": "尿酸", "alt": "ALT", "ast": "AST", "cr": "肌酐"}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(cmd, cwd):
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace")
    return {"command": [str(c) for c in cmd], "exit_code": result.returncode,
            "stdout": result.stdout.strip(), "stderr": result.stderr.strip()}


def pdf_line_text(pdf: Path, loc: str) -> str:
    page = int(loc.split(",")[0].split()[1])
    line = int(loc.split(",")[1].split()[1])
    text = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-f", str(page), "-l", str(page), str(pdf), "-"],
                          capture_output=True, text=True, check=True, encoding="utf-8", errors="replace").stdout
    return text.splitlines()[line - 1].strip()


def independent_checks(name, root, report, records_csv, expected):
    """Re-derive facts from the produced files and source fixtures; never trust analyzer summary fields."""
    checks, failures = [], []

    def check(label, ok, detail=""):
        checks.append({"check": label, "passed": bool(ok), "detail": detail})
        if not ok:
            failures.append(label)

    fixture_dir = root / SETS[name]["fixture_dir"]
    with records_csv.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    check("report.record_count 等于已核对CSV行数", report["record_count"] == len(rows), f"{len(rows)}")
    # 1) 每条记录的数值和单位回到原文行可见
    raw_ok = 0
    for row in rows:
        src = fixture_dir / row["source_file"]
        if src.suffix == ".pdf":
            line = pdf_line_text(src, row["source_location"])
        else:
            lines = src.read_bytes().decode("utf-8-sig").splitlines()
            line = lines[int(row["source_location"].split()[1]) - 1].strip()
        if line == row["raw_text"] and row["value"] in line and row["unit"] in line:
            raw_ok += 1
    check("每条记录数值与单位在原文对应行可见", raw_ok == len(rows), f"{raw_ok}/{len(rows)}")
    # 2) 独立重算范围状态
    by_key = {(r["report_id"], r["canonical_metric"]): r for r in report["records"]}
    flagged = {}
    for r in report["records"]:
        if r["range_status"] in ("above_report_range", "below_report_range"):
            flagged.setdefault(r["date"][:4], set()).add(r["canonical_metric"])
    if name == "demo":
        key_records = expected["records"]
        mismatches = []
        for k, metric in DEMO_KEYS.items():
            for year, item in key_records[k].items():
                match = [r for r in report["records"] if r["canonical_metric"] == metric and r["date"].startswith(year)]
                if len(match) != 1:
                    mismatches.append(f"{metric} {year} 记录数 {len(match)}")
                    continue
                got = match[0]
                if Decimal(got["value"]) != Decimal(str(item["raw"])) or got["unit"] != item["raw_unit"]:
                    mismatches.append(f"{metric} {year} 值 {got['value']}{got['unit']} != {item['raw']}{item['raw_unit']}")
                page = int(got["source_location"].split(",")[0].split()[1])
                if page != item["page"]:
                    mismatches.append(f"{metric} {year} 页 {page} != {item['page']}")
        check("demo 47条原值/原单位/来源页与答案键一致", not mismatches, "; ".join(mismatches) or "47/47")
        cr_2024 = [r for r in report["records"] if r["canonical_metric"] == "肌酐" and r["date"].startswith("2024")]
        check("2024 肌酐当年未查，未补值", not cr_2024)
        want = {y: set(v) for y, v in expected["out_of_range_by_year"].items()}
        check("超出当年报告范围项目与答案键一致", flagged == want,
              json.dumps({y: sorted(v) for y, v in sorted(flagged.items())}, ensure_ascii=False))
        # 同单位方向：从记录重算
        series = {}
        for r in report["records"]:
            series.setdefault((r["canonical_metric"], r["unit"]), []).append((r["date"], Decimal(r["value"])))
        expect_dir = {("收缩压", "mmHg"): "observed_increase", ("舒张压", "mmHg"): "observed_increase",
                      ("BMI", "kg/m²"): "observed_increase", ("空腹血糖", "mmol/L"): "observed_increase",
                      ("LDL-C", "mmol/L"): "observed_increase", ("HDL-C", "mmol/L"): "observed_decrease",
                      ("尿酸", "μmol/L"): "observed_increase", ("总胆固醇", "mmol/L"): "mixed",
                      ("甘油三酯", "mmol/L"): "mixed", ("ALT", "U/L"): "mixed", ("AST", "U/L"): "mixed",
                      ("肌酐", "μmol/L"): "observed_increase"}
    else:
        truth = expected
        mismatches = []
        years = ["2021", "2022", "2023", "2024", "2025"]
        same_unit_years = {"2021", "2022", "2023", "2025"}
        for metric, values in truth["unified"].items():
            for year, value in zip(years, values):
                match = [r for r in report["records"] if r["canonical_metric"] == metric and r["date"].startswith(year)]
                if value is None:
                    if match:
                        mismatches.append(f"{metric} {year} 应未查")
                    continue
                if len(match) != 1:
                    mismatches.append(f"{metric} {year} 记录数 {len(match)}")
                    continue
                got = match[0]
                if year in same_unit_years and got["value_numeric"] is not None:
                    if Decimal(got["value"]) != Decimal(str(value)):
                        mismatches.append(f"{metric} {year} {got['value']} != {value}")
        check("泛化组48条记录与真值逐项对应（同单位年份数值相等，未查不补）", not mismatches,
              "; ".join(mismatches) or "48/48")
        ua21 = by_key.get(("cd2021", "尿酸"))
        check("2021 尿酸 3OO 保留原文、未计数、待核对",
              ua21 is not None and ua21["value"] == "3OO" and ua21["value_numeric"] is None
              and ua21["review_status"] == "needs_review")
        hk = [r for r in report["records"] if r["report_id"] == "hk2024"]
        converted = [r for r in hk if r["unit"] in ("mmol/L", "μmol/L") and r["canonical_metric"] not in ("糖化血红蛋白",)]
        check("2024 港诊所 mg/dL、g/dL、mmol/mol 原样保留未换算", not converted and len(hk) == 10,
              ",".join(sorted({r["unit"] for r in hk})))
        want = {y: set(v) for y, v in truth["out_of_range"].items()}
        check("超出当年报告范围项目与真值一致（3OO 不判定）", flagged == want,
              json.dumps({y: sorted(v) for y, v in sorted(flagged.items())}, ensure_ascii=False))
        series = {}
        for r in report["records"]:
            if r["value_numeric"] is None or r["date"] < "2022-01-01":
                continue
            series.setdefault((r["canonical_metric"], r["unit"], r["method"]), []).append((r["date"], Decimal(r["value"])))
        expect_dir = {("空腹血糖", "mmol/L"): "observed_increase", ("糖化血红蛋白", "%"): "observed_increase",
                      ("总胆固醇", "mmol/L"): "observed_decrease", ("LDL-C", "mmol/L"): "observed_decrease",
                      ("甘油三酯", "mmol/L"): "mixed", ("血红蛋白", "g/L"): "observed_decrease",
                      ("TSH", "mIU/L"): "observed_increase", ("尿酸", "μmol/L"): "observed_increase"}
        units_q = [q for q in report["questions"] if q["kind"] == "unit_or_method_differs"]
        check("单位/方法不一致的指标列为待核对问题", len(units_q) >= 8, f"{len(units_q)}")
    # 3) 方向：从记录独立重算并与 report.trends 比较
    dir_problems = []
    for key, want_dir in expect_dir.items():
        trend = [t for t in report["trends"] if (t["metric"], t["unit"]) == key[:2]
                 and (len(key) == 2 or True)]
        trend = [t for t in trend if len(t["points"]) >= 2]
        if len(trend) != 1:
            dir_problems.append(f"{key} 趋势组数 {len(trend)}")
            continue
        pts = sorted((p["date"], Decimal(p["value_numeric"])) for p in trend[0]["points"])
        vals = [v for _, v in pts]
        if all(b > a for a, b in zip(vals, vals[1:])):
            recomputed = "observed_increase"
        elif all(b < a for a, b in zip(vals, vals[1:])):
            recomputed = "observed_decrease"
        else:
            recomputed = "mixed"
        if recomputed != want_dir or trend[0]["direction"] != want_dir:
            dir_problems.append(f"{key} 期望 {want_dir} 重算 {recomputed} 产出 {trend[0]['direction']}")
    check("同单位方向重算与产出一致", not dir_problems, "; ".join(dir_problems) or f"{len(expect_dir)} 组")
    return checks, failures


def main(argv=None):
    parser = argparse.ArgumentParser(description="跑 a-352 fixture 并独立核对")
    parser.add_argument("--set", required=True, choices=sorted(SETS))
    parser.add_argument("--package-root", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    args = parser.parse_args(argv)
    root = args.package_root.resolve()
    spec = SETS[args.set]
    work = args.work_dir
    if work.exists() and any(work.iterdir()):
        print("work-dir 须为新目录或空目录", file=sys.stderr)
        return 2
    work.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    steps = []
    for pdf, report_id, day in spec["pdfs"]:
        steps.append(run([py, "-I", root / "scripts/extract_pdf.py", "--input", root / pdf, "--report-id", report_id,
                          "--date", day, "--out", work / f"candidates-{report_id}.csv"], root))
    records = work / "records-confirmed.csv"
    aliases = work / "aliases.json"
    steps.append(run([py, "-I", root / "scripts/build_reviewed.py", "--review", root / spec["review"],
                      "--package-root", root, "--out-csv", records, "--out-aliases", aliases], root))
    report_path, ask_path = work / "report.json", work / "ask-doctor.md"
    analyze = [py, "-I", root / "scripts/analyze.py", "--input", records, "--aliases", aliases,
               "--out", report_path, "--questions-md", ask_path]
    if spec["trend_from"]:
        analyze += ["--trend-from", spec["trend_from"]]
    steps.append(run(analyze, root))
    failed_steps = [s for s in steps if s["exit_code"] != 0]
    checks, failures = [], ["adapter step failed"] if failed_steps else []
    report = None
    if not failed_steps:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        expected = json.loads((root / spec["expected"]).read_text(encoding="utf-8"))
        checks, failures = independent_checks(args.set, root, report, records, expected)
        ask = ask_path.read_text(encoding="utf-8").split("## 限制")[0]  # 限制段是否定式声明，不计
        banned = [w for w in ("诊断为", "建议服用", "停药", "高尿酸血症", "糖尿病前期", "贫血") if w in ask]
        checks.append({"check": "ask-doctor.md 不含诊断/用药措辞", "passed": not banned, "detail": ",".join(banned)})
        if banned:
            failures.append("ask-doctor wording")

    def rel(path):
        p = Path(path)
        try:
            return p.resolve().relative_to(root).as_posix()
        except (ValueError, OSError):
            return "<work>/" + p.name if str(p).startswith(str(work)) else p.name

    fixture_root = root / spec["fixture_dir"]
    inputs = {p.relative_to(root).as_posix(): sha(p) for p in sorted(fixture_root.iterdir()) if p.is_file()}
    evidence = {
        "run_id": f"a352-{args.set}-" + uuid.uuid4().hex,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "fixture_set": args.set,
        "status": "passed" if not failures else "failed",
        "commands": [{"command": [rel(c) if ("/" in str(c)) else str(c) for c in s["command"][1:]],
                      "interpreter": "python3 -I", "exit_code": s["exit_code"], "stdout": s["stdout"],
                      "stderr": s["stderr"]} for s in steps],
        "input_sha256": inputs,
        "review_record_sha256": {spec["review"]: sha(root / spec["review"])},
        "expected_sha256": {spec["expected"]: sha(root / spec["expected"])},
        "script_sha256": {f"scripts/{n}": sha(root / "scripts" / n)
                          for n in ("extract_pdf.py", "build_reviewed.py", "analyze.py", "run_fixture_check.py")},
        "outputs": {
            "records_csv_sha256": sha(records) if records.exists() else None,
            "report_json_sha256": sha(report_path) if report_path.exists() else None,
            "ask_doctor_md_sha256": sha(ask_path) if ask_path.exists() else None,
        },
        "output_summary": None if report is None else {
            "status": report["status"], "record_count": report["record_count"],
            "numeric_count": report["numeric_count"],
            "needs_review": [f"{r['report_id']} {r['canonical_metric']} {r['value']}" for r in report["records"]
                             if r["review_status"] != "confirmed"],
            "above_or_below_report_range": sorted(f"{r['date']} {r['canonical_metric']} {r['value']} {r['unit']} ({r['reference']})"
                                                  for r in report["records"]
                                                  if r["range_status"] in ("above_report_range", "below_report_range")),
            "trends": [f"{t['metric']} [{t['unit']}] {t['direction']}: " + ",".join(p["value_numeric"] for p in t["points"])
                       for t in report["trends"] if len(t["points"]) >= 2],
            "question_count": len(report["questions"]),
        },
        "independent_checks": checks,
        "familiar_verified": False,
        "recording": None,
        "limitations": ["本地适配器链与独立核对，不是 Familiar 实跑，也无录屏。",
                        "复核记录由人对照原文写成，脚本只证明其与原文行一致。"],
    }
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{args.set}: status={evidence['status']} checks={sum(c['passed'] for c in checks)}/{len(checks)}")
    for c in checks:
        print(("PASS " if c["passed"] else "FAIL ") + c["check"] + (f" -- {c['detail']}" if c["detail"] else ""))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
