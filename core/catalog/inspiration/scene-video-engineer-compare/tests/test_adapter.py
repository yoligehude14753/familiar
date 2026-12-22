import importlib.util
from pathlib import Path
import unittest


PACKAGE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("compare_architectures", PACKAGE / "scripts/compare_architectures.py")
ADAPTER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ADAPTER)


def input_data():
    return {
        "schema_version": 1,
        "provenance": {
            "candidate_source": "engineering-input.json",
            "candidate_revision": "rev-7",
            "measurement_conditions": "same process, same corner",
            "constraints_source": "architecture-requirements.json",
            "constraints_revision": "rev-3",
        },
        "metrics": [
            {"id": "area", "unit": "mm2", "direction": "minimize"},
            {"id": "bandwidth", "unit": "TB/s", "direction": "maximize"},
        ],
        "constraints": [{"metric": "bandwidth", "operator": ">=", "value": 5, "unit": "TB/s"}],
        "candidates": [
            {"id": "compact", "metrics": {"area": {"value": 70, "unit": "mm2"},
                                             "bandwidth": {"value": 5, "unit": "TB/s"}}},
            {"id": "fast", "metrics": {"area": {"value": 90, "unit": "mm2"},
                                          "bandwidth": {"value": 8, "unit": "TB/s"}}},
            {"id": "dominated", "metrics": {"area": {"value": 95, "unit": "mm2"},
                                               "bandwidth": {"value": 6, "unit": "TB/s"}}},
            {"id": "below_limit", "metrics": {"area": {"value": 40, "unit": "mm2"},
                                                 "bandwidth": {"value": 4, "unit": "TB/s"}}},
        ],
    }


class ArchitectureComparatorTests(unittest.TestCase):
    def test_frontier_respects_direction_and_hard_constraint(self):
        result = ADAPTER.compare(input_data())
        self.assertEqual(result["pareto_front_ids"], ["compact", "fast"])
        indexed = {item["id"]: item for item in result["candidate_results"]}
        self.assertFalse(indexed["dominated"]["pareto_front"])
        self.assertFalse(indexed["below_limit"]["feasible"])
        self.assertEqual(indexed["below_limit"]["constraint_violations"][0]["actual"], 4.0)

    def test_result_preserves_input_provenance_and_comparison_rules(self):
        result = ADAPTER.compare(input_data())
        self.assertEqual(result["provenance"]["candidate_revision"], "rev-7")
        self.assertEqual(result["constraints"][0]["value"], 5.0)
        compact = result["candidate_results"][0]
        self.assertEqual(compact["metrics"]["area"], {"value": 70.0, "unit": "mm2"})

    def test_missing_provenance_blocks_a_reproducibility_claim(self):
        data = input_data()
        del data["provenance"]
        with self.assertRaisesRegex(ADAPTER.InputError, "provenance must identify"):
            ADAPTER.compare(data)

    def test_missing_metric_is_reported_and_excluded_not_imputed(self):
        data = input_data()
        data["candidates"][0]["metrics"].pop("area")
        result = ADAPTER.compare(data)
        compact = result["candidate_results"][0]
        self.assertEqual(compact["missing_metrics"], ["area"])
        self.assertFalse(compact["feasible"])
        self.assertFalse(compact["pareto_front"])

    def test_unit_mismatch_blocks_comparison(self):
        data = input_data()
        data["candidates"][0]["metrics"]["bandwidth"]["unit"] = "GB/s"
        with self.assertRaisesRegex(ADAPTER.InputError, "does not match declared unit"):
            ADAPTER.compare(data)

    def test_boolean_is_not_accepted_as_numeric_measurement(self):
        data = input_data()
        data["candidates"][0]["metrics"]["area"]["value"] = True
        with self.assertRaisesRegex(ADAPTER.InputError, "must be a JSON number"):
            ADAPTER.compare(data)


if __name__ == "__main__":
    unittest.main()
