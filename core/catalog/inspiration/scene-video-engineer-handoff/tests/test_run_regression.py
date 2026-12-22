import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("run_regression", PACKAGE / "scripts/run_regression.py")
REG = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REG)
EXPECTED = json.loads((PACKAGE / "fixtures/expected-result.json").read_text(encoding="utf-8"))


class HelperTests(unittest.TestCase):
    def test_first_divergence_handles_truncated_logs(self):
        self.assertIsNone(REG.first_divergence(["a", "b"], ["a", "b"]))
        self.assertEqual(REG.first_divergence(["a", "b", "c"], ["a", "b"]), 3)
        self.assertEqual(REG.first_divergence(["a", "b"], ["a", "x"]), 2)

    def test_vcd_reader_finds_top_level_trap(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.vcd"
            path.write_text("$scope module testbench $end\n$var wire 1 ! trap $end\n$upscope $end\n"
                            "#0\n0!\n#50\n1!\n", encoding="ascii")
            self.assertEqual(REG.vcd_first_high(path, "trap"), 50)

    def test_vcd_date_header_is_normalized(self):
        a = REG.normalize_vcd_date(b"$date\n\tWed Nov  4 13:13:36 2026\n$end\n$version\n\tx\n$end\n#0\n")
        b = REG.normalize_vcd_date(b"$date\n\tThu Nov  5 09:00:00 2026\n$end\n$version\n\tx\n$end\n#0\n")
        self.assertEqual(a, b)
        self.assertTrue(a.endswith(b"$version\n\tx\n$end\n#0\n"))


class SavedHashTests(unittest.TestCase):
    def test_saved_outputs_match_run_record(self):
        import hashlib
        record = json.loads((PACKAGE / "references/local-run/run-record.json").read_text(encoding="utf-8"))
        for name, digest in record["outputs"].items():
            data = (PACKAGE / "references/local-run" / name).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest, name)


@unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "Icarus Verilog not installed")
class EndToEndTests(unittest.TestCase):
    def test_regression_matches_independent_expectation(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = REG.run(PACKAGE / "fixtures/regression-cases.json", Path(tmp))
            index = json.loads((Path(tmp) / "handoff-index.json").read_text(encoding="utf-8"))
        for case_id, expected in EXPECTED["cases"].items():
            got = summary["cases"][case_id]
            self.assertEqual(got["status"], expected["status"], case_id)
            self.assertEqual(got["trap"], expected["trap"], case_id)
            if "data_writes" in expected:
                self.assertEqual(got["data_writes"], expected["data_writes"], case_id)
                self.assertEqual(got["first_divergence_line"], expected["first_divergence_line"], case_id)
            else:
                self.assertGreaterEqual(got["data_writes"], expected["data_writes_min"])
        self.assertEqual(summary["issue_ids"], EXPECTED["issue_ids"])
        self.assertFalse(index["tracker_written"])
        self.assertTrue(all("#sha256=" in row["evidence_ref"] for row in index["handoff_index"]))
        saved = json.loads((PACKAGE / "references/local-run/handoff-index.json").read_text(encoding="utf-8"))
        self.assertEqual(index, saved, "a fresh run must reproduce the saved handoff index exactly")


class SavedRunTests(unittest.TestCase):
    def test_saved_index_uses_expected_issue_ids(self):
        index = json.loads((PACKAGE / "references/local-run/handoff-index.json").read_text(encoding="utf-8"))
        self.assertEqual([row["issue_id"] for row in index["handoff_index"]], EXPECTED["issue_ids"])


if __name__ == "__main__":
    unittest.main()
