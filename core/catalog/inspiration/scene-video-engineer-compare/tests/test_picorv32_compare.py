import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("run_picorv32_compare", PACKAGE / "scripts/run_picorv32_compare.py")
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)
EXPECTED = json.loads((PACKAGE / "fixtures/expected-result.json").read_text(encoding="utf-8"))


class LoopCycleParserTests(unittest.TestCase):
    def test_constant_period_is_measured(self):
        log = "\n".join(f"write cycle={100 + 30 * i} addr=0x000003fc data=0x{i:08x}" for i in range(6))
        self.assertEqual(RUNNER.loop_cycles(log), (30, 6))

    def test_wrong_counter_value_is_a_functional_failure(self):
        log = "\n".join(f"write cycle={100 + 30 * i} addr=0x000003fc data=0x{i ^ 1:08x}" for i in range(6))
        with self.assertRaisesRegex(RuntimeError, "functional mismatch"):
            RUNNER.loop_cycles(log)

    def test_too_few_writes_blocks(self):
        with self.assertRaisesRegex(RuntimeError, "fewer than four"):
            RUNNER.loop_cycles("write cycle=1 addr=0x000003fc data=0x00000000")


@unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "Icarus Verilog not installed")
class EndToEndTests(unittest.TestCase):
    def test_fixture_matches_independent_expected_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = RUNNER.build(Path(tmp))
            result = json.loads((Path(tmp) / "compare-result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["loop_cycles"], EXPECTED["loop_cycles"])
        self.assertEqual(summary["pareto_front_ids"], EXPECTED["pareto_front_ids"])
        self.assertEqual(summary["infeasible"], ["large"])
        large = next(row for row in result["candidate_results"] if row["id"] == "large")
        self.assertEqual(large["constraint_violations"][0]["actual"], 2019.0)

    def test_saved_local_run_matches_expected(self):
        saved = json.loads((PACKAGE / "references/local-run/compare-result.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["pareto_front_ids"], EXPECTED["pareto_front_ids"])


if __name__ == "__main__":
    unittest.main()
