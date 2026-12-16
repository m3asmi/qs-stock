# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Un type de réception, de sortie ou interne naît avec son groupe d'options.

Le ``post_init_hook`` ne pose le groupe d'options OCA que sur les types
existant à l'installation ; un entrepôt créé ensuite naissait sans, et une
couche client devait le poser entrepôt par entrepôt. La création d'un type
pose désormais le même groupe, par code, sauf si le créateur en donne un.
"""

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestDefaultOptionGroup(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.in_group = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_in"
        )
        cls.out_group = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.int_group = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_internal"
        )
        cls.relocation_group = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_relocation"
        )
        cls.env.company.wms_3pl = True

    def test_new_warehouse_types_get_oca_groups(self):
        warehouse = self.env["stock.warehouse"].create(
            {"name": "Entrepôt 535", "code": "W535"}
        )
        self.assertEqual(warehouse.in_type_id.barcode_option_group_id, self.in_group)
        self.assertEqual(warehouse.out_type_id.barcode_option_group_id, self.out_group)
        self.assertEqual(warehouse.int_type_id.barcode_option_group_id, self.int_group)
        # Effet visible dans une société 3PL : le type interne, au groupe
        # guidé, ouvre la liste des opérations prêtes ; la réception, au
        # groupe OCA non guidé, garde l'écran d'OCA.
        self.assertTrue(warehouse.int_type_id.wms_barcode_ready_list)
        self.assertFalse(warehouse.in_type_id.wms_barcode_ready_list)

    def test_explicit_group_is_kept(self):
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        values = {
            "name": "Interne 535",
            "sequence_code": "I535",
            "code": "internal",
            "warehouse_id": warehouse.id,
        }
        explicit = self.env["stock.picking.type"].create(
            dict(values, barcode_option_group_id=self.relocation_group.id)
        )
        self.assertEqual(explicit.barcode_option_group_id, self.relocation_group)
        without = self.env["stock.picking.type"].create(
            dict(values, barcode_option_group_id=False, sequence_code="J535")
        )
        self.assertFalse(without.barcode_option_group_id)
        from_context = (
            self.env["stock.picking.type"]
            .with_context(default_barcode_option_group_id=self.relocation_group.id)
            .create(dict(values, sequence_code="K535"))
        )
        self.assertEqual(from_context.barcode_option_group_id, self.relocation_group)

    def test_code_from_context_default_gets_group(self):
        picking_type = (
            self.env["stock.picking.type"]
            .with_context(default_code="outgoing")
            .create({"name": "Sortie 535", "sequence_code": "O535"})
        )
        self.assertEqual(picking_type.barcode_option_group_id, self.out_group)
