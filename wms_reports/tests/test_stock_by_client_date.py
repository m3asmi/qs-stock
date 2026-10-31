# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le rapport « Stock par client » doit honorer la date saisie.

Avant ce correctif, `_get_stock_lines` interrogeait `stock.quant` avec
`with_context(to_date=date)` : sur le socle Odoo 19, `stock.quant` ignore ce
contexte (seul `product.product` l'honore), si bien qu'une date antérieure à
une réception rendait quand même le stock du jour, en silence. Ces tests
échoueraient contre l'ancien code : une date antérieure à la réception doit
rendre une quantité différente du stock courant, et non la même.
"""
from datetime import timedelta

from odoo import fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install", "wms_reports")
class TestStockByClientDate(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Stock Historique", "is_company": True}
        )
        # `wms_onssa_ma` impose une catégorie sanitaire à toute marchandise
        # stockable : sans elle, la création lève « Catégorie ONSSA
        # obligatoire sur toute marchandise stockable ».
        cls.categorie = cls.env["wms.zone.category"].create(
            {"name": "Catégorie Rapport", "code": "RAPPORT_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article Stock Historique",
                "is_storable": True,
                "wms_zone_category_id": cls.categorie.id,
            }
        )
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.location_stock = cls.warehouse.lot_stock_id
        cls.location_supplier = cls.env["stock.location"].search(
            [("usage", "=", "supplier")], limit=1
        )
        cls.report_model = cls.env[
            "report.wms_reports.report_wms_stock_by_client"
        ]

    def _receive(self, qty, owner=None):
        """Valide une réception de `qty` unités du produit test pour `self.owner`.

        La réception est validée "maintenant" (date du jour du run de test) :
        le mouvement de stock qui en résulte porte la date courante.
        """
        # `stock.move.name` a disparu en 19.0 : le passer lève
        # « Invalid field 'name' in 'stock.move' ».
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": qty,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_supplier.id,
                "location_dest_id": self.location_stock.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        move.move_line_ids.write({"quantity": qty, "owner_id": (owner or self.owner).id})
        move.picked = True
        move._action_done()
        return move

    def _qty_for_product(self, lines):
        return sum(
            line.quantity for line in lines if line.product_id.id == self.product.id
        )

    def test_past_date_differs_from_current_stock(self):
        """Une date antérieure à la réception ne doit PAS rendre le stock du jour.

        C'est le test qui prouve le défaut : contre l'ancien code, la requête
        à `yesterday` renvoyait déjà 10 (le stock courant), au lieu de 0.
        """
        today = fields.Date.context_today(self.report_model)
        yesterday = today - timedelta(days=1)

        self._receive(10.0)

        today_qty = self._qty_for_product(
            self.report_model._get_stock_lines(self.owner.id, today.isoformat())
        )
        past_qty = self._qty_for_product(
            self.report_model._get_stock_lines(self.owner.id, yesterday.isoformat())
        )

        self.assertEqual(past_qty, 0.0, "La réception d'aujourd'hui ne doit pas apparaître hier")
        self.assertNotEqual(
            past_qty,
            today_qty,
            "La date saisie doit changer le résultat, pas rendre le stock du jour en silence",
        )

    def test_today_date_still_returns_current_stock(self):
        """Non-régression : la date du jour continue de rendre le stock courant."""
        today = fields.Date.context_today(self.report_model)

        self._receive(10.0)

        today_qty = self._qty_for_product(
            self.report_model._get_stock_lines(self.owner.id, today.isoformat())
        )
        no_date_qty = self._qty_for_product(
            self.report_model._get_stock_lines(self.owner.id, False)
        )

        self.assertEqual(today_qty, 10.0)
        self.assertEqual(no_date_qty, 10.0)

    def test_pdf_and_xlsx_share_same_data_path(self):
        """PDF (_get_report_values) et XLSX (generate_xlsx_report) doivent voir la même
        quantité historique."""
        today = fields.Date.context_today(self.report_model)
        yesterday = today - timedelta(days=1)

        self._receive(10.0)

        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date": yesterday.isoformat(),
        }
        pdf_values = self.report_model._get_report_values([], data=data)
        pdf_qty = self._qty_for_product(pdf_values["docs"])

        xlsx_lines = self.report_model._get_stock_lines(self.owner.id, yesterday.isoformat())
        xlsx_qty = self._qty_for_product(xlsx_lines)

        self.assertEqual(pdf_qty, 0.0)
        self.assertEqual(pdf_qty, xlsx_qty)

    def test_a_past_date_does_not_leak_another_client_stock(self):
        """L'entrepôt est multi-client : une édition ne montre qu'un client.

        `_compute_qty_at_date` n'applique aucun filtre quand `owner_id` est
        vide, là où `stock.quant` ne rend que le stock sans propriétaire. Sans
        égalisation, l'édition à une date passée agrégeait tout l'entrepôt
        sous le nom d'un seul client.
        """
        autre = self.env["res.partner"].create({"name": "Autre Client"})
        self._receive(10)
        self._receive(7, owner=autre)
        hier = fields.Date.context_today(self.report_model) - timedelta(days=1)
        # Chacun ne voit que le sien — ici zéro, la réception étant postérieure.
        for proprietaire in (self.owner, autre):
            lignes = self.report_model._get_stock_lines(
                proprietaire.id, hier.isoformat()
            )
            self.assertFalse(
                [ligne for ligne in lignes if ligne.quantity],
                "aucun stock n'existait la veille, pour personne",
            )
        # Et à aujourd'hui, chacun retrouve exactement sa quantité.
        aujourdhui = fields.Date.context_today(self.report_model).isoformat()
        self.assertEqual(
            self._qty_for_product(
                self.report_model._get_stock_lines(self.owner.id, aujourdhui)
            ),
            10,
        )
        self.assertEqual(
            self._qty_for_product(
                self.report_model._get_stock_lines(autre.id, aujourdhui)
            ),
            7,
            "le stock de l'autre client ne doit jamais se mélanger",
        )
