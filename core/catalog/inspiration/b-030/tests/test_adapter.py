# Ensure missing source material cannot pass the real H3 manifest reader.
# Run: python3 -I -B -m unittest discover -s tests
# Requires H3_HYPERFRAMES_EDIT only for the real source failure-boundary test.
import importlib.util
import json
import os
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('h3_adapter', ROOT / 'scripts/h3_edit.py')
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


class MontageBoundaries(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('H3_HYPERFRAMES_EDIT'), 'configured source required')
    def test_catalog_is_not_a_clip_manifest(self):
        # This is not a fake video fixture: real source must reject absent clips.
        with self.assertRaisesRegex(Exception, 'at least one clip'):
            adapter.inspect(Path(os.environ['H3_HYPERFRAMES_EDIT']), ROOT / 'catalog.json')

    def test_cli_exposes_no_render(self):
        text = (ROOT / 'scripts/h3_edit.py').read_text(encoding="utf-8")
        self.assertNotIn('module.prepare(', text)
        self.assertNotIn('module.run(', text)


if __name__ == '__main__':
    unittest.main()
