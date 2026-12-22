import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).parents[1] / "scripts" / "select_affected_runs.py"
spec = importlib.util.spec_from_file_location("select_runs", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SelectionTest(unittest.TestCase):
    def test_selects_only_explicit_intersections_and_never_runs_solver(self):
        result = module.select({"changed_parameter_ids":["p2"],"runs":[{"run_id":"r1","model_revision":"m1","parameter_ids":["p1"]},{"run_id":"r2","model_revision":"m2","parameter_ids":["p2"]}]})
        self.assertEqual([row["run_id"] for row in result["selection"]], ["r2"])
        self.assertFalse(result["solver_invoked"])
        self.assertEqual(result["status"], "proposed_only")
        self.assertEqual(result["unresolved_run_ids"], [])
        self.assertEqual(result["unmatched_parameter_ids"], [])

    def test_unknown_dependencies_remain_unresolved(self):
        result = module.select({"changed_parameter_ids":["p"],"runs":[{"run_id":"r1","model_revision":"m1","parameter_ids":None}]})
        self.assertEqual(result["unresolved_run_ids"], ["r1"])
        self.assertEqual(result["unmatched_parameter_ids"], ["p"])

    def test_rejects_duplicate_run_ids(self):
        rows = [{"run_id":"r","model_revision":"m","parameter_ids":[]}] * 2
        with self.assertRaises(ValueError):
            module.select({"changed_parameter_ids":["p"],"runs":rows})


if __name__ == "__main__":
    unittest.main()
