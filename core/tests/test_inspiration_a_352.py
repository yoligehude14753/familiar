"""Boundary tests for a-352's normalized CSV adapter.

Rows are temporary test inputs only, never demo fixtures or health evidence.
"""
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from inspiration_state import assert_state_consistent
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

PACKAGE = Path(__file__).resolve().parents[1] / "catalog" / "inspiration" / "a-352"
SCRIPT = PACKAGE / "scripts" / "analyze.py"
FIELDS = [
    "report_id", "date", "metric", "value", "unit", "reference", "reference_unit",
    "method", "source_file", "source_location", "raw_text", "review_status",
]


def row(report_id, day, value, *, unit="mmol/L", method="fasting", review="confirmed", metric="Glucose"):
    return {
        "report_id": report_id, "date": day, "metric": metric, "value": value, "unit": unit,
        "reference": "3.9-6.1", "reference_unit": "mmol/L", "method": method,
        "source_file": f"report-{report_id}.pdf", "source_location": "page 2",
        "raw_text": f"{metric}: {value} {unit}", "review_status": review,
    }


class CheckupTrendAdapterTests(unittest.TestCase):
    def run_cli(self, rows, *extra_args):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            input_path = root / "input.csv"
            output_path = root / "report.json"
            with input_path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(rows)
            result = subprocess.run(
                [sys.executable, "-I", str(SCRIPT), "--input", str(input_path), "--out", str(output_path), *map(str, extra_args)],
                capture_output=True, text=True, check=False,
            )
            report = json.loads(output_path.read_text()) if output_path.exists() else None
            return result, report

    def test_two_confirmed_same_unit_method_rows_are_cited_and_directional(self):
        result, report = self.run_cli([
            row("r1", "2024-01-10", "5.2"),
            row("r2", "2025-01-10", "6.4"),
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["record_count"], 2)
        self.assertEqual(report["trends"][0]["direction"], "observed_increase")
        self.assertEqual(report["records"][1]["range_status"], "above_report_range")
        self.assertEqual(report["questions"][0]["source_location"], "page 2")
        self.assertFalse(report["familiar_verified"])
        self.assertEqual(report["publish_state"], "package_ready")

    def test_ambiguous_ocr_is_never_repaired_or_counted(self):
        result, report = self.run_cli([
            row("r1", "2024-01-10", "5.2"),
            row("r2", "2025-01-10", "3OO", review="needs_review"),
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(report["records"][1]["value_numeric"])
        self.assertEqual(report["numeric_count"], 1)
        self.assertEqual(report["trends"][0]["direction"], "insufficient_points")
        self.assertEqual(report["questions"][0]["kind"], "confirm_source")

    def test_different_units_and_missing_method_do_not_form_a_trend(self):
        result, report = self.run_cli([
            row("r1", "2024-01-10", "5.2", method=""),
            row("r2", "2025-01-10", "5.7", method=""),
            row("r3", "2025-06-10", "5.8", unit="mg/dL", method=""),
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(report["trends"]), 2)
        by_unit = {item["unit"]: item["direction"] for item in report["trends"]}
        self.assertEqual(by_unit["mmol/L"], "method_unconfirmed")
        self.assertEqual(by_unit["mg/dL"], "insufficient_points")
        self.assertEqual(report["status"], "needs_review")

    def test_pdf_text_line_candidates_preserve_raw_value_and_require_review(self):
        import runpy
        extractor = runpy.run_path(str(PACKAGE / "scripts" / "extract_pdf.py"))
        candidates = extractor["candidate_rows"](
            "Panel heading\nGlucose      3OO   mmol/L    3.9 - 6.1\n项目      结果   单位    参考范围\n",
            report_id="user-chosen", report_date="2025-01-10", filename="provided.pdf", page=3,
        )
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["value"], "3OO")
        self.assertEqual(candidate["reference"], "3.9 - 6.1")
        self.assertEqual(candidate["reference_unit"], "")
        self.assertEqual(candidate["method"], "")
        self.assertEqual(candidate["source_location"], "page 3, line 2")
        self.assertEqual(candidate["review_status"], "needs_review")

    def test_same_day_repeat_is_not_assigned_an_order(self):
        result, report = self.run_cli([
            row("r1", "2025-01-10", "5.2"),
            row("r2", "2025-01-10", "5.8"),
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["trends"][0]["direction"], "same_day_order_unconfirmed")
        self.assertEqual(report["status"], "needs_review")

    def test_duplicate_metric_in_one_report_fails_without_report(self):
        duplicate = row("r1", "2025-01-10", "5.2")
        result, report = self.run_cli([duplicate, duplicate])
        self.assertEqual(result.returncode, 2)
        self.assertIn("重复", result.stderr)
        self.assertIsNone(report)

    def test_unknown_reference_is_not_flagged_as_normal_or_abnormal(self):
        item = row("r1", "2025-01-10", "5.2")
        item["reference"] = "about normal"
        result, report = self.run_cli([item])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["records"][0]["range_status"], "undetermined")
        self.assertEqual(report["status"], "needs_review")
        self.assertEqual(report["questions"][0]["kind"], "confirm_reference")

    def test_range_endpoints_use_report_inclusivity(self):
        for reference, value, expected in [
            ("<6.1", "6.1", "above_report_range"),
            ("≤6.1", "6.1", "within_report_range"),
            (">3.9", "3.9", "below_report_range"),
            ("≥3.9", "3.9", "within_report_range"),
            ("3.9-6.1", "3.9", "within_report_range"),
            ("3.9-6.1", "6.1", "within_report_range"),
        ]:
            with self.subTest(reference=reference, value=value):
                item = row("r1", "2025-01-10", value)
                item["reference"] = reference
                result, report = self.run_cli([item])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(report["records"][0]["range_status"], expected)

    def test_confirmed_typo_invalid_date_and_nonfinite_values_still_require_review(self):
        for value, day in [("3OO", "2025-01-10"), ("NaN", "2025-01-10"),
                           ("Infinity", "2025-01-10"), ("5.2", "2025-02-30")]:
            with self.subTest(value=value, day=day):
                result, report = self.run_cli([row("r1", day, value)])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(report["status"], "needs_review")
                self.assertEqual(report["numeric_count"], 0)
                self.assertEqual(report["trends"], [])
                self.assertEqual(report["records"][0]["range_status"], "undetermined")

    def test_two_exams_within_one_year_are_preserved(self):
        result, report = self.run_cli([
            row("early", "2025-01-10", "5.2"),
            row("late", "2025-09-12", "6.0"),
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(report["trends"][0]["points"]), 2)
        self.assertEqual(report["trends"][0]["direction"], "observed_increase")

    def test_explicit_alias_mapping_and_hash_do_not_change_input(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "input.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows([row("a", "2024-01-10", "5.0", metric="GLU"),
                                  row("b", "2025-01-10", "6.0")])
            before = path.read_bytes()
            aliases = root / "aliases.json"
            aliases.write_text(json.dumps({"basis": "unit test mapping only", "aliases": {"GLU": "Glucose"}}))
            result = subprocess.run([sys.executable, "-I", str(SCRIPT), "--input", str(path),
                                     "--aliases", str(aliases)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(len(report["trends"]), 1)
            self.assertEqual(report["input_sha256"], hashlib.sha256(before).hexdigest())
            self.assertEqual(path.read_bytes(), before)
            reject = subprocess.run([sys.executable, "-I", str(SCRIPT), "--input", str(path),
                                     "--out", str(path)], capture_output=True, text=True)
            self.assertEqual(reject.returncode, 2)
            self.assertEqual(path.read_bytes(), before)

    def test_double_dash_reference_and_trend_window(self):
        early = row("a", "2021-01-10", "9.0")
        early["reference"] = "3.90--6.10"
        result, report = self.run_cli([early, row("b", "2022-01-10", "5.2"), row("c", "2023-01-10", "5.8")],
                                      "--trend-from", "2022-01-01")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["records"][0]["range_status"], "above_report_range")
        trend = report["trends"][0]
        self.assertEqual([p["value_numeric"] for p in trend["points"]], ["5.2", "5.8"])
        self.assertEqual([p["value_numeric"] for p in trend["context_points"]], ["9.0"])
        self.assertEqual(trend["direction"], "observed_increase")

    def test_flag_columns_are_not_read_as_units(self):
        import runpy
        extractor = runpy.run_path(str(PACKAGE / "scripts" / "extract_pdf.py"))
        rows = extractor["candidate_rows"](
            "收缩压 SBP     142    ↑    mmHg     90-139\nTSH   4.10   mIU/L   0.40-4.00   H\n",
            report_id="x", report_date="2025-01-10", filename="f.pdf", page=1)
        self.assertEqual([(r["value"], r["unit"], r["reference"]) for r in rows],
                         [("142", "mmHg", "90-139"), ("4.10", "mIU/L", "0.40-4.00")])

    def test_malformed_or_empty_csv_fails_without_success(self):
        result, report = self.run_cli([])
        self.assertEqual(result.returncode, 2)
        self.assertIsNone(report)


def sha256(path):
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


class CheckupTrendFixtureTests(unittest.TestCase):
    """Real fixture runs: extract -> reviewed CSV -> analyze, then independent re-checks."""

    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads((PACKAGE / "catalog.json").read_text())
        cls.manifest = json.loads((PACKAGE / "examples" / "demo" / "manifest.json").read_text())
        cls.temp = tempfile.TemporaryDirectory()
        cls.runs = {}
        for name in ("demo", "generalize"):
            work = Path(cls.temp.name) / name
            evidence = Path(cls.temp.name) / f"{name}.json"
            result = subprocess.run(
                [sys.executable, "-I", str(PACKAGE / "scripts" / "run_fixture_check.py"), "--set", name,
                 "--package-root", str(PACKAGE), "--work-dir", str(work), "--evidence", str(evidence)],
                capture_output=True, text=True, check=False)
            cls.runs[name] = {
                "result": result,
                "evidence": json.loads(evidence.read_text()) if evidence.exists() else None,
                "report": json.loads((work / "report.json").read_text()) if (work / "report.json").exists() else None,
                "ask": (work / "ask-doctor.md").read_text() if (work / "ask-doctor.md").exists() else "",
            }

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_fixture_files_exist_hash_match_and_are_safe(self):
        declared = [f["path"] for f in self.catalog["fixture"]["files"]]
        declared += [f["path"] for f in self.catalog["generalization_fixture"]["files"]]
        manifest = {f["path"]: f["sha256"] for f in self.manifest["fixture_files"]}
        self.assertEqual(sorted(declared), sorted(manifest))
        self.assertEqual(len(declared), 11)
        on_disk = sorted(p.relative_to(PACKAGE).as_posix() for p in (PACKAGE / "fixtures").rglob("*") if p.is_file())
        self.assertEqual(on_disk, sorted(declared))
        for rel, digest in manifest.items():
            path = PACKAGE / rel
            self.assertFalse(path.is_symlink(), rel)
            self.assertEqual(sha256(path), digest, rel)
            self.assertNotIn("readme", path.name.lower())
        for item in self.catalog["fixture"]["files"] + self.catalog["generalization_fixture"]["files"]:
            self.assertIs(item["public"], True)
            self.assertEqual(item["prerequisite_id"], "reports")
        accepts = next(p for p in self.catalog["prerequisites"] if p["id"] == "reports")["accepts"]
        for rel in declared:
            self.assertIn(Path(rel).suffix, accepts, rel)
        provenance = (PACKAGE / "references" / "provenance.md").read_text()
        for rel, digest in manifest.items():
            self.assertIn(f"`{rel}` | `{digest}`", provenance)
        self.assertNotIn("answer", " ".join(declared))
        self.assertNotIn("truth", " ".join(declared))

    def test_pdfs_embed_only_noto(self):
        import shutil
        if not shutil.which("pdffonts"):
            self.skipTest("Poppler pdffonts not installed")
        for pdf in sorted((PACKAGE / "fixtures").rglob("*.pdf")):
            out = subprocess.run(["pdffonts", str(pdf)], capture_output=True, text=True, check=True).stdout
            fonts = [line.split()[0] for line in out.splitlines()[2:] if line.strip()]
            self.assertTrue(fonts, pdf.name)
            for font in fonts:
                self.assertRegex(font, r"^[A-Z]{6}\+NotoSansCJKsc-Regular$", pdf.name)
        self.assertIn("SIL OPEN FONT LICENSE Version 1.1", (PACKAGE / "references" / "OFL-NotoSansCJK.txt").read_text())

    def test_demo_run_matches_answer_key(self):
        run = self.runs["demo"]
        self.assertEqual(run["result"].returncode, 0, run["result"].stdout + run["result"].stderr)
        self.assertEqual(run["evidence"]["status"], "passed")
        self.assertTrue(all(c["passed"] for c in run["evidence"]["independent_checks"]))
        report = run["report"]
        self.assertEqual(report["status"], "analyzed")
        self.assertEqual(report["record_count"], 47)
        key = json.loads((PACKAGE / "examples/demo/expected/demo-answer-key.json").read_text())
        flagged = {}
        for record in report["records"]:
            if record["range_status"] != "within_report_range":
                flagged.setdefault(record["date"][:4], set()).add(record["canonical_metric"])
        self.assertEqual(flagged, {y: set(v) for y, v in key["out_of_range_by_year"].items()})
        sbp = {r["date"]: r["value"] for r in report["records"] if r["canonical_metric"] == "收缩压"}
        self.assertEqual(sbp, {"2022-04-16": "128", "2023-05-20": "132", "2024-04-27": "136", "2025-05-17": "142"})
        dbp_2023 = next(r for r in report["records"] if r["canonical_metric"] == "舒张压" and r["report_id"] == "hm2023")
        self.assertEqual((dbp_2023["value"], dbp_2023["reference"]), ("84", "<90"))
        self.assertFalse([r for r in report["records"] if r["canonical_metric"] == "肌酐" and r["date"].startswith("2024")])
        directions = {(t["metric"], t["unit"]): t["direction"] for t in report["trends"]}
        self.assertEqual(directions[("收缩压", "mmHg")], "observed_increase")
        self.assertEqual(directions[("HDL-C", "mmol/L")], "observed_decrease")
        self.assertEqual(directions[("LDL-C", "mg/dL")], "insufficient_points")
        kt2025_pages = {r["source_location"].split(",")[0] for r in report["records"] if r["report_id"] == "kt2025"}
        self.assertNotIn("page 1", kt2025_pages)
        self.assertNotIn("高尿酸血症", run["ask"])

    def test_generalize_run_keeps_ocr_and_units_for_review(self):
        run = self.runs["generalize"]
        self.assertEqual(run["result"].returncode, 0, run["result"].stdout + run["result"].stderr)
        self.assertEqual(run["evidence"]["status"], "passed")
        report = run["report"]
        self.assertEqual(report["status"], "needs_review")
        self.assertEqual((report["record_count"], report["numeric_count"]), (48, 47))
        ua = next(r for r in report["records"] if r["report_id"] == "cd2021" and r["canonical_metric"] == "尿酸")
        self.assertEqual((ua["value"], ua["value_numeric"], ua["range_status"]), ("3OO", None, "undetermined"))
        hk_units = {r["canonical_metric"]: r["unit"] for r in report["records"] if r["report_id"] == "hk2024"}
        self.assertEqual(hk_units["空腹血糖"], "mg/dL")
        self.assertEqual(hk_units["糖化血红蛋白"], "mmol/mol")
        self.assertEqual(hk_units["血红蛋白"], "g/dL")
        truth = json.loads((PACKAGE / "examples/demo/expected/generalize-truth.json").read_text())
        flagged = {}
        for record in report["records"]:
            if record["range_status"] in ("above_report_range", "below_report_range"):
                flagged.setdefault(record["date"][:4], set()).add(record["canonical_metric"])
        self.assertEqual(flagged, {y: set(v) for y, v in truth["out_of_range"].items()})
        directions = {(t["metric"], t["unit"], t["method"]): t for t in report["trends"]}
        glucose = next(t for k, t in directions.items() if k[:2] == ("空腹血糖", "mmol/L"))
        self.assertEqual([p["value_numeric"] for p in glucose["points"]], ["6.0", "6.30", "6.6"])
        self.assertEqual([p["value_numeric"] for p in glucose["context_points"]], ["5.8"])
        self.assertEqual(glucose["direction"], "observed_increase")
        hgb = next(t for k, t in directions.items() if k[:2] == ("血红蛋白", "g/L"))
        self.assertEqual(hgb["direction"], "observed_decrease")
        kinds = {q["kind"] for q in report["questions"]}
        self.assertTrue({"confirm_source", "unit_or_method_differs", "ask_doctor"} <= kinds)

    def test_committed_evidence_matches_current_inputs(self):
        for name in ("demo", "generalize"):
            evidence = json.loads((PACKAGE / f"examples/demo/runs/fixture-{name}.json").read_text())
            self.assertEqual(evidence["status"], "passed")
            for rel, digest in evidence["input_sha256"].items():
                self.assertEqual(sha256(PACKAGE / rel), digest, rel)
            for rel, digest in evidence["script_sha256"].items():
                self.assertEqual(sha256(PACKAGE / rel), digest, rel)
            fresh = self.runs[name]["evidence"]
            self.assertEqual(evidence["output_summary"], fresh["output_summary"])
            text = json.dumps(evidence, ensure_ascii=False)
            for marker in ("/Users/", "/tmp/", "/var/folders", "file://"):
                self.assertNotIn(marker, text)

    def test_publish_state_matches_contract(self):
        self.assertEqual(assert_state_consistent(PACKAGE)["entry"]["publish_state"], "published")
        self.assertEqual(self.catalog["media"]["recording_kind"], "actual_run")
        self.assertEqual(self.catalog["media"]["run_id"], self.catalog["evidence"]["run_id"])
        evidence = self.catalog["evidence"]
        self.assertTrue(evidence["verified"] and evidence["license_verified"])
        self.assertIn("47 条已核对记录", evidence["acceptance_result"])
        try:
            from pam.feeds.inspiration_catalog import Catalog
        except ImportError:
            self.skipTest("Core loader not importable")
        self.assertEqual(Catalog.validate(PACKAGE), [])


if __name__ == "__main__":
    unittest.main()
