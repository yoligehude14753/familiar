import importlib.util
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).parents[1] / "scripts" / "prepare_brief.py"
spec = importlib.util.spec_from_file_location("prepare_brief", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class BriefTest(unittest.TestCase):
    def test_missing_claim_evidence_blocks_storyboard(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            path = Path(tmp) / "brief.json"
            path.write_text('{"audience":"buyers","promise":"fast","duration_seconds":30,"aspect_ratio":"16:9","claims":[{"text":"works"}]}', encoding="utf-8")
            result = module.inspect(path)
        self.assertFalse(result["ready_for_storyboard"])
        self.assertEqual(result["production_status"], "not_run")

    def test_inspection_does_not_claim_production(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            path = Path(tmp) / "brief.json"
            path.write_text('{"audience":"buyers","promise":"fast","duration_seconds":30,"aspect_ratio":"16:9","claims":[{"text":"works","evidence":"spec.pdf#p2"}]}', encoding="utf-8")
            result = module.inspect(path)
        self.assertTrue(result["ready_for_storyboard"])
        self.assertEqual(result["production_status"], "not_run")


if __name__ == "__main__":
    unittest.main()
