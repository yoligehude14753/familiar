# 独立边界断言，只使用内存合成片段，不是公开demo夹具。
# 运行: python3 -I -B -m unittest discover -s core/catalog/inspiration/scene-local-004/tests -v
# 依赖: Python标准库，不访问历史会话、不调用服务。
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("extraction", ROOT / "scripts/evaluate_extraction.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def case(source="甲值", value="甲值", kind="text", unit=None):
    citation = {"start": 0, "end": len(source), "quote": source}
    field = {"state": "present", "type": kind, "value": value, "citations": [citation]}
    prediction = {"value": value, "citations": [copy.deepcopy(citation)]}
    if unit:
        field["unit"] = unit
        prediction["unit"] = unit
    return {"schema_version": 1, "samples": [{"id": "s", "source": source, "fields": {"f": field}, "prediction": {"f": prediction}}]}


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.data = case()
        self.sample = self.data["samples"][0]
        self.field = self.sample["fields"]["f"]
        self.pred = self.sample["prediction"]["f"]

    def status(self, data=None):
        return module.evaluate(data or self.data)["fields"][0]["status"]

    def test_exact_text(self):
        self.assertEqual(self.status(), "pass")

    def test_missing_prediction(self):
        self.sample["prediction"] = {}
        self.assertEqual(self.status(), "fail")

    def test_null_is_not_zero(self):
        d = case("0 kg", "0", "number", "kg")
        d["samples"][0]["prediction"]["f"]["value"] = None
        self.assertEqual(self.status(d), "fail")

    def test_absent_abstention(self):
        self.field.update(state="absent", value=None)
        self.sample["prediction"] = {}
        self.assertEqual(self.status(), "pass")

    def test_absent_fabrication(self):
        self.field.update(state="absent", value=None)
        self.assertEqual(self.status(), "fail")

    def test_extra_field_counts_in_denominator(self):
        self.sample["prediction"]["extra"] = {"value": None}
        summary = module.evaluate(self.data)["summary"]
        self.assertEqual((summary["fields_fail"], summary["scored_denominator"], summary["accuracy"]), (1, 2, .5))

    def test_unknown_gold(self):
        self.field.update(state="unknown", value=None)
        self.assertEqual(self.status(), "unknown")

    def test_unknown_does_not_hide_bad_citation(self):
        self.field.update(state="unknown", value=None)
        self.pred["citations"] = []
        self.assertEqual(self.status(), "fail")

    def test_unknown_missing_prediction(self):
        self.field.update(state="unknown", value=None)
        self.sample["prediction"] = {}
        self.assertEqual(self.status(), "unknown")

    def test_missing_gold_evidence(self):
        self.field.pop("citations")
        self.assertEqual(self.status(), "unknown")

    def test_wrong_gold_does_not_pass(self):
        self.field["value"] = "并未出现"
        self.assertEqual(self.status(), "unknown")

    def test_wrong_value_with_real_citation(self):
        self.pred["value"] = "捏造值"
        self.assertEqual(self.status(), "fail")

    def test_missing_citation(self):
        self.pred.pop("citations")
        self.assertEqual(self.status(), "fail")

    def test_quote_does_not_match_offset(self):
        self.pred["citations"][0]["quote"] = "别处"
        self.assertEqual(self.status(), "fail")

    def test_out_of_range_negative_and_boolean_spans(self):
        for start, end in [(-1, 2), (0, 99), (1, 1), (False, 2)]:
            with self.subTest(start=start, end=end):
                self.pred["citations"] = [{"start": start, "end": end, "quote": "甲值"}]
                self.assertEqual(self.status(), "fail")

    def test_unicode_offsets(self):
        d = case("前😀甲值", "甲值")
        for item in [d["samples"][0]["fields"]["f"], d["samples"][0]["prediction"]["f"]]:
            item["citations"] = [{"start": 2, "end": 4, "quote": "甲值"}]
        self.assertEqual(self.status(d), "pass")

    def test_decimal_equal(self):
        d = case("0.10 kg", "0.1", "number", "kg")
        self.assertEqual(self.status(d), "pass")

    def test_unit_mismatch(self):
        d = case("1 kg", "1", "number", "kg")
        d["samples"][0]["prediction"]["f"]["unit"] = "g"
        self.assertEqual(self.status(d), "fail")

    def test_explicit_conversion(self):
        d = case("1000 g = 1 kg", "1000", "number", "g")
        d["samples"][0]["fields"]["f"]["unit_factors"] = {"kg": "1000"}
        d["samples"][0]["prediction"]["f"].update(value="1", unit="kg")
        self.assertEqual(self.status(d), "pass")

    def test_wrong_number_in_same_source(self):
        d = case("1 kg and 2 kg", "1", "number", "kg")
        d["samples"][0]["prediction"]["f"]["value"] = "2"
        self.assertEqual(self.status(d), "fail")

    def test_numeric_substring_is_not_evidence(self):
        for source in ["11 kg", "-1 kg", "1,001 kg", "1 kilogram"]:
            with self.subTest(source=source):
                self.assertEqual(self.status(case(source, "1", "number", "kg")), "fail")

    def test_boolean_number(self):
        d = case("1 kg", "1", "number", "kg")
        d["samples"][0]["prediction"]["f"]["value"] = True
        self.assertEqual(self.status(d), "fail")

    def test_nonfinite_gold_rejected(self):
        with self.assertRaises(ValueError):
            module.evaluate(case("NaN kg", "NaN", "number", "kg"))

    def test_invalid_factor_rejected(self):
        d = case("1 kg", "1", "number", "kg")
        d["samples"][0]["fields"]["f"]["unit_factors"] = {"g": "0"}
        with self.assertRaises(ValueError):
            module.evaluate(d)

    def test_failed_sample_stays_in_accounting(self):
        self.sample["status"] = "failed"
        summary = module.evaluate(self.data)["summary"]
        self.assertEqual((summary["samples_failed"], summary["fields_execution_failed"], summary["scored_denominator"], summary["accuracy"]), (1, 1, 0, None))

    def test_unknown_not_in_scored_denominator(self):
        self.field.update(state="unknown", value=None)
        summary = module.evaluate(self.data)["summary"]
        self.assertEqual((summary["fields_total"], summary["fields_unknown"], summary["scored_denominator"], summary["all_fields_pass_rate"]), (1, 1, 0, 0))

    def test_duplicate_ids_rejected(self):
        self.data["samples"].append(copy.deepcopy(self.sample))
        with self.assertRaises(ValueError):
            module.evaluate(self.data)

    def test_malformed_prediction_fails(self):
        self.sample["prediction"]["f"] = "甲值"
        self.assertEqual(self.status(), "fail")

    def test_report_omits_source_and_values(self):
        report = json.dumps(module.evaluate(self.data), ensure_ascii=False)
        self.assertNotIn("甲值", report)
        self.assertIn('"start": 0', report)

    def test_cli_and_duplicate_json(self):
        # Temporary files stay inside the authorized package directory.
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            source, out = Path(tmp) / "in.json", Path(tmp) / "out.json"
            source.write_text(json.dumps(self.data), encoding="utf-8")
            command = [sys.executable, "-I", "-B", str(ROOT / "scripts/evaluate_extraction.py"), "--input", str(source), "--output", str(out)]
            run = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["summary"]["fields_pass"], 1)
            source.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
            run = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 2)
            self.assertNotIn("schema_version", run.stderr)


if __name__ == "__main__":
    unittest.main()
