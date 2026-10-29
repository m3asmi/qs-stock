# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La palette d'un autre client, au scan de sortie (ségrégation 3PL).

Sur la sortie du client Alpha, le scan d'une palette de Gamma, du même article,
était accepté avec un simple motif : la ligne partait sur la palette de Gamma.
C'est une règle dure : la palette d'un autre client que celui du bon
(``owner_id``, sinon son destinataire) est refusée dès le scan, avec ou sans
motif, et le message nomme les deux clients.
"""

from datetime import date

from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestOwnerSegregationScan(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.wms_scan_required = True
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier Client",
                "login": "magasinier.client",
                "group_ids": [
                    Command.set(
                        [
                            cls.env.ref("stock.group_stock_user").id,
                            cls.env.ref("stock.group_tracking_lot").id,
                            cls.env.ref("stock.group_production_lot").id,
                        ]
                    )
                ],
            }
        )
        cls.product = cls._make_product("Article Ségrégation", "PSG-1")
        cls.alpha_pallets = [
            cls._make_pallet(
                cls.product, 30, owner=cls.alpha, expiry_date=date(2027, 5, 1), name=n
            )
            for n in ("SA1", "SA2")
        ]
        cls.gamma_pallet = cls._make_pallet(
            cls.product, 30, owner=cls.gamma, expiry_date=date(2027, 4, 1), name="SG1"
        )
        for pallet in cls.alpha_pallets + [cls.gamma_pallet]:
            pallet.package_id.quant_ids.owner_id = pallet.owner_id

    def _outgoing_picking(self, **vals):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 10,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.stock.id,
                            "location_dest_id": self.customer_loc.id,
                        }
                    )
                ],
                **vals,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _scan_screen(self, picking):
        action = picking.with_user(self.picker).action_barcode_scan()
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def _read(self, screen, barcode):
        screen._barcode_scanned = barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _scan(self, screen, package, cartons=10):
        self._read(screen, package.name)
        self.assertEqual(screen.package_id, package, screen.message)
        screen.product_qty = cartons

    def _assert_scan_refused(self, picking, screen, client):
        """Le scan de la palette de Gamma est refusé, motif donné ou non, et
        rien n'en reste sur l'écran."""
        package = self.gamma_pallet.package_id
        # Un motif donné d'avance n'y change rien.
        screen.wms_swap_reason = "Palette réservée inaccessible"
        self._read(screen, package.name)
        self.assertEqual(screen.message_type, "more_match")
        self.assertIn(package.name, screen.message)
        self.assertIn(self.gamma.display_name, screen.message)
        self.assertIn(client.display_name, screen.message)
        self.assertFalse(screen.package_id)
        self.assertNotEqual(screen.owner_id, self.gamma)
        self.assertFalse(screen.wms_swap_required, "aucun motif n'est demandé")
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))
        self.assertFalse(picking.wms_first_scan_datetime, "aucun scan appliqué")

    def test_pallet_of_another_client_is_refused_whatever_the_reason(self):
        picking = self._outgoing_picking(owner_id=self.alpha.id)
        reserved = picking.move_line_ids.package_id
        self.assertTrue(reserved)
        self.assertNotIn(self.gamma_pallet.package_id, reserved)
        screen = self._scan_screen(picking)
        self._assert_scan_refused(picking, screen, self.alpha)
        # La palette réservée du client passe ensuite, et la sortie se valide.
        screen.wms_swap_reason = False
        self._scan(screen, reserved)
        if not picking.move_line_ids.filtered("barcode_scanned"):
            self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered("barcode_scanned")
        self.assertEqual(line.package_id, reserved)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            sum(self.gamma_pallet.package_id.quant_ids.mapped("quantity")), 30
        )

    def test_confirmation_refuses_the_pallet_whatever_the_reason(self):
        """Ouvert depuis le type d'opération, l'écran ne connaît le bon qu'à
        la confirmation : c'est elle qui refuse, motif donné ou non.

        La carte d'un type armé ouvre la liste de ses opérations prêtes ; un
        écran sans bon reste celui ouvert avant l'armement du type.
        """
        self.picking_type_out.barcode_option_group_id.barcode_guided_mode = False
        picking = self._outgoing_picking(owner_id=self.alpha.id)
        self.picking_type_out.wms_scan_required = False
        action = self.picking_type_out.with_user(self.picker).action_barcode_scan()
        self.picking_type_out.wms_scan_required = True
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        self.assertFalse(screen.picking_id)
        screen.location_id = self.shelf
        self._scan(screen, self.gamma_pallet.package_id)
        for reason in (False, "Palette réservée inaccessible"):
            screen.wms_swap_reason = reason
            self.assertFalse(screen.action_confirm())
            self.assertEqual(screen.picking_id, picking)
            self.assertIn(self.gamma.display_name, screen.message)
            self.assertIn(self.alpha.display_name, screen.message)
            self.assertFalse(screen.wms_swap_required, "aucun motif n'est demandé")
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))

    def test_the_recipient_is_the_client_when_the_delivery_has_no_owner(self):
        """Sans ``owner_id``, le destinataire est le client ; un contact du
        client le désigne par son entité commerciale."""
        contact = self.env["res.partner"].create(
            {"name": "Quai Alpha", "parent_id": self.alpha.id, "type": "delivery"}
        )
        picking = self._outgoing_picking(partner_id=contact.id)
        screen = self._scan_screen(picking)
        self._assert_scan_refused(picking, screen, self.alpha)
        # Une palette du client se lit ensuite : l'écran n'a pas gardé Gamma.
        alpha_package = self.alpha_pallets[0].package_id
        self._read(screen, alpha_package.name)
        self.assertTrue(
            screen.package_id == alpha_package
            or alpha_package
            in picking.move_line_ids.filtered("barcode_scanned").package_id,
            screen.message,
        )

    def test_another_pallet_of_the_same_client_still_asks_a_reason(self):
        picking = self._outgoing_picking(owner_id=self.alpha.id)
        reserved = picking.move_line_ids.package_id
        other = next(
            p.package_id for p in self.alpha_pallets if p.package_id != reserved
        )
        screen = self._scan_screen(picking)
        self._scan(screen, other)
        self.assertTrue(screen.wms_swap_required)
        self.assertFalse(screen.action_confirm())
        screen.wms_swap_reason = "Palette réservée inaccessible"
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == other)
        self.assertEqual(line.wms_swap_replaced_package_id, reserved)
