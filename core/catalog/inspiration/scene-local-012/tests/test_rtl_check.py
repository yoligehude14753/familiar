import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "rtl_check.py"
SPEC = importlib.util.spec_from_file_location("rtl_check", SCRIPT)
rtl_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rtl_check)


class RtlCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.root = Path(self.temp.name).resolve()
        self.fixture_path = self.root / "fixture.json"
        self.observation_path = self.root / "observation.json"
        self.fixture = {
            "schema": "rtl-fixture.v1",
            "fixture_id": "test-counter",
            "revision": "test-v1",
            "permission_status": "private_authorized",
            "provenance": {"expected_basis": "independent written specification", "independent_of_dut": True},
            "inputs": ["rst_n", "enable"],
            "outputs": ["count"],
            "reset": {"signal": "rst_n", "active_value": 0, "cycles": 1},
            "cycles": [
                {"cycle": 0, "inputs": {"rst_n": 0, "enable": 0}, "expected": {"count": 0}},
                {"cycle": 1, "inputs": {"rst_n": 1, "enable": 1}, "expected": {"count": 1}},
                {"cycle": 2, "inputs": {"rst_n": 1, "enable": 1}, "expected": {"count": 2}},
            ],
        }
        self.observation = {
            "schema": "rtl-observation.v1",
            "fixture_id": "test-counter",
            "fixture_revision": "test-v1",
            "dut_revision": "dut-test-v1",
            "cycles": [
                {"cycle": 0, "outputs": {"count": 0}},
                {"cycle": 1, "outputs": {"count": 1}},
                {"cycle": 2, "outputs": {"count": 2}},
            ],
        }
        self.write(self.fixture_path, self.fixture)
        self.write(self.observation_path, self.observation)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def write(path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

    def test_matching_cycle_records_pass_without_timing_claim(self):
        result = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(result["fixture"]["status"], "valid")
        self.assertEqual(result["dut"]["status"], "pass")
        self.assertEqual(result["timing_evidence"]["status"], "not_verified")
        self.assertIsNone(result["familiar_run_id"])

    def test_first_bad_dut_cycle_and_signal_are_reported(self):
        self.observation["cycles"][2]["outputs"]["count"] = 7
        self.write(self.observation_path, self.observation)
        result = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(result["dut"]["status"], "fail")
        self.assertEqual(result["dut"]["first_difference"], {
            "cycle": 2, "signal": "count", "expected": 2, "observed": 7,
        })

    def test_bad_reset_is_a_fixture_failure_not_a_dut_failure(self):
        self.fixture["cycles"][0]["inputs"]["rst_n"] = 1
        self.write(self.fixture_path, self.fixture)
        result = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(result["fixture"]["status"], "invalid")
        self.assertEqual(result["dut"]["status"], "not_evaluated")
        self.assertTrue(any("must assert reset" in issue for issue in result["fixture"]["issues"]))

    def test_cycle_gap_invalidates_fixture(self):
        self.fixture["cycles"][2]["cycle"] = 3
        self.write(self.fixture_path, self.fixture)
        result = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(result["fixture"]["status"], "invalid")
        self.assertEqual(result["dut"]["status"], "not_evaluated")

    def test_non_independent_expectation_blocks_fixture(self):
        self.fixture["provenance"]["independent_of_dut"] = False
        self.write(self.fixture_path, self.fixture)
        result = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(result["fixture"]["status"], "invalid")

    def test_observation_revision_mismatch_is_not_a_dut_failure(self):
        self.observation["fixture_revision"] = "other-version"
        self.write(self.observation_path, self.observation)
        result = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(result["fixture"]["status"], "valid")
        self.assertEqual(result["dut"]["status"], "invalid_observation")

    def test_rerun_signature_is_deterministic_for_identical_inputs(self):
        first = rtl_check.verify(self.fixture_path, self.observation_path)
        second = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(first["run_signature"], second["run_signature"])
        self.assertEqual(first["dut"], second["dut"])

    def test_cycle_count_mismatch_is_located_as_invalid_observation(self):
        self.observation["cycles"].pop()
        self.write(self.observation_path, self.observation)
        result = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(result["dut"]["status"], "invalid_observation")
        self.assertEqual(result["dut"]["first_difference"]["cycle"], 2)
        self.assertEqual(result["dut"]["first_difference"]["signal"], "__cycle__")

    def test_malformed_permission_value_is_reported_not_raised(self):
        self.fixture["permission_status"] = []
        self.write(self.fixture_path, self.fixture)
        result = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(result["fixture"]["status"], "invalid")
        self.assertEqual(result["dut"]["status"], "not_evaluated")

    def test_unhashable_reset_signal_is_reported_without_raising(self):
        self.fixture["reset"]["signal"] = ["rst_n"]
        self.write(self.fixture_path, self.fixture)
        result = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(result["fixture"]["status"], "invalid")
        self.assertEqual(result["dut"]["status"], "not_evaluated")
        self.assertTrue(any("reset.signal" in issue for issue in result["fixture"]["issues"]))

    def test_float_cycle_number_is_invalid_and_located(self):
        self.observation["cycles"][1]["cycle"] = 1.0
        self.write(self.observation_path, self.observation)
        result = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(result["dut"]["status"], "invalid_observation")
        self.assertEqual(result["dut"]["first_difference"]["cycle"], 1)
        self.assertEqual(result["dut"]["first_difference"]["signal"], "__cycle__")

    def test_non_counter_outputs_and_string_reset_are_compared_generically(self):
        self.fixture.update({
            "fixture_id": "edge-router-control",
            "revision": "rev-23",
            "inputs": ["clear", "grant"],
            "outputs": ["mode", "credits"],
            "reset": {"signal": "clear", "active_value": "asserted", "cycles": 2},
            "cycles": [
                {"cycle": 0, "inputs": {"clear": "asserted", "grant": False},
                 "expected": {"mode": "idle", "credits": 37}},
                {"cycle": 1, "inputs": {"clear": "asserted", "grant": False},
                 "expected": {"mode": "idle", "credits": 37}},
                {"cycle": 2, "inputs": {"clear": "released", "grant": True},
                 "expected": {"mode": "active", "credits": 19}},
            ],
        })
        self.observation.update({
            "fixture_id": "edge-router-control",
            "fixture_revision": "rev-23",
            "dut_revision": "router-dut-9",
            "cycles": [
                {"cycle": 0, "outputs": {"mode": "idle", "credits": 37}},
                {"cycle": 1, "outputs": {"mode": "idle", "credits": 37}},
                {"cycle": 2, "outputs": {"mode": "active", "credits": 19}},
            ],
        })
        self.write(self.fixture_path, self.fixture)
        self.write(self.observation_path, self.observation)
        passing = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(passing["fixture"]["status"], "valid")
        self.assertEqual(passing["dut"]["status"], "pass")

        self.observation["cycles"][2]["outputs"]["credits"] = 18
        self.write(self.observation_path, self.observation)
        failing = rtl_check.verify(self.fixture_path, self.observation_path)
        self.assertEqual(failing["dut"]["status"], "fail")
        self.assertEqual(failing["dut"]["first_difference"], {
            "cycle": 2, "signal": "credits", "expected": 19, "observed": 18,
        })

    def test_cli_reads_parameterized_inputs_and_writes_result(self):
        output_path = self.root / "result.json"
        process = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "--fixture", str(self.fixture_path),
             "--observation", str(self.observation_path), "--output", str(output_path)],
            capture_output=True, text=True, check=False, encoding="utf-8",
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        report = json.loads(output_path.read_text(encoding="utf-8"))
        self.assertEqual(report["fixture"]["status"], "valid")
        self.assertEqual(report["dut"]["status"], "pass")
        self.assertIsNone(report["familiar_run_id"])


if __name__ == "__main__":
    unittest.main()
