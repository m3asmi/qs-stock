# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Un scan se pose par un utilisateur du stock (16 octobre 2026).

Tout utilisateur interne écrit les lignes de mouvement (droit natif d'Odoo) ;
seul un utilisateur du stock, ou du code en sudo, peut y poser un scan.
"""

from odoo.exceptions import AccessError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import HEADER, OutboundRequestCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanMarkRights(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Un profil de lecture du stock (comme l'ADV ou la qualité d'un client) :
        # il lit transferts et mouvements, sans rôle de stock. Sans ces lectures,
        # le refus viendrait du droit natif, pas de la garde testée.
        reader = cls.env["res.groups"].create({"name": "Stock reader (scan rights)"})
        cls.env["ir.access"].create(
            [
                {
                    "name": f"scan rights reader {model}",
                    "model_id": cls.env["ir.model"]._get_id(model),
                    "group_id": reader.id,
                    "operation": "r",
                }
                for model in ("stock.picking", "stock.move")
            ]
        )
        cls.office_user = cls.env["res.users"].create(
            {
                "name": "Office",
                "login": "office@scan-rights.test",
                "group_ids": [
                    Command.set([cls.env.ref("base.group_user").id, reader.id])
                ],
            }
        )
        cls.cariste = cls.env["res.users"].create(
            {
                "name": "Cariste",
                "login": "cariste@scan-rights.test",
                "group_ids": [
                    Command.set([cls.env.ref("wms_security.group_cariste").id])
                ],
            }
        )

    def setUp(self):
        super().setUp()
        request = self._make_request()
        self._import(
            request,
            [list(HEADER), ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""]],
        )
        self.picking = request.action_generate_picking()
        self.picking.action_assign()
        self.line = self.picking.move_line_ids[:1]
        self.assertTrue(self.line)
        self.assertFalse(self.office_user.has_group("stock.group_stock_user"))

    def test_internal_user_without_stock_role_cannot_mark_a_scan(self):
        for vals in ({"barcode_scanned": True}, {"barcode_scan_state": "done"}):
            with self.assertRaisesRegex(AccessError, "Only a stock user"):
                self.line.with_user(self.office_user).write(vals)
        self.assertFalse(self.line.barcode_scanned)
        self.assertFalse(self.picking.wms_first_scan_datetime)

    def test_internal_user_without_stock_role_cannot_create_a_scanned_line(self):
        vals = {
            "picking_id": self.picking.id,
            "move_id": self.line.move_id.id,
            "product_id": self.line.product_id.id,
            "location_id": self.line.location_id.id,
            "location_dest_id": self.line.location_dest_id.id,
            "quantity": 1,
            "barcode_scanned": True,
        }
        with self.assertRaisesRegex(AccessError, "Only a stock user"):
            self.env["stock.move.line"].with_user(self.office_user).create(vals)
        del vals["barcode_scanned"]
        with self.assertRaisesRegex(AccessError, "Only a stock user"):
            self.env["stock.move.line"].with_user(self.office_user).with_context(
                default_barcode_scanned=True
            ).create(vals)
        self.assertFalse(self.picking.wms_first_scan_datetime)

    def test_stock_user_marks_the_scan_as_before(self):
        self.line.with_user(self.cariste).write({"barcode_scanned": True})
        self.assertTrue(self.line.barcode_scanned)
        self.assertTrue(self.picking.wms_first_scan_datetime)

    def test_sudo_code_marks_the_scan(self):
        self.line.with_user(self.office_user).sudo().write({"barcode_scanned": True})
        self.assertTrue(self.line.barcode_scanned)
