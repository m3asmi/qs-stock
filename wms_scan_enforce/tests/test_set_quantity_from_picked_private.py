# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""``set_quantity_from_picked`` sert la validation au scan, en Python : un
appel RPC ne l'atteint pas, même de qui peut écrire sur le transfert."""
from odoo.exceptions import AccessError
from odoo.service.model import call_kw
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged


@tagged("-at_install", "post_install")
class TestSetQuantityFromPickedPrivate(TransactionCase):
    def test_not_callable_over_rpc(self):
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": warehouse.int_type_id.id,
                "location_id": warehouse.lot_stock_id.id,
                "location_dest_id": warehouse.lot_stock_id.id,
            }
        )
        operator = new_test_user(
            self.env,
            login="set_quantity_rpc_operator",
            groups="base.group_user,stock.group_stock_user",
        )
        with self.assertRaisesRegex(AccessError, "cannot be called remotely"):
            call_kw(
                self.env["stock.picking"].with_user(operator),
                "set_quantity_from_picked",
                [picking.ids],
                {},
            )
