# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une erreur de style casse toute la base : elle ne doit pas passer les tests.

Odoo compile les feuilles SCSS avec libsass à la génération des bundles. Une
feuille qui ne compile pas fait échouer le style de l'interface entière
(« Erreur de style. La compilation du style a échoué »), alors que l'install
et les tests Python passent. Constaté le 2026-09-23 : min(340px, 100vw - 16px)
évalué par libsass, unités incompatibles.
"""

import glob
import os

import sass

from odoo.tests.common import TransactionCase

REPO = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)


class TestScssCompiles(TransactionCase):
    def test_every_wms_stylesheet_compiles(self):
        sheets = sorted(
            glob.glob(
                os.path.join(REPO, "wms_*", "static", "src", "**", "*.scss"), recursive=True
            )
        )
        self.assertTrue(sheets, "aucune feuille SCSS trouvée")
        failures = []
        for path in sheets:
            with open(path, encoding="utf-8") as handle:
                try:
                    sass.compile(string=handle.read())
                except sass.CompileError as error:
                    failures.append(
                        "%s: %s" % (os.path.relpath(path, REPO), str(error).splitlines()[0])
                    )
        self.assertFalse(failures, "\n".join(failures))
