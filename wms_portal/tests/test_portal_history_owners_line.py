# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La ligne Propriétaires du PDF de stock à une date (recette client C.9, 06/11/2026).

Elle nommait tout le périmètre du client : la société, puis chacun de ses
contacts, l'utilisateur portail compris. Elle ne nomme plus que les
propriétaires dont le stock est imprimé, chacun une fois.
"""
import re
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase, tagged

from .test_portal_http import _wms_produit_stockable


@tagged("post_install", "-at_install", "wms_portal")
class TestPortalHistoryOwnersLine(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env["res.partner"].create({"name": "Client Propriétaires 465"})
        cls.contact = env["res.partner"].create(
            {"name": "Contact Portail 465", "parent_id": cls.company.id}
        )
        cls.site = env["res.partner"].create(
            {"name": "Site Nord 465", "parent_id": cls.company.id, "type": "delivery"}
        )
        cls.location = location = env["stock.location"].search(
            [("usage", "=", "internal"), ("company_id", "=", env.company.id)],
            limit=1,
        )
        # Deux lignes par propriétaire : chacun ne doit être nommé qu'une fois.
        for owner, prefix in ((cls.company, "ProduitA465-"), (cls.site, "ProduitB465-")):
            for index in range(2):
                env["stock.quant"].sudo().create(
                    {
                        "product_id": _wms_produit_stockable(env, prefix + str(index)).id,
                        "location_id": location.id,
                        "quantity": 5.0,
                        "owner_id": owner.id,
                    }
                )
        cls.today = fields.Date.context_today(env["res.users"])

    def _owners_line(self, history_date):
        export = self.env["wms.portal.stock.history"].create(
            {
                "owner_partner_ids": [
                    (6, 0, (self.company | self.contact | self.site).ids)
                ],
                "history_date": history_date,
            }
        )
        html = (
            self.env["ir.actions.report"]
            ._render_qweb_html("wms_portal.report_stock_history_pdf", export.ids)[0]
            .decode()
        )
        match = re.search(r"<p>Owners:\s*([^<]*)</p>", html)
        self.assertTrue(match, "la ligne des propriétaires est imprimée")
        return match.group(1).strip()

    def test_names_only_owners_with_printed_stock_once(self):
        expected = ", ".join(
            sorted([self.company.display_name, self.site.display_name])
        )
        self.assertEqual(self._owners_line(self.today), expected)
        self.assertNotIn(self.contact.name, self._owners_line(self.today))

    def test_two_owners_with_the_same_name_are_both_named(self):
        """Le dédoublonnage porte sur les propriétaires, pas sur leurs noms."""
        twin = self.env["res.partner"].create(
            {"name": "Site Nord 465", "parent_id": self.company.id, "type": "delivery"}
        )
        self.env["stock.quant"].sudo().create(
            {
                "product_id": _wms_produit_stockable(self.env, "ProduitC465").id,
                "location_id": self.location.id,
                "quantity": 5.0,
                "owner_id": twin.id,
            }
        )
        export = self.env["wms.portal.stock.history"].create(
            {
                "owner_partner_ids": [(6, 0, (self.company | self.site | twin).ids)],
                "history_date": self.today,
            }
        )
        html = (
            self.env["ir.actions.report"]
            ._render_qweb_html("wms_portal.report_stock_history_pdf", export.ids)[0]
            .decode()
        )
        line = re.search(r"<p>Owners:\s*([^<]*)</p>", html).group(1)
        self.assertEqual(line.count(self.site.display_name), 2)

    def test_nothing_printed_names_nobody(self):
        """Avant toute entrée en stock, aucun propriétaire n'est nommé."""
        self.assertEqual(self._owners_line(self.today - timedelta(days=3650)), "")

    def test_owner_outside_the_guard_is_not_named(self):
        """Une ligne écartée par la garde de périmètre ne nomme pas son propriétaire."""
        stranger = self.env["res.partner"].create({"name": "Etranger Hors Perimetre 465"})
        self.env["stock.quant"].sudo().create(
            {
                "product_id": _wms_produit_stockable(self.env, "ProduitD465").id,
                "location_id": self.location.id,
                "quantity": 5.0,
                "owner_id": stranger.id,
            }
        )
        history = type(self.env["wms.portal.stock.history"])
        stock_lines = history._wms_stock_lines

        def lines_with_stranger(record, owner_partners, history_date):
            return stock_lines(record, owner_partners | stranger, history_date)

        with patch.object(history, "_wms_stock_lines", lines_with_stranger):
            line = self._owners_line(self.today)
        self.assertNotIn(stranger.name, line)
        self.assertIn(self.company.display_name, line)
