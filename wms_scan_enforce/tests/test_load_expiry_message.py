# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'écart de DLC au contrôle de chargement se lit dans la langue de l'utilisateur.

L'écart enregistré garde la date ISO : elle fait partie de son identité
(``_wms_match_key``), et une acceptation doit survivre à un contrôle relancé
par un utilisateur d'une autre langue. Seul le message affiché la formate.
"""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import HEADER, OutboundRequestCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestLoadExpiryMessage(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.product_lot = cls._make_product("Article DLC 232", "PL-232")
        cls.lot = cls.env["stock.lot"].create(
            {"name": "LOT-232", "product_id": cls.product_lot.id}
        )
        cls._make_pallet(
            cls.product_lot,
            30,
            owner=cls.alpha,
            expiry_date=date(2027, 3, 1),
            lot=cls.lot,
            name="L232",
        )

    def _picking_with_expiry_gap(self):
        request = self._make_request()
        self._import(
            request,
            [
                list(HEADER),
                ["REF-232", "PL-232", "", 10, "carton", "", "LOT-232", "2028-01-31"],
            ],
        )
        picking = request.action_generate_picking()
        picking.action_assign()
        picking.move_ids.picked = True
        picking.move_line_ids.write({"barcode_scanned": True})
        return picking

    def test_the_expiry_gap_reads_in_the_user_language(self):
        picking = self._picking_with_expiry_gap()

        with self.assertRaises(UserError) as ctx:
            picking.with_context(lang="fr_FR", skip_backorder=True).button_validate()
        message = str(ctx.exception)
        self.assertIn("Contrôle au chargement", message)
        self.assertIn("31/01/2028", message)
        self.assertIn("01/03/2027", message)
        self.assertNotIn("2028-01-31", message)
        self.assertNotIn("2027-03-01", message)

        def expiry_gap(lang):
            gaps = picking.with_context(lang=lang)._wms_refresh_loading_discrepancies()
            return gaps.filtered(lambda gap: gap.dimension == "expiry")

        gap = expiry_gap("fr_FR")
        self.assertEqual(gap.requested_value, "2028-01-31")
        self.assertEqual(gap.loaded_value, "2027-03-01")
        self.assertEqual(expiry_gap("en_US"), gap, "le même écart, quelle que soit la langue")
        fr_gap = gap.with_context(lang="fr_FR")
        self.assertEqual(fr_gap.requested_display, "31/01/2028")
        self.assertEqual(fr_gap.loaded_display, "01/03/2027")
        self.assertIn("31/01/2028", fr_gap.display_name)

    def test_an_accepted_expiry_gap_prints_in_french_on_the_delivery_note(self):
        """Le BL suit la langue du client, pas celle de l'utilisateur qui l'imprime."""
        picking = self._picking_with_expiry_gap()
        self.assertEqual(picking.partner_id, self.alpha)
        self.alpha.lang = "fr_FR"
        gap = picking._wms_refresh_loading_discrepancies().filtered(
            lambda gap: gap.dimension == "expiry"
        )
        gap.acceptance_reason = "DLC plus courte acceptée par le client."
        gap.action_accept()
        self.assertEqual(gap.state, "accepted")
        self.assertEqual(gap.requested_value, "2028-01-31", "la clé reste ISO")

        html, _mime = (
            self.env["ir.actions.report"]
            .with_context(lang="en_US")
            ._render_qweb_html("wms_reports.report_wms_delivery_note", picking.ids)
        )
        html = html.decode()
        self.assertIn("Écarts au chargement acceptés", html)
        self.assertIn("31/01/2028", html)
        self.assertIn("01/03/2027", html)
        self.assertNotIn("2028-01-31", html)
        self.assertNotIn("2027-03-01", html)
