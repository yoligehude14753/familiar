import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "gradebook.py"
SPEC = importlib.util.spec_from_file_location("gradebook", SCRIPT)
gradebook = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gradebook)


class GradebookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.root = Path(self.temp.name).resolve()
        self.selection = self.root / "selection.json"
        self.native = self.root / "native.json"
        self.write(self.selection, {"ids": ["a", "b"]})
        self.write(self.native, {"score": 0.0, "correct": 0, "total": 2})
        self.document = {
            "schema": gradebook.SCHEMA,
            "model": {"id": "model-x", "route": "route-x"},
            "recorded_at": "2026-01-01T00:00:00Z",
            "task_version": "task-v1",
            "benchmarks": [{
                "id": "bench-x", "selected_n": 2,
                "selection": {"version": "selection-v1", "path": "selection.json",
                              "sha256": gradebook.digest(self.selection), "count_pointer": "/ids"},
                "evaluator": {"name": "native-evaluator", "revision": "rev-x"},
                "permission": "private-authorized", "status": "SCORED_NATIVE", "reason": None,
                "counts": {"success": {"value": 2, "unit": "tasks"}},
                "evidence": [{"path": "native.json", "sha256": gradebook.digest(self.native)}],
                "metrics": [{"name": "accuracy", "value": 0.0, "scope": "selected_native",
                              "unit": "tasks", "numerator": 0, "denominator": 2,
                              "source": {"path": "native.json", "pointer": "/score",
                                          "numerator_pointer": "/correct",
                                          "denominator_pointer": "/total"}}]
            }]
        }

    def tearDown(self):
        self.temp.cleanup()

    def write(self, path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

    def report(self):
        return gradebook.summarize(self.document, self.root)

    def test_zero_is_valid_and_native_bound(self):
        row = self.report()["benchmarks"][0]
        self.assertEqual(row["metrics"][0]["value"], 0.0)
        self.assertEqual(row["metrics"][0]["verification"], "field_matched")
        self.assertNotIn("evidence_conflict", [i["code"] for i in row["issues"]])

    def test_modified_native_value_flows_through_when_input_is_updated(self):
        self.write(self.native, {"score": 0.5, "correct": 1, "total": 2})
        metric = self.document["benchmarks"][0]["metrics"][0]
        metric.update(value=0.5, numerator=1)
        self.document["benchmarks"][0]["evidence"][0]["sha256"] = gradebook.digest(self.native)
        row = self.report()["benchmarks"][0]
        self.assertEqual(row["metrics"][0]["value"], 0.5)
        self.assertEqual(row["metrics"][0]["verification"], "field_matched")

    def test_claim_changed_without_native_evidence_is_blocked(self):
        self.document["benchmarks"][0]["metrics"][0]["value"] = 0.5
        row = self.report()["benchmarks"][0]
        self.assertIn("evidence_conflict", [i["code"] for i in row["issues"]])

    def test_null_requires_reason_and_stays_null(self):
        row = self.document["benchmarks"][0]
        row["status"] = "NOT_SCORED"
        row["reason"] = "upstream metric undefined"
        metric = row["metrics"][0]
        metric.update(value=None, numerator=None, denominator=None)
        metric["source"] = {"path": "native.json", "pointer": "/missing"}
        native = json.loads(self.native.read_text(encoding="utf-8"))
        native["missing"] = None
        self.write(self.native, native)
        row["evidence"][0]["sha256"] = gradebook.digest(self.native)
        report_row = self.report()["benchmarks"][0]
        self.assertIsNone(report_row["metrics"][0]["value"])
        self.assertNotIn("null_reason_missing", [i["code"] for i in report_row["issues"]])

    def test_selection_count_mismatch_is_blocked(self):
        self.document["benchmarks"][0]["selected_n"] = 3
        row = self.report()["benchmarks"][0]
        self.assertIn("selection_count_conflict", [i["code"] for i in row["issues"]])

    def test_success_only_denominator_must_match_success_count(self):
        row = self.document["benchmarks"][0]
        row["metrics"][0]["unit"] = "prompt"
        row["metrics"][0]["scope"] = "success_only"
        row["metrics"][0]["denominator"] = 1
        row["metrics"][0]["source"]["denominator_pointer"] = "/total"
        self.write(self.native, {"score": 0.0, "correct": 0, "total": 1})
        row["evidence"][0]["sha256"] = gradebook.digest(self.native)
        checked = self.report()["benchmarks"][0]
        self.assertIn("denominator_conflict", [i["code"] for i in checked["issues"]])

    def test_missing_selection_hash_is_blocked(self):
        self.document["benchmarks"][0]["selection"]["sha256"] = None
        row = self.report()["benchmarks"][0]
        self.assertIn("selection_version_missing", [i["code"] for i in row["issues"]])
        self.assertIn("evidence_hash_unpinned", [i["code"] for i in row["issues"]])

    def test_json_pointer_decodes_slashes_and_tildes(self):
        self.assertEqual(gradebook.pointer({"a/b": {"~x": 7}}, "/a~1b/~0x"), 7)


if __name__ == "__main__":
    unittest.main()
