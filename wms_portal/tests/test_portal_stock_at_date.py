# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le portail doit rendre le stock de la date demandée, pas celui du jour.

Les trois sorties du portail — écran, XLSX, PDF — interrogeaient
`stock.quant` avec `with_context(to_date=...)`. Sur le socle 19.0 ce modèle
ignore ce contexte (seul `product.product` l'honore) : une date antérieure à
une réception rendait quand même le stock courant, en silence, **face au
client**. C'est le défaut corrigé côté interne pour l'édition « Stock par
client » ; ces tests échoueraient contre l'ancien code du portail.
"""
from datetime import datetime, time, timedelta

from odoo import fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from .test_portal_http import _wms_produit_stockable


@tagged("post_install", "-at_install", "wms_portal")
class TestPortalStockAtDate(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Portail Historique", "is_company": True}
        )
        cls.autre_owner = cls.env["res.partner"].create(
            {"name": "Client Portail Voisin", "is_company": True}
        )
        cls.product = _wms_produit_stockable(
            cls.env, "Article Portail Historique"
        )
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.location_stock = cls.warehouse.lot_stock_id
        cls.location_supplier = cls.env["stock.location"].search(
            [("usage", "=", "supplier")], limit=1
        )
        cls.export_model = cls.env["wms.portal.stock.history"]

    def _receive(self, qty, owner=None):
        """Valide une réception de `qty` unités pour `owner`, datée du jour."""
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
        move.move_line_ids.write(
            {"quantity": qty, "owner_id": (owner or self.owner).id}
        )
        move.picked = True
        move._action_done()
        return move

    def _antidater(self, move, jours):
        """Recule la date des lignes du mouvement, pour peupler le passé.

        `_compute_qty_at_date` borne sur `stock.move.line.date` : c'est la
        seule chose à reculer pour qu'une réception existe déjà à une date
        antérieure au jour du test.
        """
        quand = datetime.combine(
            fields.Date.context_today(self.export_model) - timedelta(days=jours),
            time(12, 0),
        )
        move.move_line_ids.sudo().write({"date": quand})
        return quand

    def _qty(self, lines):
        return sum(
            line.quantity
            for line in lines
            if line.product_id.id == self.product.id
        )

    def test_une_date_anterieure_ne_rend_pas_le_stock_du_jour(self):
        """C'est le test qui prouve le défaut : hier, la réception du jour n'existe pas.

        Contre l'ancien code, l'interrogation à `hier` rendait déjà 10 — le
        stock courant — sous une date où rien n'était encore entré.
        """
        today = fields.Date.context_today(self.export_model)
        hier = today - timedelta(days=1)

        self._receive(10.0)

        qte_du_jour = self._qty(
            self.export_model._wms_stock_lines(self.owner, today)
        )
        qte_hier = self._qty(self.export_model._wms_stock_lines(self.owner, hier))

        self.assertEqual(qte_du_jour, 10.0)
        self.assertEqual(
            qte_hier,
            0.0,
            "La réception d'aujourd'hui ne doit pas apparaître hier",
        )
        self.assertNotEqual(
            qte_hier,
            qte_du_jour,
            "La date demandée doit changer le résultat, pas rendre le stock "
            "du jour en silence",
        )

    def test_la_date_du_jour_rend_toujours_le_stock_courant(self):
        """Non-régression : le chemin rapide reste celui des quants."""
        today = fields.Date.context_today(self.export_model)

        self._receive(10.0)

        lignes = self.export_model._wms_stock_lines(self.owner, today)
        self.assertEqual(self._qty(lignes), 10.0)
        self.assertEqual(
            lignes._name,
            "stock.quant",
            "À la date du jour, les quants portent l'état courant : rien ne "
            "justifie de le reconstituer depuis les mouvements",
        )

    def test_une_date_passee_ne_laisse_pas_fuiter_le_stock_d_un_autre_client(self):
        """Le cloisonnement par propriétaire tient aussi sur le chemin historique."""
        today = fields.Date.context_today(self.export_model)
        hier = today - timedelta(days=1)

        move = self._receive(7.0, owner=self.autre_owner)
        self._antidater(move, 3)

        # À « hier », le stock du voisin existe bel et bien : c'est le chemin
        # reconstitué qui répond, et il doit répondre vide pour notre client.
        self.assertEqual(
            self._qty(
                self.export_model._wms_stock_lines(self.autre_owner, hier)
            ),
            7.0,
            "Le montage du test doit poser du stock au passé, sinon "
            "l'isolation ne prouve rien",
        )

        for date_demandee in (hier, today):
            lignes = self.export_model._wms_stock_lines(self.owner, date_demandee)
            self.assertFalse(
                [
                    ligne
                    for ligne in lignes
                    if ligne.owner_id.id == self.autre_owner.id
                ],
                "Le stock d'un autre déposant ne doit jamais sortir, quelle "
                "que soit la date (%s)" % date_demandee,
            )

    def test_les_exports_voient_ce_que_voit_l_ecran(self):
        """XLSX et PDF résolvent leurs lignes par le même chemin que l'écran."""
        today = fields.Date.context_today(self.export_model)
        hier = today - timedelta(days=1)

        self._receive(10.0)

        export = self.export_model.create(
            {
                "owner_partner_ids": [(6, 0, self.owner.ids)],
                "history_date": hier,
            }
        )
        self.assertEqual(
            self._qty(export._wms_lines()),
            self._qty(self.export_model._wms_stock_lines(self.owner, hier)),
        )
        self.assertEqual(self._qty(export._wms_lines()), 0.0)

    def test_un_export_forge_ne_rend_pas_le_stock_d_un_autre_client(self):
        """Le périmètre écrit dans l'export n'est pas une autorisation.

        `ir.access.csv` donne la création de ce modèle transitoire au
        groupe portail, et aucune règle d'enregistrement ne le couvre : un
        client peut donc créer un export portant le périmètre d'un autre, puis
        en demander le rendu — l'enregistrement est le sien. La résolution
        historique étant élevée, seule la réintersection au rendu l'arrête.
        """
        today = fields.Date.context_today(self.export_model)
        hier = today - timedelta(days=1)

        move = self._receive(7.0, owner=self.autre_owner)
        self._antidater(move, 3)

        client = self.env["res.users"].create(
            {
                "name": "Utilisateur Portail Historique",
                "login": "portail.historique.test",
                "partner_id": self.owner.id,
                "group_ids": [(6, 0, [self.env.ref("base.group_portal").id])],
            }
        )
        forge = self.export_model.with_user(client).create(
            {
                "owner_partner_ids": [(6, 0, self.autre_owner.ids)],
                "history_date": hier,
            }
        )

        self.assertEqual(
            self._qty(forge._wms_lines()),
            0.0,
            "Un client ne doit rien obtenir du stock d'un autre déposant, "
            "même en écrivant lui-même le périmètre de l'export",
        )
