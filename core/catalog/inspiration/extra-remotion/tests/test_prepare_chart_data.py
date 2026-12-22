import importlib.util
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).parents[1] / "scripts" / "prepare_chart_data.py"
spec = importlib.util.spec_from_file_location("prepare_chart_data", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ChartDataTest(unittest.TestCase):
    def test_stable_rank_and_total_are_computed_without_rendering(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            path = Path(tmp) / "data.csv"
            path.write_text("name,value\nB,2.0\nA,2.0\nC,1.5\n", encoding="utf-8")
            result = module.prepare(path, "name", "value", "unit-test-only", "count")
        self.assertEqual([r["name"] for r in result["CHART_DATA"]], ["B", "A", "C"])
        self.assertEqual(result["total"], "5.5")
        self.assertFalse(result["rendered"])
        self.assertIsNone(result["familiar_run_id"])

    def test_nonfinite_value_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            path = Path(tmp) / "data.csv"
            path.write_text("name,value\nA,NaN\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                module.prepare(path, "name", "value", "unit-test-only", "count")

    def test_value_that_overflows_json_number_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            path = Path(tmp) / "data.csv"
            path.write_text("name,value\nA,1e10000\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "finite JSON number"):
                module.prepare(path, "name", "value", "unit-test-only", "count")

    def test_duplicate_names_are_rejected(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            path = Path(tmp) / "data.csv"
            path.write_text("name,value\nA,2\nA,3\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                module.prepare(path, "name", "value", "unit-test-only", "count")


if __name__ == "__main__":
    unittest.main()
