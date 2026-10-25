# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La valeur déclarée ne vaut que pour une société logistique 3PL.

Une base peut porter une société d'un autre métier : ses réceptions se
confirment et se valident comme avec Odoo seul, sans valeur déclarée, et le
relevé des réceptions bloquées ne les cite pas. La société principale de la
base de test est cochée 3PL par l'installation de ``wms_security`` ; la société
B créée ici ne l'est pas.
"""

from datetime import timedelta

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, tagged


# post_install : la société B doit passer sous les gardes de tous les modules
# installés (fiche de contrôle, circuit d'approbation, scan), pas seulement
# sous celle-ci.
@tagged("post_install", "-at_install")
class TestCompanyScope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B hors 3PL"})
        cls.warehouse_b = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company_b.id)], limit=1
        )
        cls.client = cls.env["res.partner"].create({"name": "Client Société B"})
        category = cls.env["wms.zone.category"].create(
            {"name": "Catégorie société B", "code": "SCOPE_VALUATION"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article société B",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )

    def _receipt(self, picking_type, **extra):
        """Une réception sans valeur déclarée, attendue avant-hier."""
        vals = {
            "picking_type_id": picking_type.id,
            "partner_id": self.client.id,
            "owner_id": self.client.id,
            "scheduled_date": fields.Datetime.now() - timedelta(days=2),
            "wms_valeur_declaree": 0.0,
            "move_ids": [
                (
                    0,
                    0,
                    {
                        "product_id": self.product.id,
                        "product_uom_qty": 1.0,
                        "uom_id": self.product.uom_id.id,
                        "location_id": picking_type.default_location_src_id.id,
                        "location_dest_id": picking_type.default_location_dest_id.id,
                    },
                )
            ],
        }
        vals.update(extra)
        # La société du type d'abord : les mouvements prennent la société
        # courante.
        company = picking_type.company_id
        return (
            self.env["stock.picking"]
            .with_context(allowed_company_ids=(company | self.company_a).ids)
            .create(vals)
        )

    def test_the_flag_is_set_on_a_only(self):
        self.assertTrue(self.company_a.wms_3pl)
        self.assertFalse(self.company_b.wms_3pl)
        self.assertTrue(self.warehouse_b)

    def test_b_receives_without_declared_value(self):
        """Sur B, une réception sans valeur se confirme et se valide."""
        picking = self._receipt(self.warehouse_b.in_type_id)
        self.assertEqual(picking.company_id, self.company_b)
        picking.action_confirm()
        picking.action_assign()
        for line in picking.move_line_ids:
            line.quantity = 1.0
            # Le propriétaire sur la ligne, comme dans les autres tests de
            # réception : la garde de wms_owner_accounting n'est pas l'objet ici.
            line.owner_id = self.client
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.wms_valeur_declaree)

    def test_the_digest_ignores_b(self):
        """Le relevé des réceptions bloquées ne cite que celles d'une société
        3PL : une réception de B sans valeur n'y figure pas, celle de A oui."""
        receipt_b = self._receipt(self.warehouse_b.in_type_id)
        receipt_a = self._receipt(self.env.ref("stock.picking_type_in"))
        missing = self.env["stock.picking"]._wms_missing_value_pickings()
        self.assertNotIn(receipt_b, missing)
        self.assertIn(receipt_a, missing)

    def test_a_still_refuses_a_reception_without_value(self):
        picking = self._receipt(self.env.ref("stock.picking_type_in"))
        self.assertEqual(picking.company_id, self.company_a)
        with self.assertRaisesRegex(ValidationError, "valeur déclarée"):
            picking.action_confirm()
