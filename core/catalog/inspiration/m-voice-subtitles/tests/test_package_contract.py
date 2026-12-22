import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('voice_subtitles', PACKAGE / 'scripts/voice_subtitles.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class PackageContractTests(unittest.TestCase):
    def test_run_evidence_matches_publish_state(self):
        catalog = json.loads((PACKAGE / 'catalog.json').read_text(encoding="utf-8"))
        evidence, media = catalog['evidence'], catalog['media']
        if catalog['entry']['publish_state'] == 'published':
            # Published only after a Core-verified Familiar run with its own recording.
            self.assertTrue(evidence['verified'])
            self.assertTrue(evidence['run_id'].startswith('insrun_'))
            self.assertEqual(media['recording_kind'], 'actual_run')
            self.assertEqual(media['run_id'], evidence['run_id'])
            run = json.loads((PACKAGE / evidence['run_record']).read_text(encoding="utf-8"))
            self.assertEqual(run['run_id'], evidence['run_id'])
            self.assertTrue(run['outputs'])
        else:
            self.assertIn(catalog['entry']['publish_state'], ('package_ready', 'showcase'))
            self.assertTrue(media is None or (media['recording_kind'] == 'illustrative' and media['run_id'] is None))
            self.assertIsNone(evidence['run_id'])
        for item in catalog['fixture']['files']:
            self.assertTrue((PACKAGE / item['path']).is_file(), item['path'])

    def test_plan_rejects_punctuated_subtitle(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / 'plan.json'
            shutil.copy(PACKAGE / 'fixtures/pics/pic1-open.png', Path(tmp) / 'p.png')
            plan.write_text(json.dumps({'lines': [{'pic': 'p.png', 'text': '你好，世界'}]}, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError):
                mod.load_plan(plan)

    def test_fixture_plan_loads(self):
        _plan, lines, music = mod.load_plan(PACKAGE / 'fixtures/narration.json')
        self.assertEqual(len(lines), 7)
        self.assertTrue(music.is_file())

    @unittest.skipUnless(all(shutil.which(c) for c in ('ffmpeg', 'ffprobe', 'say')), 'ffmpeg and macOS say needed')
    def test_end_to_end_build_and_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = subprocess.run([sys.executable, '-I', str(PACKAGE / 'scripts/voice_subtitles.py'),
                                    '--plan', str(PACKAGE / 'fixtures/narration.json'),
                                    '--font', str(PACKAGE / 'fixtures/NotoSansCJKsc-Regular-voice-subset.ttf'),
                                    '--output-dir', tmp, '--name', 'onboarding-excerpt'], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            report = json.loads(build.stdout)
            cues = json.loads((Path(tmp) / 'timeline.json').read_text(encoding="utf-8"))['cues']
            self.assertEqual(cues[0]['start'], 1.0)
            self.assertAlmostEqual(cues[4]['start'] - cues[3]['end'], 1.2, places=3)
            self.assertAlmostEqual(cues[1]['start'] - cues[0]['end'], 0.25, places=3)
            self.assertAlmostEqual(report['total'], cues[-1]['end'] + 1.5, places=3)
            check = subprocess.run([sys.executable, '-I', str(PACKAGE / 'scripts/check_output.py'),
                                    '--plan', str(PACKAGE / 'fixtures/narration.json'), '--output-dir', tmp],
                                   capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(check.returncode, 0, check.stdout)


if __name__ == '__main__':
    unittest.main()
