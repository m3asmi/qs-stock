# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le tableau de bord « Palettes / Cartons » ne compte pas les palettes annulées.

Recette client D.1 du 06/11/2026 : les cartons restants d'un client dépassaient
son stock réel de 10, ceux de deux palettes annulées, jamais arrivées.
"""
from odoo.tests.common import TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval

from .common import wms_category_vals, wms_product_category_vals


@tagged("post_install", "-at_install")
class TestDashboardPalletAction(TransactionCase):
    def test_cancelled_pallet_is_left_out(self):
        env = self.env
        category = env["wms.zone.category"].create(
            wms_category_vals(env, "Chambre Tableau 466", "TEST_DB_466")
        )
        product = env["product.product"].create(
            {
                "name": "Article Tableau 466",
                "is_storable": True,
                **wms_product_category_vals(env, category),
            }
        )
        owner = env["res.partner"].create({"name": "Client Tableau 466"})
        vals = {
            "owner_id": owner.id,
            "product_id": product.id,
            "carton_qty": 5,
            "dimension_id": env.ref("wms_pallet.pallet_dimension_euro").id,
        }
        # Une copie par palette : create() écrit son nom de séquence dans le
        # dictionnaire reçu.
        kept = env["wms.pallet"].create(dict(vals))
        cancelled = env["wms.pallet"].create(dict(vals))
        cancelled._wms_cancel_announced()
        self.assertEqual(cancelled.state, "cancelled")

        action = env.ref("wms_dashboard.action_wms_pallet_dashboard")
        shown = env["wms.pallet"].search(
            safe_eval(action.domain or "[]") + [("owner_id", "=", owner.id)]
        )
        self.assertEqual(shown, kept)
