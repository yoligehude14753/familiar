import importlib.util
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspect_project.py"
spec = importlib.util.spec_from_file_location("inspect_project", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ProjectInspectionTest(unittest.TestCase):
    def test_detects_declared_project_without_rendering(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            root = Path(tmp)
            (root / "package.json").write_text('{"name":"x","dependencies":{"remotion":"4.0.0"},"scripts":{"render":"remotion render"}}', encoding="utf-8")
            (root / "package-lock.json").write_text('{}', encoding="utf-8")
            result = module.inspect(root)
        self.assertEqual(result["status"], "remotion_project_detected")
        self.assertFalse(result["rendered"])

    def test_non_remotion_project_is_not_detected(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            root = Path(tmp)
            (root / "package.json").write_text('{"name":"x","scripts":{"render":"node render.js"}}', encoding="utf-8")
            result = module.inspect(root)
        self.assertEqual(result["status"], "remotion_not_detected")
        self.assertIsNone(result["familiar_run_id"])


if __name__ == "__main__":
    unittest.main()
