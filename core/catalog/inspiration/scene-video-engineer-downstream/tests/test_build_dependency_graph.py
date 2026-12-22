import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_dependency_graph", PACKAGE / "scripts/build_dependency_graph.py")
GRAPH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GRAPH)
EXPECTED = json.loads((PACKAGE / "fixtures/expected-result.json").read_text(encoding="utf-8"))


class ParserTests(unittest.TestCase):
    def test_parser_ignores_comments_and_formal_statements(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.v"
            path.write_text("module top;\n// child c0 ();\n  child c1 (.a(1));\n  restrict property (x);\nendmodule\n"
                            "module child(input a);\nendmodule\n", encoding="utf-8")
            modules, edges, macros = GRAPH.parse_modules([path])
        self.assertEqual(set(modules), {"top", "child"})
        self.assertEqual([(e["parent"], e["child"], e["line"]) for e in edges], [("top", "child", 3)])
        self.assertEqual(macros, [])

    def test_hunk_outside_any_module_is_rejected(self):
        modules = {"m": {"file": "x.v", "start_line": 10, "end_line": 20}}
        change = {"files": [{"filename": "x.v", "patch": "@@ -1,2 +1,3 @@\n"}]}
        with self.assertRaisesRegex(ValueError, "exactly one module"):
            GRAPH.changed_modules(change, modules)


@unittest.skipUnless(shutil.which("iverilog"), "Icarus Verilog not installed")
class EndToEndTests(unittest.TestCase):
    def test_real_commit_impact_matches_manual_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = GRAPH.build(PACKAGE / "fixtures/change-de92ce54.json", Path(tmp))
            report = json.loads((Path(tmp) / "impact-report.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["changed_ids"], EXPECTED["changed_ids"])
        self.assertEqual(summary["module_impact"], EXPECTED["module_impact"])
        self.assertEqual(len(summary["build_target_impact"]), EXPECTED["build_target_count"])
        self.assertTrue(set(EXPECTED["must_include_targets"]) <= set(summary["build_target_impact"]))
        self.assertFalse(set(EXPECTED["must_exclude_targets"]) & set(report["candidate_downstream_ids"]))
        self.assertFalse(set(EXPECTED["must_exclude_modules"]) & set(report["candidate_downstream_ids"]))
        self.assertEqual(summary["unknown_dependency_ids"], EXPECTED["unknown_dependency_ids"])
        self.assertEqual(summary["elaboration"]["picosoc"], "elaborated")


class SavedRunTests(unittest.TestCase):
    def test_saved_report_matches_expected(self):
        report = json.loads((PACKAGE / "references/local-run/impact-report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["module_impact"], EXPECTED["module_impact"])


if __name__ == "__main__":
    unittest.main()
