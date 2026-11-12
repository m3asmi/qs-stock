# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""« Scanner indisponible » : la saisie à la main compte au rangement.

Décision de Rachid du 6 novembre 2026 : le cariste déclare « Scanner
indisponible » avec un motif ; la palette et l'emplacement saisis à la main
comptent alors comme scannés, et le motif est tracé sur le bon. À la sortie, le
scan reste exigé : la déclaration y est refusée, et seul un responsable du stock
force une ligne non scannée (décision du 4 novembre 2026).
"""

from lxml import etree

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command

from .test_putaway_scan import PutawayScanCase


class TestScannerUnavailable(PutawayScanCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cariste = cls.env["res.users"].create(
            {
                "name": "Cariste sans scanner",
                "login": "cariste.sans.scanner",
                "group_ids": [
                    Command.set([cls.env.ref("wms_security.group_cariste").id])
                ],
            }
        )

    def _typed_by_hand(self, picking):
        """La palette et l'emplacement saisis à la main, sans l'écran de scan."""
        for line in picking.move_line_ids:
            line.location_dest_id = self.bin
            line.result_package_id = line.package_id
        self._pick_by_hand(picking)

    def _declare(self, picking, reason, user=None):
        wizard = (
            self.env["wms.scanner.unavailable.wizard"]
            .with_user(user or self.cariste)
            .create({"picking_id": picking.id, "reason": reason})
        )
        return wizard.action_declare()

    # ------------------------------------------------------------------
    def test_typed_putaway_without_declaration_is_still_refused(self):
        picking = self._putaway()
        self._typed_by_hand(picking)
        with self.assertRaises(UserError):
            picking.button_validate()
        self.assertNotEqual(picking.state, "done")

    def test_forklift_operator_declares_and_validates(self):
        picking = self._putaway()
        package = picking.move_line_ids.package_id
        self._typed_by_hand(picking)
        self._declare(picking, "Batterie du scanner hors service")
        self.assertEqual(picking.wms_scanner_unavailable_user_id, self.cariste)
        self.assertTrue(picking.wms_scanner_unavailable_datetime)
        picking.with_user(self.cariste).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(package.location_id, self.bin)
        # La validation n'efface pas la déclaration.
        self.assertEqual(
            picking.wms_scanner_unavailable_reason, "Batterie du scanner hors service"
        )

    def test_empty_reason_is_refused(self):
        picking = self._putaway()
        for reason in ("", "   "):
            with self.assertRaises(UserError):
                self._declare(picking, reason)
        self.assertFalse(picking.wms_scanner_unavailable_datetime)

    def test_declaration_is_written_in_the_thread(self):
        picking = self._putaway()
        self._declare(picking, "Scanner en réparation")
        message = picking.message_ids.filtered(
            lambda m: "Scanner en réparation" in (m.body or "")
        )
        self.assertEqual(len(message), 1)
        self.assertEqual(message.author_id, self.cariste.partner_id)
        self.assertIn(self.cariste.name, message.body)

    def test_declaration_is_neither_replaced_nor_written_by_hand(self):
        picking = self._putaway()
        self._declare(picking, "Premier motif")
        with self.assertRaises(UserError):
            self._declare(picking, "Second motif")
        for vals in (
            {"wms_scanner_unavailable_reason": False},
            {"wms_scanner_unavailable_datetime": False},
            {"wms_scanner_unavailable_user_id": False},
        ):
            with self.assertRaises(AccessError):
                picking.sudo().write(vals)
        self.assertEqual(picking.wms_scanner_unavailable_reason, "Premier motif")

    def test_declaration_cannot_be_created_by_hand(self):
        with self.assertRaises(AccessError):
            self.env["stock.picking"].create(
                {
                    "picking_type_id": self.putaway_type.id,
                    "wms_scanner_unavailable_reason": "forgé",
                }
            )

    def test_declaration_cannot_be_forged_by_a_context_default(self):
        with self.assertRaises(AccessError):
            self.env["stock.picking"].with_user(self.cariste).with_context(
                default_wms_scanner_unavailable_datetime="2026-11-06 10:00:00"
            ).create({"picking_type_id": self.putaway_type.id})

    def test_thread_message_is_neither_changed_nor_deleted(self):
        picking = self._putaway()
        self._declare(picking, "Scanner en panne")
        subtype = self.env.ref("wms_scan_enforce.mt_scanner_unavailable")
        message = picking.message_ids.filtered(lambda m: m.subtype_id == subtype)
        self.assertEqual(len(message), 1)
        for env_message in (message.with_user(self.cariste), message.sudo()):
            with self.assertRaises(AccessError):
                env_message.write({"body": ""})
            with self.assertRaises(AccessError):
                env_message.unlink()
        with self.assertRaises(AccessError):
            picking.with_user(self.cariste).message_post(
                body="forgé", subtype_id=subtype.id
            )
        with self.assertRaises(AccessError):
            self.env["mail.message"].with_user(self.cariste).with_context(
                default_subtype_id=subtype.id
            ).create(
                {"model": "stock.picking", "res_id": picking.id, "body": "forgé"}
            )
        self.assertIn("Scanner en panne", message.body)

    def test_declarant_cannot_be_deleted(self):
        picking = self._putaway()
        self._declare(picking, "Scanner en panne")
        with self.assertRaises(Exception), self.cr.savepoint():
            self.cariste.unlink()
        self.assertEqual(picking.wms_scanner_unavailable_user_id, self.cariste)

    def test_declaration_keeps_the_pallet_rule(self):
        """Sans colis de destination, la palette serait dépaquetée : refusé."""
        picking = self._putaway()
        self._typed_by_hand(picking)
        picking.move_line_ids.result_package_id = False
        self._declare(picking, "Scanner perdu")
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_unarmed_type_refuses_the_declaration(self):
        picking = self._putaway()
        self.putaway_type.wms_scan_required = False
        with self.assertRaises(UserError):
            self._declare(picking, "Rien à lever")

    # ------------------------------------------------------------------
    # La sortie garde son scan : la déclaration y est refusée
    # ------------------------------------------------------------------
    def _armed_outgoing(self):
        self.picking_type_out.wms_scan_required = True
        self.assertTrue(self.picking_type_out.company_id.wms_3pl)
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.alpha.id,
            }
        )
        self.assertEqual(picking.picking_type_code, "outgoing")
        return picking

    def test_outgoing_declaration_is_refused(self):
        """Le scan de sortie reste exigé : seul un responsable du stock force."""
        picking = self._armed_outgoing()
        messages = picking.message_ids
        with self.assertRaises(UserError) as refusal:
            self._declare(picking, "Scanner en panne au quai")
        message = str(refusal.exception)
        self.assertIn("exit scan stays required", message)
        self.assertIn("stock manager can force the unscanned lines", message)
        self.assertFalse(picking.wms_scanner_unavailable_reason)
        self.assertFalse(picking.wms_scanner_unavailable_user_id)
        self.assertFalse(picking.wms_scanner_unavailable_datetime)
        self.assertEqual(picking.message_ids, messages)

    def test_outgoing_declaration_is_refused_to_a_stock_manager(self):
        picking = self._armed_outgoing()
        manager = self.env.ref("base.user_admin")
        self.assertTrue(manager.has_group("stock.group_stock_manager"))
        with self.assertRaises(UserError):
            self._declare(picking, "Scanner en panne", user=manager)
        self.assertFalse(picking.wms_scanner_unavailable_datetime)

    def test_button_is_hidden_on_outgoing_transfers(self):
        arch = self.env["stock.picking"].get_view(
            self.env.ref("stock.view_picking_form").id, "form"
        )["arch"]
        buttons = etree.fromstring(arch).xpath(
            "//button[@name='action_wms_scanner_unavailable']"
        )
        self.assertEqual(len(buttons), 1)
        self.assertIn("picking_type_code == 'outgoing'", buttons[0].get("invisible"))
