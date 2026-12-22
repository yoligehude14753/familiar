import json
import subprocess
import sys
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]


class PackageContractTests(unittest.TestCase):
    def test_fixture_is_upstream_picorv32(self):
        catalog = json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(catalog["entry"]["id"], PACKAGE.name)
        paths = {f["path"] for f in catalog["fixture"]["files"]}
        self.assertIn("fixtures/rtl/picorv32.v", paths)
        self.assertTrue(all((PACKAGE / p).is_file() for p in paths))

    def test_accept_rejects_transition_not_in_rtl(self):
        import shutil, tempfile
        if not (shutil.which("iverilog") and shutil.which("vvp")):
            self.skipTest("needs Icarus Verilog")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "fsm.json"
            r = subprocess.run([sys.executable, "-I", str(PACKAGE / "scripts/extract_fsm.py"), "--rtl", str(PACKAGE / "fixtures/rtl/picorv32.v"),
                                "--testbench", str(PACKAGE / "fixtures/rtl/testbench_ez.v"), "--out", str(out)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            doc = json.loads(out.read_text(encoding="utf-8"))
            observed = {(e["from"], e["to"]) for e in doc["simulation"]["observed_transitions"]}
            static = {(e["from"], e["to"]) for e in doc["fsm"]["transitions"]}
            self.assertTrue(observed <= static)
            self.assertEqual(doc["simulation"]["instruction_paths"]["j"], [["fetch"]])

    def test_adapter_requires_actual_rtl_and_testbench(self):
        result = subprocess.run([sys.executable, str(PACKAGE / "scripts/run_rtl_testbench.py")],
                                capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--design", result.stderr)
        self.assertIn("--testbench", result.stderr)


if __name__ == "__main__":
    unittest.main()
