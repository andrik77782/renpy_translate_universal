import subprocess
import sys
import unittest

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT


class SmokeScriptTests(unittest.TestCase):
    def test_smoke_script(self):
        completed = subprocess.run(
            [sys.executable, "-B", "tools/smoke_test.py", "--no-unittest"],
            cwd=ROOT, capture_output=True, text=True, timeout=180)
        self.assertEqual(
            completed.returncode, 0,
            f"stdout={completed.stdout!r}, stderr={completed.stderr!r}")
        self.assertIn("SMOKE: OK", completed.stdout)


if __name__ == "__main__":
    unittest.main()
