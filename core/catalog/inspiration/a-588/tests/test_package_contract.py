# Keep catalog run evidence consistent with the package's publish state.
# Run: uv run --project core pytest -q --import-mode=importlib core/catalog/inspiration/a-588/tests
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).parents[1]


class PackageContract(unittest.TestCase):
    def test_run_evidence_matches_publish_state(self):
        catalog = json.loads((ROOT / 'catalog.json').read_text(encoding='utf-8'))
        evidence, media = catalog['evidence'], catalog['media']
        if catalog['entry']['publish_state'] == 'published':
            # Published only after a Core-verified Familiar run with its own recording.
            self.assertTrue(evidence['verified'])
            self.assertTrue(evidence['run_id'].startswith('insrun_'))
            self.assertEqual(media['recording_kind'], 'actual_run')
            self.assertEqual(media['run_id'], evidence['run_id'])
            run = json.loads((ROOT / evidence['run_record']).read_text(encoding='utf-8'))
            self.assertEqual(run['run_id'], evidence['run_id'])
            names = {o['file']['name'] for o in run['outputs']}
            self.assertIn('goodnight-128.gif', names)
            status = json.loads((ROOT / 'references/production-status.json').read_text(encoding='utf-8'))
            self.assertEqual(status['familiar_run']['run_id'], evidence['run_id'])
        else:
            self.assertIn(catalog['entry']['publish_state'], ('package_ready', 'showcase'))
            self.assertTrue(media is None or (media['recording_kind'] == 'illustrative' and media['run_id'] is None))
            self.assertIsNone(evidence['run_id'])
        for item in catalog['fixture']['files']:
            self.assertTrue((ROOT / item['path']).is_file(), item['path'])


if __name__ == '__main__':
    unittest.main()
