# Check real-print preparation rejects incomplete input and unsafe paths.
# Run: python3 -I -B -m unittest discover -s tests
# Protocol tests plus the recorded local slice. None of this is printer execution evidence.
import hashlib
import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('prepare_job', ROOT / 'scripts/prepare_job.py')
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


class PrintBoundaries(unittest.TestCase):
    def test_no_materials_no_preparation(self):
        with self.assertRaisesRegex(ValueError, 'Missing print preparation fields'):
            adapter.prepare({})

    def test_external_model_rejected(self):
        # A malformed protocol request, not a model fixture or simulated job.
        data = dict(model='../outside.stl', unit='mm', printer_model='unspecified',
                    material='unspecified', slicer_profile='unspecified', authorization_scope='none')
        with self.assertRaisesRegex(ValueError, 'package-relative'):
            adapter.prepare(data)


    def test_fixture_model_geometry_is_read_without_slicing(self):
        record = adapter.prepare(json.loads((ROOT / 'fixtures/print-request.json').read_text(encoding="utf-8")))
        self.assertTrue(record['geometry_checked'])
        self.assertEqual(record['triangles'], 444)
        self.assertTrue(record['extents_match_request'])
        self.assertFalse(record['submitted'])
        self.assertEqual(record['device_status'], 'unknown')

    def test_recorded_slice_matches_request_and_never_submits(self):
        run = json.loads((ROOT / 'references/local-run/prepare-job-stdout.json').read_text(encoding="utf-8"))
        self.assertEqual(run['stage'], 'sliced_awaiting_confirmation')
        self.assertEqual(run['slicer_exit_code'], 0)
        self.assertFalse(run['submitted'])
        status = run['slice_status']
        self.assertFalse(status['outside_plate'])
        self.assertFalse(status['support_used'])
        self.assertTrue(status['gcode_md5_matches'])
        self.assertEqual(status['gcode_config']['printer_model'], 'Bambu Lab A1')
        self.assertEqual(status['gcode_config']['curr_bed_type'], 'Textured PEI Plate')
        self.assertEqual(status['filament']['type'], 'PETG')
        project = ROOT / 'references/local-run/slice-t18/slice/job.3mf'
        self.assertEqual(hashlib.sha256(project.read_bytes()).hexdigest(), run['project_3mf_sha256'])
        self.assertEqual(adapter.read_slice_status(project), status)

    def test_catalog_never_claims_a_device_run(self):
        # No printer run exists, so whatever state the package is in, it must not claim one.
        catalog = json.loads((ROOT / 'catalog.json').read_text(encoding="utf-8"))
        self.assertNotIn(catalog['entry']['publish_state'], ('demo_verified', 'published'))
        self.assertIsNone(catalog['evidence']['run_id'])
        self.assertIsNone(catalog['media'])


if __name__ == '__main__':
    unittest.main()
