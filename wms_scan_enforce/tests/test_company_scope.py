# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le scan bloquant ne vaut que dans une société logistique 3PL.

Une société de la même base qui n'est pas cochée ``res.company.wms_3pl`` naît
avec des types de sortie désarmés et valide ses sorties comme Odoo seul, même
sur un type armé à la main. Cocher la société arme ses types de sortie, et les
siens seulement. La société principale de la base de test, cochée par le
``post_init_hook`` de ``wms_security``, garde le refus.
"""

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanEnforceCompanyScope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        # Une société créée ici n'est pas 3PL ; Odoo lui crée son entrepôt
        # et ses types d'opération (stock.res_company.create, en test).
        cls.company_b = cls.env["res.company"].create({"name": "Société B hors 3PL (scan)"})
        cls.warehouse_a = cls._warehouse(cls.company_a)
        cls.warehouse_b = cls._warehouse(cls.company_b)
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        product_vals = {"name": "Article B scan", "is_storable": True}
        # `wms_onssa_ma` exige une catégorie sanitaire en installation combinée.
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            category_vals = {"name": "PEC B scan"}
            if "code" in cls.env["wms.zone.category"]._fields:
                category_vals["code"] = "TEST_B_SCAN"
            product_vals["wms_zone_category_id"] = (
                cls.env["wms.zone.category"].create(category_vals).id
            )
        cls.product = cls.env["product.product"].create(product_vals)
        cls.client = cls.env["res.partner"].create({"name": "Client B scan"})
        # Même isolement que test_wms_scan_enforce : un palier d'approbation
        # refuserait la validation avant la garde sous test.
        cls.env["tier.definition"].search(
            [("model", "=", "stock.picking")]
        ).write({"active": False})

    @classmethod
    def _warehouse(cls, company):
        return cls.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )

    def _assigned_outgoing(self, warehouse):
        """Sortie réservée, non scannée, de l'entrepôt donné, dans sa société.

        ``allowed_company_ids`` met la société de l'entrepôt en tête : les
        mouvements prennent la société de l'environnement.
        """
        company = warehouse.company_id
        stock_location = warehouse.lot_stock_id
        self.env["stock.quant"]._update_available_quantity(
            self.product, stock_location, 2.0, owner_id=self.client
        )
        pickings = self.env["stock.picking"].with_context(
            allowed_company_ids=[company.id, self.company_a.id]
        )
        picking = pickings.create(
            {
                "picking_type_id": warehouse.out_type_id.id,
                "location_id": stock_location.id,
                "location_dest_id": self.customer_location.id,
                "partner_id": self.client.id,
                "owner_id": self.client.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": stock_location.id,
                            "location_dest_id": self.customer_location.id,
                        },
                    )
                ],
            }
        )
        self.assertEqual(picking.company_id, company)
        picking.action_confirm()
        picking.action_assign()
        self.assertTrue(picking.move_line_ids)
        for line in picking.move_line_ids:
            line.quantity = line.quantity_product_uom
        self.assertEqual(
            set(picking.move_line_ids.mapped("barcode_scan_state")), {"pending"}
        )
        return picking

    def test_new_company_outgoing_type_is_born_unarmed(self):
        """Le type de sortie créé avec la société hors 3PL n'est pas armé ;
        celui de la société 3PL l'est."""
        self.assertTrue(self.company_a.wms_3pl)
        self.assertFalse(self.company_b.wms_3pl)
        self.assertTrue(self.warehouse_a.out_type_id.wms_scan_required)
        self.assertFalse(self.warehouse_b.out_type_id.wms_scan_required)

    def test_outgoing_outside_3pl_validates_without_scan_even_armed(self):
        """Hors 3PL, une sortie non scannée se valide, même sur un type armé
        à la main."""
        self.warehouse_b.out_type_id.wms_scan_required = True
        picking = self._assigned_outgoing(self.warehouse_b)
        picking.button_validate()
        self.assertEqual(picking.state, "done")

    def test_receipt_outside_3pl_validates_without_putaway_scan_even_armed(self):
        """Hors 3PL, une réception non scannée se valide, même sur un type de
        réception armé à la main."""
        in_type = self.warehouse_b.in_type_id
        in_type.wms_scan_required = True
        supplier = self.env.ref("stock.stock_location_suppliers")
        stock_location = self.warehouse_b.lot_stock_id
        picking = (
            self.env["stock.picking"]
            .with_context(allowed_company_ids=[self.company_b.id, self.company_a.id])
            .create(
                {
                    "picking_type_id": in_type.id,
                    "location_id": supplier.id,
                    "location_dest_id": stock_location.id,
                    "move_ids": [
                        (
                            0,
                            0,
                            {
                                "product_id": self.product.id,
                                "product_uom_qty": 1.0,
                                "uom_id": self.product.uom_id.id,
                                "location_id": supplier.id,
                                "location_dest_id": stock_location.id,
                            },
                        )
                    ],
                }
            )
        )
        self.assertEqual(picking.company_id, self.company_b)
        picking.action_confirm()
        picking.move_ids.quantity = 1.0
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, "done")

    def test_becoming_3pl_arms_only_its_outgoing_types(self):
        """Cocher la société en 3PL arme ses types de sortie, pas ses autres
        types, ni ceux d'une autre société hors 3PL."""
        company_c = self.env["res.company"].create({"name": "Société C hors 3PL (scan)"})
        warehouse_c = self._warehouse(company_c)
        archived = self.warehouse_b.out_type_id.copy({"name": "Sortie archivée B"})
        archived.active = False

        self.company_b.wms_3pl = True

        self.assertTrue(self.warehouse_b.out_type_id.wms_scan_required)
        self.assertFalse(self.warehouse_b.in_type_id.wms_scan_required)
        self.assertTrue(archived.wms_scan_required)
        self.assertFalse(warehouse_c.out_type_id.wms_scan_required)

    def test_outgoing_in_3pl_is_still_refused_without_scan(self):
        """Dans la société 3PL, la sortie non scannée reste refusée."""
        picking = self._assigned_outgoing(self.warehouse_a)
        with self.assertRaisesRegex(UserError, "n'ont pas été scannées"):
            picking.button_validate()
