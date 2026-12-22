# Check missing CAD source and input errors before kernel execution.
# Run: python3 -I -B -m unittest discover -s tests
# Does not create geometry or call the CAD kernel.
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CadBoundaries(unittest.TestCase):
    def test_missing_source_is_blocked(self):
        result = subprocess.run([sys.executable, '-I', '-B', str(ROOT / 'scripts/check_step.py'),
                                 str(ROOT / 'absent.step'), '--cadgenbench-src', str(ROOT / 'absent-source')],
                                capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 2)
        self.assertIn('configured source', result.stderr)


if __name__ == '__main__':
    unittest.main()
