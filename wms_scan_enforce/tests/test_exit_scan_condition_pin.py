# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une seule condition de scan bloquant pour l'écran et pour la validation.

Tâche 528 : la carte de l'écran de scan (« + N »), la palette choisie à la main
et la garde de validation d'une sortie lisent la même condition — sortie d'un
type armé dans une société 3PL. Ces tests épinglent son résultat sur chaque
branche, des deux côtés : passés avant la fusion des deux définitions, ils le
restent après.
"""

from odoo import fields
from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import Form, tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase
from odoo.addons.wms_scan_enforce.models.stock_picking import (
    _SCANNER_UNAVAILABLE_GUARD,
    _SCANNER_UNAVAILABLE_GUARD_KEY,
)

PLUS_N_REFUSAL = 'Scan the pallet before "+ N".'


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestExitScanConditionPin(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.product = cls._make_product("Article 528", "PN-528")
        cls.pallet = cls._make_pallet(cls.product, 40, owner=cls.alpha, name="P528")
        cls.pallet.package_id.quant_ids.owner_id = cls.alpha

    def _picking(self, picking_type, location_dest):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": self.shelf.id,
                "location_dest_id": location_dest.id,
                "partner_id": self.alpha.id,
                "owner_id": self.alpha.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 40,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.shelf.id,
                            "location_dest_id": location_dest.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, self.pallet.package_id)
        return picking

    def _outgoing(self):
        return self._picking(self.picking_type_out, self.customer_loc)

    # ------------------------------------------------------------------
    # Ce que l'écran voit
    # ------------------------------------------------------------------
    def _screen_says_required(self, picking):
        """``True`` quand la carte et la palette choisie à la main tiennent
        le bon sous le scan bloquant ; les deux doivent s'accorder."""
        screen = self.env["wiz.stock.barcodes.read.picking"].new(
            {
                "picking_id": picking.id,
                "picking_type_code": picking.picking_type_code,
                "package_id": self.pallet.package_id.id,
            }
        )
        card = self.env["wiz.stock.barcodes.read.todo"].new(
            {"wiz_barcode_id": screen.id, "stock_move_ids": picking.move_ids.ids}
        )
        card_required = card._wms_screen_scan_required()
        hand_chosen_refused = not screen._wms_check_exit_pallet_scanned()
        self.assertEqual(card_required, hand_chosen_refused)
        return card_required

    def _plus_n_refusal(self, picking):
        """« + N » touché sur l'écran réel, sans palette lue : le refus, ou
        ``None``."""
        action = picking.action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].browse(action["res_id"])
        card = screen.todo_line_ids.filtered(
            lambda line: line.product_id == self.product and line.qty_done_rest > 0
        )
        self.assertEqual(len(card), 1)
        try:
            card.operation_quantities()
        except UserError as error:
            return error.args[0]
        return None

    def _validate(self, picking):
        res = picking.button_validate()
        if isinstance(res, dict) and res.get("res_model"):
            Form(
                self.env[res["res_model"]].with_context(**res["context"])
            ).save().process()
        self.assertEqual(picking.state, "done")

    def _mark_scanned(self, picking):
        """Toutes les lignes prises au scan, comme l'écran les écrit (la
        marque n'est permise qu'au chemin serveur de confiance)."""
        for line in picking.move_line_ids:
            line.sudo().write({"qty_picked": line.quantity, "barcode_scanned": True})
        self.assertTrue(all(picking.move_line_ids.mapped("barcode_scanned")))

    # ------------------------------------------------------------------
    # Les branches de la condition
    # ------------------------------------------------------------------
    def test_armed_exit_of_a_3pl_company_unscanned_blocks_both(self):
        self.assertTrue(self.picking_type_out.wms_scan_required)
        self.assertTrue(self.picking_type_out.company_id.wms_3pl)
        picking = self._outgoing()
        self.assertTrue(self._screen_says_required(picking))
        self.assertEqual(self._plus_n_refusal(picking), PLUS_N_REFUSAL)
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))
        with self.assertRaisesRegex(UserError, "n'ont pas été scannées") as refusal:
            picking.button_validate()
        self.assertIn(self.product.display_name, refusal.exception.args[0])
        self.assertNotEqual(picking.state, "done")

    def test_armed_exit_declared_scanner_unavailable_still_blocks_both(self):
        """Une déclaration « scanner indisponible » posée sur une sortie (refusée
        par son assistant depuis la tâche 518, écrite ici sous son jeton) ne
        lève pas le scan de sortie : l'écran et la validation bloquent."""
        picking = self._outgoing()
        picking.sudo().with_context(
            **{_SCANNER_UNAVAILABLE_GUARD_KEY: _SCANNER_UNAVAILABLE_GUARD}
        ).write(
            {
                "wms_scanner_unavailable_reason": "Lecteur en panne",
                "wms_scanner_unavailable_user_id": self.env.user.id,
                "wms_scanner_unavailable_datetime": fields.Datetime.now(),
            }
        )
        self.assertTrue(picking.wms_scanner_unavailable_datetime)
        self.assertTrue(self._screen_says_required(picking))
        self.assertEqual(self._plus_n_refusal(picking), PLUS_N_REFUSAL)
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))
        with self.assertRaisesRegex(UserError, "n'ont pas été scannées"):
            picking.button_validate()
        self.assertNotEqual(picking.state, "done")

    def test_armed_exit_of_a_3pl_company_scanned_passes_both(self):
        picking = self._outgoing()
        self._mark_scanned(picking)
        screen = self.env["wiz.stock.barcodes.read.picking"].new(
            {
                "picking_id": picking.id,
                "picking_type_code": "outgoing",
                "package_id": self.pallet.package_id.id,
                "wms_scanned_package_id": self.pallet.package_id.id,
            }
        )
        self.assertTrue(screen._wms_check_exit_pallet_scanned())
        self._validate(picking)

    def test_unarmed_exit_type_passes_both(self):
        self.picking_type_out.wms_scan_required = False
        picking = self._outgoing()
        self.assertFalse(self._screen_says_required(picking))
        self._validate(picking)

    def test_unarmed_exit_type_plus_n_counts_without_a_pallet(self):
        self.picking_type_out.wms_scan_required = False
        picking = self._outgoing()
        self.assertIsNone(self._plus_n_refusal(picking))

    def test_armed_exit_type_outside_a_3pl_company_passes_both(self):
        self.env.company.wms_3pl = False
        self.assertTrue(self.picking_type_out.wms_scan_required)
        picking = self._outgoing()
        self.assertFalse(self._screen_says_required(picking))
        self._validate(picking)

    def test_armed_exit_type_outside_a_3pl_company_plus_n_counts(self):
        self.env.company.wms_3pl = False
        picking = self._outgoing()
        self.assertIsNone(self._plus_n_refusal(picking))

    def test_armed_type_that_is_not_an_exit_passes_both(self):
        """Un transfert interne armé d'une société 3PL n'est pas une sortie :
        ni l'écran ni la garde de sortie ne le tiennent (son rangement est
        jugé ailleurs, ``_pre_action_done_hook``)."""
        internal_type = self.env.ref("stock.picking_type_internal")
        internal_type.wms_scan_required = True
        self.assertTrue(internal_type.company_id.wms_3pl)
        picking = self._picking(internal_type, self.stock)
        self.assertFalse(self._screen_says_required(picking))
        picking._wms_check_scan_points()
