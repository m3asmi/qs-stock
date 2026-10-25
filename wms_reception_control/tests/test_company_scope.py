# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La fiche de contrôle ne vaut que pour une société logistique 3PL.

Une base peut porter une société d'un autre métier : ses réceptions se valident
comme avec Odoo seul, sans fiche de contrôle ni quarantaine. La société
principale de la base de test est cochée 3PL par l'installation de
``wms_security`` ; la société B créée ici ne l'est pas.
"""

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


# Même position que TestReceptionControl : sous les gardes de tous les modules
# installés (valeur déclarée, circuit d'approbation, scan).
@tagged("post_install", "-at_install")
class TestCompanyScope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_b = cls.env["res.company"].create(
            {"name": "Société B sans contrôle"}
        )
        cls.warehouse_b = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company_b.id)], limit=1
        )
        cls.owner = cls.env["res.partner"].create({"name": "Client Société B"})
        category = cls.env["wms.zone.category"].create(
            {"name": "Catégorie société B", "code": "SCOPE_CONTROL"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article société B contrôle",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )

    def _make_picking(self, picking_type):
        """Une réception de dix unités, sans valeur déclarée ni fiche.

        La société du type d'abord : les mouvements prennent la société
        courante."""
        company = picking_type.company_id | self.env.company
        return (
            self.env["stock.picking"]
            .with_context(allowed_company_ids=company.ids)
            .create(
                {
                    "picking_type_id": picking_type.id,
                    "owner_id": self.owner.id,
                    "move_ids": [
                        (
                            0,
                            0,
                            {
                                "product_id": self.product.id,
                                "product_uom_qty": 10.0,
                                "uom_id": self.product.uom_id.id,
                                "location_id": picking_type.default_location_src_id.id,
                                "location_dest_id": picking_type.default_location_dest_id.id,
                            },
                        )
                    ],
                }
            )
        )

    def test_b_receives_without_control_sheet(self):
        """Sur B, la réception se valide sans fiche de contrôle, et la
        marchandise entre dans le stock de l'entrepôt, hors quarantaine."""
        self.assertFalse(self.company_b.wms_3pl)
        picking = self._make_picking(self.warehouse_b.in_type_id)
        self.assertEqual(picking.company_id, self.company_b)
        picking.action_confirm()
        picking.move_ids._set_quantity_done(10.0)
        # Le propriétaire sur la ligne, comme dans les tests de réception : la
        # garde de wms_owner_accounting n'est pas l'objet ici.
        picking.move_ids.move_line_ids.owner_id = self.owner
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.wms_reception_control_ids)
        quants = self.env["stock.quant"].search(
            [
                ("product_id", "=", self.product.id),
                ("location_id.usage", "=", "internal"),
            ]
        )
        self.assertEqual(quants.location_id, self.warehouse_b.lot_stock_id)
        self.assertFalse(quants.location_id.wms_is_relay_zone)
        self.assertEqual(sum(quants.mapped("quantity")), 10.0)

    def test_a_still_requires_a_control_sheet(self):
        """Sur A, société 3PL, le refus de TestReceptionControl tient."""
        picking = self._make_picking(self.env.ref("stock.warehouse0").in_type_id)
        if "wms_valeur_declaree" in picking._fields:
            picking.wms_valeur_declaree = 500.0
        picking.action_confirm()
        picking.move_ids._set_quantity_done(10.0)
        picking.move_ids.move_line_ids.owner_id = self.owner
        with self.assertRaisesRegex(UserError, "fiche de contrôle"):
            picking.button_validate()
