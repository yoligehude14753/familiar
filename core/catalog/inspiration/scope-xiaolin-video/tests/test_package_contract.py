import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))


def load(name):
    spec = importlib.util.spec_from_file_location(name, PACKAGE / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


check_facts = load("check_facts")
narrate_say = load("narrate_say")


class PackageContractTests(unittest.TestCase):
    def test_run_evidence_matches_publish_state(self):
        catalog = json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))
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
        self.assertTrue((PACKAGE / "scripts/upstream/LICENSE").read_text(encoding="utf-8").startswith("MIT License"))

    def test_fixture_facts_pass_and_bar_matches_fdic(self):
        result = check_facts.check(PACKAGE / "fixtures/episode.json", PACKAGE / "fixtures/facts.json")
        self.assertTrue(result["ok"], result["problems"])
        facts = {f["id"]: f for f in json.loads((PACKAGE / "fixtures/facts.json").read_text(encoding="utf-8"))["facts"]}
        self.assertIn("$209.0 billion in total assets", facts["f2"]["quote"])

    def test_wrong_bar_value_is_rejected(self):
        ep = json.loads((PACKAGE / "fixtures/episode.json").read_text(encoding="utf-8"))
        ep["beats"][2]["stage"]["bars"][0]["value"] = 2100
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "episode.json"
            path.write_text(json.dumps(ep, ensure_ascii=False), encoding="utf-8")
            self.assertFalse(check_facts.check(path, PACKAGE / "fixtures/facts.json")["ok"])

    def test_cue_positions(self):
        clean, cues = narrate_say.strip_cues("先看，[[a]]三月十号。")
        self.assertEqual(clean, "先看，三月十号。")
        self.assertEqual(cues, {"a": 3})

    @unittest.skipUnless(all(shutil.which(c) for c in ("say", "ffmpeg", "ffprobe")), "macOS say and ffmpeg needed")
    def test_narration_feeds_upstream_timeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run([sys.executable, "-I", str(PACKAGE / "scripts/run_timeline.py"),
                                   "--episode", str(PACKAGE / "fixtures/episode.json"), "--facts", str(PACKAGE / "fixtures/facts.json"),
                                   "--assets", str(PACKAGE / "fixtures/assets.json"), "--host", str(PACKAGE / "fixtures/host.json"),
                                   "--art", str(PACKAGE / "fixtures/art"), "--out", tmp], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            tl = json.loads((Path(tmp) / "engine/public/timeline.json").read_text(encoding="utf-8"))
            self.assertEqual([b["id"] for b in tl["beats"]], ["b01", "b02", "b03", "b04", "b05"])
            self.assertEqual(tl["beats"][0]["end"], 2.4)
            timings = json.loads((Path(tmp) / "narration/timings.json").read_text(encoding="utf-8"))["beats"]
            for b in tl["beats"][1:]:
                self.assertAlmostEqual(b["end"] - b["start"], timings[b["id"]]["duration"] + 0.18, places=2)
            self.assertTrue(all(v["src"] for v in tl["assets"].values()))


if __name__ == "__main__":
    unittest.main()
