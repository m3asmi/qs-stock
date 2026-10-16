# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une ligne de mouvement ne s'écrit que par un utilisateur du stock
(décision du 16 octobre 2026).

Odoo donne à tout utilisateur interne l'écriture des lignes de mouvement : un
profil de lecture (ADV, qualité) changerait sinon une quantité faite, un scan
ou un lot par appel direct.
"""

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, new_test_user

MESSAGE = "Only a stock user"


class TestMoveLineWrites(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.office = new_test_user(cls.env, login="bureau_lignes", groups="base.group_user")
        cls.storekeeper = new_test_user(
            cls.env, login="magasinier_lignes", groups="stock.group_stock_user"
        )
        vals = {"name": "Article lignes", "is_storable": True}
        # `wms_onssa_ma`, quand il est installé, exige la catégorie sanitaire de
        # toute marchandise stockable.
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            vals["wms_zone_category_id"] = (
                cls.env["wms.zone.category"]
                .create({"name": "Catégorie lignes", "code": "LIGNES_TEST"})
                .id
            )
        cls.product = cls.env["product.product"].create(vals)
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.customers = cls.env.ref("stock.stock_location_customers")
        cls.env["stock.quant"]._update_available_quantity(cls.product, cls.stock, 10.0)
        cls.picking = cls.env["stock.picking"].create(
            {
                "picking_type_id": cls.env.ref("stock.picking_type_out").id,
                "location_id": cls.stock.id,
                "location_dest_id": cls.customers.id,
            }
        )
        cls.move = cls.env["stock.move"].create(
            {
                "picking_id": cls.picking.id,
                "product_id": cls.product.id,
                "uom_id": cls.product.uom_id.id,
                "product_uom_qty": 4.0,
                "location_id": cls.stock.id,
                "location_dest_id": cls.customers.id,
            }
        )
        cls.picking.action_confirm()
        cls.picking.action_assign()
        cls.line = cls.move.move_line_ids
        cls.line.ensure_one()

    def _line_vals(self):
        return {
            "move_id": self.move.id,
            "picking_id": self.picking.id,
            "product_id": self.product.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customers.id,
            "quantity": 1.0,
        }

    def test_office_user_cannot_change_a_line(self):
        for vals in ({"quantity": 1.0}, {"barcode_scanned": False}, {"lot_name": "X"}):
            with self.assertRaisesRegex(AccessError, MESSAGE):
                self.line.with_user(self.office).write(vals)
        self.assertEqual(self.line.quantity, 4.0)

    def test_office_user_cannot_create_or_delete_a_line(self):
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self.env["stock.move.line"].with_user(self.office).create(self._line_vals())
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self.line.with_user(self.office).unlink()
        self.assertTrue(self.line.exists())

    def test_stock_user_and_sudo_code_change_lines_as_before(self):
        self.line.with_user(self.storekeeper).write({"quantity": 3.0})
        self.assertEqual(self.line.quantity, 3.0)
        self.line.with_user(self.office).sudo().write({"quantity": 2.0})
        self.assertEqual(self.line.quantity, 2.0)
