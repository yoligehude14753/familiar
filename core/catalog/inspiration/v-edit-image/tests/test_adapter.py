# Check the edit adapter fails closed without a real editor and the checker rejects edits that leak outside the region.
# Run: python3 -I -B -m unittest discover -s tests   (needs Pillow)
# No model calls: the "model output" here is a hand-made recolor used only to exercise check_edit.py.
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQ = ROOT / "fixtures/demo/edit-request.json"
SRC = ROOT / "fixtures/demo/still-life.png"


class EditBoundaries(unittest.TestCase):
    def test_unreachable_editor_is_blocked_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "edit"
            r = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/edit_image.py"), "--request", str(REQ), "--image", str(SRC),
                                "--out", str(out), "--comfy", "http://127.0.0.1:1"], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 3)
            self.assertEqual(json.loads(r.stdout)["status"], "blocked")
            self.assertFalse(out.exists())

    def test_checker_rejects_change_outside_region(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("needs Pillow")
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            im = Image.open(SRC).convert("RGB")
            leaked = im.point(lambda v: min(255, v + 20))
            leaked.save(t / "edited.png")
            leaked.save(t / "model-output.png")
            (t / "edit-record.json").write_text(json.dumps({"prompt_id": "test", "model_output_sha256": "0" * 64,
                                                             "source_sha256": json.loads(REQ.read_text(encoding="utf-8"))["source_sha256"]}), encoding="utf-8")
            r = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/check_edit.py"), "--source", str(SRC), "--request", str(REQ),
                                "--edit", str(t)], capture_output=True, text=True, encoding="utf-8")
            report = json.loads(r.stdout)
            self.assertEqual(r.returncode, 1)
            self.assertFalse(report["checks"]["outside_region_pixel_identical"])


if __name__ == "__main__":
    unittest.main()
