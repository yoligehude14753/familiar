import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("run_sweep", PACKAGE / "scripts/run_sweep.py")
SWEEP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SWEEP)
FIX = PACKAGE / "fixtures"
EXPECTED = json.loads((FIX / "expected-result.json").read_text(encoding="utf-8"))


class PlanTests(unittest.TestCase):
    def test_diff_finds_only_the_corrected_parameter(self):
        old = SWEEP.load_params(FIX / "sweep-params-v1.json")
        new = SWEEP.load_params(FIX / "sweep-params-v2.json")
        self.assertEqual(SWEEP.changed_parameter_ids(old, new), EXPECTED["changed_parameter_ids"])

    def test_plan_records_parameter_ids_and_input_hash(self):
        runs = SWEEP.plan(SWEEP.load_params(FIX / "sweep-params-v1.json"))
        self.assertEqual(len(runs), 9)
        self.assertEqual(runs[0]["parameter_ids"], ["cfg_barrel", "shamt_a"])
        self.assertEqual(len({run["input_sha256"] for run in runs}), 9)

    def test_out_of_range_shift_amount_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = json.loads((FIX / "sweep-params-v1.json").read_text(encoding="utf-8"))
            bad["shift_amounts"]["shamt_b"] = 32
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "0..31"):
                SWEEP.load_params(path)


@unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "Icarus Verilog not installed")
class EndToEndTests(unittest.TestCase):
    def test_baseline_and_selective_rerun_match_independent_expectation(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            base = SWEEP.baseline(FIX / "sweep-params-v1.json", out)
            self.assertEqual(base["loop_cycles"], EXPECTED["baseline_loop_cycles"])
            summary = SWEEP.rerun(FIX / "sweep-params-v1.json", FIX / "sweep-params-v2.json",
                                  out / "baseline/run-manifest.json", out)
            result = json.loads((out / "rerun/rerun-result.json").read_text(encoding="utf-8"))
            manifest = json.loads((out / "baseline/run-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["rerun_run_ids"], EXPECTED["rerun_run_ids"])
        self.assertEqual(summary["reused_run_count"], EXPECTED["reused_run_count"])
        self.assertEqual(summary["corrected_loop_cycles"], EXPECTED["corrected_loop_cycles"])
        prior = {run["run_id"]: run["log_sha256"] for run in manifest["runs"]}
        for run in result["runs"]:
            if run["status"] == "reused":
                self.assertEqual(run["log_sha256"], prior[run["run_id"]])

    def test_rerun_refuses_a_manifest_from_another_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            SWEEP.baseline(FIX / "sweep-params-v1.json", out)
            with self.assertRaisesRegex(ValueError, "old parameter revision"):
                SWEEP.rerun(FIX / "sweep-params-v2.json", FIX / "sweep-params-v1.json",
                            out / "baseline/run-manifest.json", out)


class SavedRunTests(unittest.TestCase):
    def test_saved_local_run_matches_expected(self):
        saved = json.loads((PACKAGE / "references/local-run/rerun/rerun-result.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["rerun_run_ids"], EXPECTED["rerun_run_ids"])


if __name__ == "__main__":
    unittest.main()
