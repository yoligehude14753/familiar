import json
from pathlib import Path
import subprocess
import sys
import unittest


PACKAGE = Path(__file__).resolve().parents[1]


class PackageContractTests(unittest.TestCase):
    def test_public_fixture_and_run_evidence_are_consistent(self):
        catalog = json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(catalog["entry"]["id"], PACKAGE.name)
        self.assertEqual(catalog["entry"]["name"], "芯片架构比较器")
        for item in catalog["fixture"]["files"]:
            self.assertTrue((PACKAGE / item["path"]).is_file(), item["path"])
        evidence, media = catalog["evidence"], catalog["media"]
        if catalog["entry"]["publish_state"] == "published":
            # Published only after a Core-verified Familiar run with its own recording.
            self.assertTrue(evidence["verified"])
            self.assertTrue(evidence["run_id"].startswith("insrun_"))
            self.assertEqual(media["recording_kind"], "actual_run")
            self.assertEqual(media["run_id"], evidence["run_id"])
            run = json.loads((PACKAGE / evidence["run_record"]).read_text(encoding="utf-8"))
            self.assertEqual(run["run_id"], evidence["run_id"])
            self.assertTrue(run["outputs"])
        else:
            self.assertEqual(catalog["entry"]["publish_state"], "package_ready")
            self.assertIsNone(media)
            self.assertIsNone(evidence["run_id"])
            self.assertFalse(evidence["verified"])

    def test_cli_requires_an_explicit_input_file(self):
        result = subprocess.run(
            [sys.executable, str(PACKAGE / "scripts/compare_architectures.py")],
            capture_output=True,
            text=True,
            check=False, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--input", result.stderr)


if __name__ == "__main__":
    unittest.main()
