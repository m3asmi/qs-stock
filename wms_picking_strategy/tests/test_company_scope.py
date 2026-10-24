# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La réservation par client ne vaut que dans une société logistique 3PL.

Une société de la même base qui n'est pas cochée ``res.company.wms_3pl``
réserve ses sorties comme Odoo seul : sans client, ou sur le stock d'un autre
propriétaire. La société principale de la base de test, cochée par le
``post_init_hook`` de ``wms_security``, garde le refus.
"""

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


# Même position que les autres tests de ce module (voir test_wms_picking_strategy).
@tagged("at_install", "-post_install")
class TestPickingStrategyCompanyScope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        # Une société créée ici n'est pas 3PL ; Odoo lui crée son entrepôt
        # et ses types d'opération (stock.res_company.create, en test).
        cls.company_b = cls.env["res.company"].create(
            {"name": "Société B hors 3PL (stratégie)"}
        )
        cls.warehouse_a = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company_a.id)], limit=1
        )
        cls.warehouse_b = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company_b.id)], limit=1
        )
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.client = cls.env["res.partner"].create({"name": "Client B stratégie"})
        cls.other_owner = cls.env["res.partner"].create(
            {"name": "Autre propriétaire B stratégie"}
        )
        product_vals = {"name": "Article B stratégie", "is_storable": True}
        # `wms_onssa_ma` exige une catégorie sanitaire en installation combinée.
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            category_vals = {"name": "PEC B stratégie"}
            if "code" in cls.env["wms.zone.category"]._fields:
                category_vals["code"] = "TEST_B_STRATEGY"
            product_vals["wms_zone_category_id"] = (
                cls.env["wms.zone.category"].create(category_vals).id
            )
        cls.product = cls.env["product.product"].create(product_vals)

    def _outbound(self, warehouse, partner=None):
        """Sortie confirmée de l'entrepôt donné, dans sa société.

        ``allowed_company_ids`` met la société de l'entrepôt en tête : le
        bon et ses mouvements prennent cette société.
        """
        company = warehouse.company_id
        pickings = self.env["stock.picking"].with_context(
            allowed_company_ids=[company.id, self.company_a.id]
        )
        vals = {
            "picking_type_id": warehouse.out_type_id.id,
            "location_id": warehouse.lot_stock_id.id,
            "location_dest_id": self.customer_loc.id,
            "move_ids": [
                (
                    0,
                    0,
                    {
                        "product_id": self.product.id,
                        "product_uom_qty": 2.0,
                        "uom_id": self.product.uom_id.id,
                        "location_id": warehouse.lot_stock_id.id,
                        "location_dest_id": self.customer_loc.id,
                    },
                )
            ],
        }
        if partner:
            vals["partner_id"] = partner.id
        picking = pickings.create(vals)
        self.assertEqual(picking.company_id, company)
        picking.action_confirm()
        return picking

    def test_company_flags_of_the_test_database(self):
        """La société principale est 3PL, une société créée ensuite ne l'est pas."""
        self.assertTrue(self.company_a.wms_3pl)
        self.assertFalse(self.company_b.wms_3pl)

    def test_outbound_without_client_reserves_unowned_stock_outside_3pl(self):
        """Hors 3PL, une sortie sans client réserve le stock sans propriétaire,
        comme dans Odoo : ni refus, ni portée de réservation par client."""
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.warehouse_b.lot_stock_id, 5.0
        )
        picking = self._outbound(self.warehouse_b)
        move = picking.move_ids

        self.assertIsNone(move._wms_reserve_scope())
        self.assertFalse(move._wms_client_outgoing_without_owner())
        picking.action_assign()
        self.assertEqual(picking.state, "assigned")
        self.assertEqual(move.quantity, 2.0)
        self.assertEqual(move.move_line_ids.location_id, self.warehouse_b.lot_stock_id)

    def test_outbound_of_a_client_takes_any_owner_outside_3pl(self):
        """Hors 3PL, le client du bon ne limite pas la réservation : le stock
        d'un autre propriétaire se réserve, comme dans Odoo."""
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.warehouse_b.lot_stock_id, 5.0, owner_id=self.other_owner
        )
        picking = self._outbound(self.warehouse_b, partner=self.client)
        move = picking.move_ids

        self.assertIsNone(move._wms_reserve_scope())
        picking.action_assign()
        self.assertEqual(picking.state, "assigned")
        self.assertEqual(move.move_line_ids.owner_id, self.other_owner)

    def test_outbound_without_client_is_still_refused_in_3pl(self):
        """Dans la société 3PL, la sortie sans client reste refusée."""
        picking = self._outbound(self.warehouse_a)
        with self.assertRaisesRegex(UserError, "propriétaire"):
            picking.action_assign()
