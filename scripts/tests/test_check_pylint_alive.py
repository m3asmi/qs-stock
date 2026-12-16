"""The silent-gate guard judges what pylint prints, with a stand-in pylint: the interpreter of the
unit tests does not hold the plugin. The real pylint meets the guard in the pylint-odoo-alive hook.
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "check_pylint_alive.py"
REPORTS = (
    "m.py:1:0: E8103: SQL injection risk (sql-injection)\n"
    "m.py:2:0: E8102: Use of cr.commit() directly (invalid-commit)\n"
    'm.py:3:0: W8106: Missing `super` call in "write" method. (method-required-super)\n'
)


class TestCheckPylintAlive(unittest.TestCase):
    def _guard(self, printed=None, code=0):
        """The guard, on a stand-in pylint that prints `printed`; None: no pylint at all."""
        with tempfile.TemporaryDirectory() as folder:
            env = {**os.environ, "PYTHONPATH": folder}
            if printed is not None:
                stand_in = pathlib.Path(folder, "pylint")
                stand_in.mkdir()
                (stand_in / "__main__.py").write_text(
                    f"import sys\nsys.stdout.write({printed!r})\nsys.exit({code})\n",
                    encoding="utf-8",
                )
            return subprocess.run(
                [sys.executable, "-B", str(SCRIPT)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

    def test_every_defect_reported_passes(self):
        # A report alone is no failure: pylint's exit status is not 0 when it reports.
        self.assertEqual(self._guard(REPORTS, code=18).returncode, 0)

    def test_pylint_stopping_fails_though_every_defect_is_reported(self):
        # The exit status is a bit mask: 1 is a fatal message, 32 a usage error.
        for code in (1, 32, 19):
            with self.subTest(code=code):
                result = self._guard(REPORTS, code=code)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"pylint stopped with exit status {code}", result.stderr)

    def test_silent_pylint_fails(self):
        result = self._guard("Your code has been rated at 10.00/10\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("sql-injection, invalid-commit, method-required-super", result.stderr)

    def test_one_defect_not_reported_fails(self):
        result = self._guard(REPORTS.replace("(invalid-commit)", ""), code=18)
        self.assertEqual(result.returncode, 1)
        self.assertIn(": invalid-commit not reported", result.stderr)

    def test_no_pylint_fails(self):
        if subprocess.run(
            [sys.executable, "-c", "import pylint"], capture_output=True, check=False
        ).returncode == 0:
            self.skipTest("this interpreter holds pylint")
        self.assertEqual(self._guard().returncode, 1)


if __name__ == "__main__":
    unittest.main()
