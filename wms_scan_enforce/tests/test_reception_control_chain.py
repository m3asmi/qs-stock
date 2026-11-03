# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Les extensions de wms_scan_enforce passent au-dessus des définitions de
wms_reception_control, quel que soit l'ordre d'installation.

wms_reception_control définit ``_wms_scanned_destination`` et
``_wms_align_expected_moves_on_control`` sans super() ; wms_scan_enforce les
étend avec super(). Installé après, sans en dépendre, wms_reception_control
posait sa définition au-dessus : le refus d'une palette non prouvée à
l'emplacement de sa fiche sautait, et l'emplacement scanné n'était plus lu.
"""

from odoo.tests.common import TransactionCase

METHODS = ("_wms_scanned_destination", "_wms_align_expected_moves_on_control")


class TestReceptionControlChain(TransactionCase):
    def _definers(self, name):
        """Les modules qui définissent ``name``, du plus haut au plus bas."""
        return [
            klass.__module__.split(".")[2]
            for klass in type(self.env["stock.picking"]).__mro__
            if name in vars(klass) and klass.__module__.startswith("odoo.addons.")
        ]

    def test_scan_enforce_extends_reception_control_from_above(self):
        for name in METHODS:
            with self.subTest(method=name):
                definers = self._definers(name)
                self.assertEqual(definers[0], "wms_scan_enforce", definers)
                self.assertIn("wms_reception_control", definers)
                self.assertLess(
                    definers.index("wms_scan_enforce"),
                    definers.index("wms_reception_control"),
                    definers,
                )

    def test_scan_enforce_depends_on_reception_control(self):
        module = self.env["ir.module.module"].search([("name", "=", "wms_scan_enforce")])
        self.assertIn(
            "wms_reception_control", module.dependencies_id.mapped("name")
        )
