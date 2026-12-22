import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).parents[1] / "scripts" / "trace_dependencies.py"
spec = importlib.util.spec_from_file_location("trace", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class DependencyTraceTest(unittest.TestCase):
    def test_traces_reachable_dependents_and_marks_source_unverified(self):
        result = module.trace({"changed_ids":["A"],"edges":[{"upstream":"A","downstream":"B"},{"upstream":"B","downstream":"C"}]})
        self.assertEqual(result["candidate_downstream_ids"], ["B","C"])
        self.assertFalse(result["dependency_source_verified"])
        self.assertEqual(result["synchronization_status"], "not_attempted")
        self.assertEqual(result["candidate_paths"]["C"], ["A", "B", "C"])
        self.assertEqual(result["coverage_status"], "unverified")

    def test_preserves_explicit_unknown_dependency_ids(self):
        result = module.trace({"changed_ids":["A"],"edges":[],"unknown_dependency_ids":["black-box"]})
        self.assertEqual(result["unknown_dependency_ids"], ["black-box"])
        self.assertEqual(result["receipt_status"], "unconfirmed")

    def test_does_not_include_unreachable_nodes(self):
        result = module.trace({"changed_ids":["A"],"edges":[{"upstream":"X","downstream":"Y"}]})
        self.assertEqual(result["candidate_downstream_ids"], [])


if __name__ == "__main__":
    unittest.main()
