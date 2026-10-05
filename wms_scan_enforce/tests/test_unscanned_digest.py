# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le relevé quotidien des sorties bloquées faute de scan.

Le scan bloquant n'informe que l'opérateur qui tente de valider ; le relevé
informe le coordinateur logistique, une fois par jour, et se tait quand rien
n'est bloqué.
"""

from datetime import timedelta

from odoo import fields
from odoo.tests.common import TransactionCase, new_test_user


class TestUnscannedDigest(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.picking_type_out = warehouse.out_type_id
        cls.picking_type_out.wms_scan_required = True
        cls.stock_location = warehouse.lot_stock_id
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        product_vals = {"name": "Article relevé scan", "is_storable": True}
        # `wms_onssa_ma` exige une catégorie sanitaire en installation combinée.
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            category_vals = {"name": "PEC relevé scan"}
            if "code" in cls.env["wms.zone.category"]._fields:
                category_vals["code"] = "TEST_DIGEST_SCAN"
            product_vals["wms_zone_category_id"] = (
                cls.env["wms.zone.category"].create(category_vals).id
            )
        cls.product = cls.env["product.product"].create(product_vals)
        cls.env["stock.quant"]._update_available_quantity(
            cls.product, cls.stock_location, 10.0
        )
        cls.coordinator = new_test_user(
            cls.env,
            login="coordinateur_digest",
            email="coordinateur.digest@example.com",
            groups="stock.group_stock_user,"
            "wms_security.group_coordinateur_logistique",
        )
        cls.operator = new_test_user(
            cls.env,
            login="cariste_scan_digest",
            email="cariste.scan.digest@example.com",
            groups="stock.group_stock_user,wms_security.group_cariste",
        )

    def setUp(self):
        super().setUp()
        # La base peut porter des sorties de démonstration en souffrance : le
        # relevé ne doit parler que de celles de ce test.
        self.env["stock.picking"]._wms_unscanned_pickings().write(
            {"state": "cancel"}
        )

    def _ready_delivery(self, days_ago):
        # Créée en superutilisateur : une sortie ne naît que d'une demande
        # (wms_outbound_request), ce que ce test ne prouve pas.
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock_location.id,
                "location_dest_id": self.customer_location.id,
                "scheduled_date": fields.Datetime.now() - timedelta(days=days_ago),
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "product_uom": self.product.uom_id.id,
                            "location_id": self.stock_location.id,
                            "location_dest_id": self.customer_location.id,
                        },
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.state, "assigned")
        return picking

    def test_only_overdue_unscanned_deliveries_are_listed(self):
        stale = self._ready_delivery(days_ago=2)
        upcoming = self._ready_delivery(days_ago=-2)
        scanned = self._ready_delivery(days_ago=2)
        scanned.move_line_ids.write({"barcode_scanned": True})
        self.assertEqual(scanned.move_line_ids.barcode_scan_state, "done")
        mail = self.env["stock.picking"]._cron_wms_unscanned_digest()
        self.assertTrue(mail, "une sortie en souffrance produit un relevé")
        self.assertIn(stale.name, mail.body_html)
        self.assertNotIn(upcoming.name, mail.body_html)
        self.assertNotIn(scanned.name, mail.body_html)

    def test_nothing_is_sent_when_nothing_is_blocked(self):
        self._ready_delivery(days_ago=-2)
        mails_before = self.env["mail.mail"].search_count([])
        self.assertFalse(self.env["stock.picking"]._cron_wms_unscanned_digest())
        self.assertEqual(self.env["mail.mail"].search_count([]), mails_before)

    def test_a_type_without_blocking_scan_is_not_reported(self):
        self._ready_delivery(days_ago=2)
        self.picking_type_out.wms_scan_required = False
        self.assertFalse(self.env["stock.picking"]._cron_wms_unscanned_digest())

    def test_the_digest_goes_to_the_logistics_coordinator(self):
        self._ready_delivery(days_ago=2)
        mail = self.env["stock.picking"]._cron_wms_unscanned_digest()
        self.assertIn(self.coordinator.partner_id, mail.recipient_ids)
        self.assertNotIn(self.operator.partner_id, mail.recipient_ids)
