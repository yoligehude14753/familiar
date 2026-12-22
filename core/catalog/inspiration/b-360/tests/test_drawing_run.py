# Check the b-360 fixture against independent arithmetic and the recorded STEP/DXF run.
# Run: python3 -I -B -m unittest discover -s tests (or via pytest).
# Reads saved outputs only. The STEP file is checked as text, the kernel is not called here.
import hashlib
import json
import math
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'references/local-run/nema17-plate'


class DrawingRun(unittest.TestCase):
    def setUp(self):
        self.spec = json.loads((ROOT / 'fixtures/nema17-mount-plate.json').read_text(encoding="utf-8"))
        self.check = json.loads((RUN / 'check.json').read_text(encoding="utf-8"))

    def test_independent_volume_and_hole_table(self):
        f = self.spec['features']
        t = f['plate']['thickness']
        holes = [f['pilot_clearance_hole']['diameter']] + [f['motor_screw_holes']['diameter']] * 4 \
            + [f['frame_slots_holes']['diameter']] * 2
        volume = 60 * 60 * t - sum(math.pi * (d / 2) ** 2 * t for d in holes)
        self.assertAlmostEqual(self.check['step_check']['volume_mm3'], volume, places=2)
        found = self.check['step_check']['holes_found']
        self.assertEqual(len(found), 7)
        screws = sorted((x, y) for x, y, d in found if d == 3.4)
        self.assertEqual(screws, [(-15.5, -15.5), (-15.5, 15.5), (15.5, -15.5), (15.5, 15.5)])
        self.assertEqual(sorted(x for x, y, d in found if d == 5.5), [-24.0, 24.0])

    def test_run_passed_and_outputs_match_hashes(self):
        self.assertEqual(self.check['status'], 'passed')
        self.assertTrue(self.check['step_check']['valid'])
        self.assertEqual(self.check['step_check']['solids'], 1)
        self.assertEqual(self.check['step_check']['bbox_mm'], [60.0, 60.0, 5.0])
        self.assertEqual(self.check['dxf_check']['units'], 4)  # 4 = millimetres in DXF $INSUNITS
        self.assertTrue(self.check['dxf_check']['hole_circles_present'])
        for name, digest in self.check['outputs_sha256'].items():
            self.assertEqual(hashlib.sha256((RUN / name).read_bytes()).hexdigest(), digest, name)

    def test_required_dimensions_are_annotated(self):
        values = sorted(d['value_mm'] for d in self.check['dimensions'])
        self.assertEqual(values, [3.4, 5.5, 22.5, 31.0, 31.0, 48.0, 60.0, 60.0])

    def test_step_is_a_real_exchange_file(self):
        head = (RUN / 'nema17-mount-plate.step').read_text(errors='replace', encoding="utf-8")[:2000]
        self.assertTrue(head.startswith('ISO-10303-21;'))
        self.assertIn('FILE_SCHEMA', head)

    def test_catalog_ready_without_run_claims(self):
        catalog = json.loads((ROOT / 'catalog.json').read_text(encoding="utf-8"))
        self.assertEqual(catalog['entry']['publish_state'], 'package_ready')
        self.assertIsNone(catalog['evidence']['run_id'])
        self.assertIsNone(catalog['media'])


if __name__ == '__main__':
    unittest.main()
