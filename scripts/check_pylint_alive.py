#!/usr/bin/env python3
"""Fail when pylint-odoo no longer reports: a gate that says nothing must not read as a pass.

The rcfile of the repository can silence the plugin without an error: pylint-odoo 9.1.0 drops every
message of its own when `valid-odoo-versions` holds one version above 17.0, and the hook then
answers Passed on any code (2026-10-06 to 2026-10-31, in all the QS repositories). So this runs
that rcfile on a throwaway addon holding known defects, one per check below, and fails unless each
is reported. Nothing is written to the repository. A pylint that cannot run reports nothing, and
fails too; one that stops on a fatal error after reporting fails by its exit status. An optional
argument names another rcfile.

Run by the pylint-odoo-alive hook of .pre-commit-config.yaml, in the environment of the pylint_odoo
hook: the only one here that holds the plugin.
"""
import pathlib
import subprocess
import sys
import tempfile

RCFILE = pathlib.Path(__file__).resolve().parent.parent / ".pylintrc"
EXPECTED = ("sql-injection", "invalid-commit", "method-required-super")
# Bits of pylint's exit status: 1 a fatal message, 32 a usage error. The others: it reported.
STOPPED = 1 | 32
MANIFEST = """{
    "name": "QS sentinel",
    "version": "20.0.1.0.0",
    "author": "Qamar Soft",
    "license": "LGPL-3",
}
"""
MODEL = '''from odoo import models


class ResPartner(models.Model):
    _inherit = "res.partner"

    def _qs_sentinel(self, value):
        self.env.cr.execute("select %s" % value)
        self.env.cr.commit()

    def write(self, vals):
        return True
'''


def run_pylint(rcfile):
    """Exit status and output of pylint on the throwaway addon, from its own folder: no repository
    around it."""
    with tempfile.TemporaryDirectory() as folder:
        models = pathlib.Path(folder, "qs_sentinel", "models")
        models.mkdir(parents=True)
        (models.parent / "__manifest__.py").write_text(MANIFEST, encoding="utf-8")
        (models.parent / "__init__.py").write_text("", encoding="utf-8")
        (models / "__init__.py").write_text("", encoding="utf-8")
        (models / "sentinel.py").write_text(MODEL, encoding="utf-8")
        target = "qs_sentinel/models/sentinel.py"
        result = subprocess.run(
            [sys.executable, "-m", "pylint", f"--rcfile={rcfile}", target],
            cwd=folder,
            capture_output=True,
            text=True,
            check=False,
        )
    return result.returncode, result.stdout + result.stderr


def main(argv):
    rcfile = pathlib.Path(argv[1]).resolve() if len(argv) > 1 else RCFILE
    status, output = run_pylint(rcfile)
    missing = ", ".join(check for check in EXPECTED if f"({check})" not in output)
    if missing:
        return f"pylint-odoo is silent with {rcfile}: {missing} not reported\n{output[-2000:]}"
    if status & STOPPED:
        return f"pylint stopped with exit status {status} on {rcfile}\n{output[-2000:]}"
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
