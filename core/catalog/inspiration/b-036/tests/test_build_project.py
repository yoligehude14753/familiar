import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("build_project", ROOT / "scripts" / "build_project.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
FONT = ROOT / "fixtures/fonts/NotoSansCJKsc-Bold-promo-subset.ttf"


class BuildProjectTest(unittest.TestCase):
    def test_fixture_builds_project_with_cited_shots(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = module.build(ROOT / "fixtures/brief.json", FONT, Path(tmp) / "p")
            self.assertEqual(result["size"], [1920, 1080])
            shots = json.loads((Path(tmp) / "p/shot-list.json").read_text(encoding="utf-8"))["shots"]
            self.assertEqual([(s["start"], s["duration"]) for s in shots], [(0, 4), (4, 4), (8, 2)])
            self.assertTrue(all(s["evidence"] for s in shots))
            page = (Path(tmp) / "p/index.html").read_text(encoding="utf-8")
            self.assertIn('data-duration="10"', page)
            self.assertIn("1.1 kg，一手拎走", page)
            self.assertTrue((Path(tmp) / "p/assets/01-main.jpg").is_file())

    def test_rejects_gap_in_shots(self):
        data = json.loads((ROOT / "fixtures/brief.json").read_text(encoding="utf-8"))
        data["shots"][1]["start"] = 5
        with tempfile.TemporaryDirectory() as tmp:
            brief = Path(tmp) / "brief.json"
            brief.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError):
                module.build(brief, FONT, Path(tmp) / "p")

    def test_rejects_forbidden_word(self):
        data = json.loads((ROOT / "fixtures/brief.json").read_text(encoding="utf-8"))
        data["claims"][0]["text"] = "最轻的椅子"
        with tempfile.TemporaryDirectory() as tmp:
            brief = Path(tmp) / "brief.json"
            brief.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError):
                module.build(brief, FONT, Path(tmp) / "p")


if __name__ == "__main__":
    unittest.main()
