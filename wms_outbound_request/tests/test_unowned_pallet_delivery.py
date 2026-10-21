# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""A client's pallet whose quants have no owner (data older than the owner
rules) is still delivered to its own client, through the whole stack."""

from datetime import date

from odoo.tests import Form
from odoo.tests.common import tagged

from .common import HEADER, OutboundRequestCase


# At install, like TestOutboundFlow: post-install, wms_scan_enforce (installed
# after) would refuse the validation of a picking nobody scanned.
@tagged("at_install", "-post_install")
class TestUnownedPalletDelivery(OutboundRequestCase):
    def _request_for_unowned_pallet(self):
        product = self._make_product("Article Sans Proprio 082", "PU-082")
        pallet = self._make_pallet(
            product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1), name="U1"
        )
        self.assertFalse(pallet.package_id.quant_ids.owner_id)
        request = self._make_request(owner=self.alpha)
        rows = [list(HEADER), ["REF-U", "PU-082", "Article", 10, "carton", "", "", ""]]
        self._import(request, rows)
        return request, pallet

    def test_unowned_pallet_is_available_and_proposed(self):
        request, pallet = self._request_for_unowned_pallet()
        self.assertEqual(request.line_ids.quantity, 10)
        request.action_propose_pallets()
        self.assertIn(pallet, request.line_ids.proposed_pallet_ids)

    def test_unowned_pallet_is_delivered(self):
        request, pallet = self._request_for_unowned_pallet()
        picking = request.action_generate_picking()
        picking.action_assign()
        self.assertEqual(picking.move_ids.move_line_ids.package_id, pallet.package_id)
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
