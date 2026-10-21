# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Un contrat ne porte qu'une ligne active d'entreposage, de manutention et de
couverture du risque : chacune compte les palettes du client, une seconde ligne
du même poste facturerait les mêmes palettes deux fois à la fin du mois."""

from psycopg2.errors import UniqueViolation

from odoo.exceptions import ValidationError
from odoo.tests import common, tagged
from odoo.tools import mute_logger

from .test_wms_3pl_billing import _wms_category_vals

PALLET_QTY_TYPES = ("wms_storage", "wms_handling", "wms_insurance")


@tagged("post_install", "-at_install")
class TestWmsContractLineUnique(common.TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({"name": "Unique Lines Client"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "3PL Service",
                "type": "service",
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(cls.env),
            }
        )
        # Un contrat qui facture la couverture du risque a un taux positif.
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "Unique Lines Contract",
                "partner_id": cls.partner.id,
                "wms_risk_coverage_rate": 1.0,
            }
        )

    def _new_contract(self):
        # Un autre client : un client n'a qu'un contrat de facturation actif.
        partner = self.env["res.partner"].create({"name": "Other Unique Lines Client"})
        return self.env["contract.contract"].create(
            {
                "name": "Other Unique Lines Contract",
                "partner_id": partner.id,
                "wms_risk_coverage_rate": 1.0,
            }
        )

    def _line_vals(self, qty_type, contract=None):
        return {
            "contract_id": (contract or self.contract).id,
            "product_id": self.product.id,
            "name": f"Line {qty_type}",
            "qty_type": qty_type,
            "quantity": 1.0,
            "price_unit": 1.0,
            "recurring_rule_type": "monthly",
            "recurring_interval": 1,
        }

    def _make_line(self, qty_type, contract=None):
        return self.env["contract.line"].create(self._line_vals(qty_type, contract))

    def test_second_active_line_refused(self):
        for qty_type in PALLET_QTY_TYPES:
            with self.subTest(qty_type=qty_type):
                self._make_line(qty_type)
                with self.assertRaises(ValidationError):
                    self._make_line(qty_type)

    def test_two_lines_in_one_create_refused(self):
        for qty_type in PALLET_QTY_TYPES:
            with self.subTest(qty_type=qty_type):
                contract = self._new_contract()
                with self.assertRaises(ValidationError):
                    self.env["contract.line"].create(
                        [self._line_vals(qty_type, contract)] * 2
                    )

    def test_cancelled_line_does_not_count(self):
        for qty_type in PALLET_QTY_TYPES:
            with self.subTest(qty_type=qty_type):
                first = self._make_line(qty_type)
                first.write({"is_canceled": True})
                second = self._make_line(qty_type)
                self.assertFalse(second.is_canceled)
                with self.assertRaises(ValidationError):
                    first.write({"is_canceled": False})

    def test_archived_contract_lines_count(self):
        """Archivé puis réactivé, le contrat ne porte toujours qu'une ligne."""
        for qty_type in PALLET_QTY_TYPES:
            with self.subTest(qty_type=qty_type):
                contract = self._new_contract()
                self._make_line(qty_type, contract)
                contract.active = False
                with self.assertRaises(ValidationError):
                    self._make_line(qty_type, contract)
                contract.active = True
                self.assertEqual(
                    len(
                        contract.contract_line_ids.filtered(
                            lambda line, qty_type=qty_type: line.qty_type == qty_type
                        )
                    ),
                    1,
                )

    def test_database_refuses_a_duplicate(self):
        """L'index unique tient même quand le contrôle Python est contourné,
        comme deux transactions concurrentes qui ne se voient pas."""
        self._make_line("wms_storage")
        other = self._make_line("wms_handling")
        self.env.flush_all()
        with mute_logger("odoo.sql_db"), self.assertRaises(UniqueViolation):
            with self.env.cr.savepoint():
                self.env.cr.execute(
                    "UPDATE contract_line SET qty_type = 'wms_storage' WHERE id = %s",
                    [other.id],
                )
        # Une ligne annulée reste hors de l'index.
        self.env.cr.execute(
            "UPDATE contract_line SET qty_type = 'wms_storage', is_canceled = TRUE"
            " WHERE id = %s",
            [other.id],
        )
        other.invalidate_recordset()

    def test_retyped_line_refused(self):
        self._make_line("wms_storage")
        other = self._make_line("wms_handling")
        with self.assertRaises(ValidationError):
            other.write({"qty_type": "wms_storage"})

    def test_one_line_per_type_and_per_contract_allowed(self):
        for qty_type in PALLET_QTY_TYPES:
            self._make_line(qty_type)
        other_contract = self._new_contract()
        for qty_type in PALLET_QTY_TYPES:
            self._make_line(qty_type, other_contract)
        active = self.env["contract.line"].search(
            [
                ("contract_id", "in", (self.contract | other_contract).ids),
                ("qty_type", "in", PALLET_QTY_TYPES),
                ("is_canceled", "=", False),
            ]
        )
        self.assertEqual(len(active), 6)

    def test_contract_copy_keeps_its_lines(self):
        for qty_type in PALLET_QTY_TYPES:
            self._make_line(qty_type)
        partner = self.env["res.partner"].create({"name": "Copied Lines Client"})
        copy = self.contract.copy({"partner_id": partner.id})
        self.assertEqual(
            sorted(
                copy.contract_line_ids.filtered(
                    lambda line: line.qty_type in PALLET_QTY_TYPES
                ).mapped("qty_type")
            ),
            sorted(PALLET_QTY_TYPES),
        )
