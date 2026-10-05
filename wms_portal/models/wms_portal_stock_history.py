# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import collections

from odoo import api, fields, models

# Ligne de stock exposant les mêmes champs qu'un `stock.quant` — ceux que lisent
# le gabarit du portail, le PDF et le XLSX —, pour une date passée où aucun quant
# réel ne peut représenter l'état d'alors.
_PortalStockLine = collections.namedtuple(
    "_PortalStockLine",
    ["product_id", "location_id", "lot_id", "owner_id", "quantity"],
)


class WmsPortalStockHistory(models.TransientModel):
    """Transient export payload for one owner+date stock-at-a-date report.

    Holds the owner scope and the as-of date; the rows are resolved from them
    on demand, so the screen, the XLSX and the PDF cannot disagree.
    Lifetime: one HTTP request cycle only.
    """

    _name = "wms.portal.stock.history"
    _description = "Portal — Stock-at-a-date Export Payload"

    owner_partner_ids = fields.Many2many(
        "res.partner",
        string="Owner Partners",
        help="Partners whose stock is included in this export.",
    )
    history_date = fields.Date(
        string="As-of Date",
        required=True,
    )

    @api.model
    def _wms_stock_lines(self, owner_partners, history_date):
        """Lignes de stock de ces propriétaires à la date demandée.

        Chemin rapide : à la date du jour ou au-delà, `stock.quant` porte
        l'état courant et est lu tel quel, avec les droits du visiteur.

        Pour toute date passée, `stock.quant` ne doit **pas** être interrogé :
        sur le socle 19.0 il ignore le contexte ``to_date`` — seul
        `product.product` l'honore — et rendait donc le stock du jour sous une
        date ancienne, sans le dire. C'est le défaut corrigé côté interne pour
        l'édition « Stock par client » ; il vivait encore ici, face au client.
        La seule source honnête est `wms.stock.snapshot._compute_qty_at_date`,
        qui reconstitue la quantité depuis les `stock.move.line` à l'état
        « fait ». Elle lit des modèles fermés au portail : l'appel est donc
        élevé, et rien n'en sort qui ne soit rattaché à `owner_partners`.
        """
        if not owner_partners:
            return []
        today = fields.Date.context_today(self)
        history_date = fields.Date.to_date(history_date) or today
        if history_date >= today:
            return self.env["stock.quant"].search(
                [
                    ("owner_id", "in", owner_partners.ids),
                    ("location_id.usage", "=", "internal"),
                    ("quantity", ">", 0),
                ],
                order="product_id, location_id",
            )

        snapshot = self.env["wms.stock.snapshot"].sudo()
        qty_map = {}
        for owner in owner_partners:
            # Une interrogation par propriétaire : le résolveur filtre alors en
            # base. Sans `owner_id`, il ramène tous les mouvements de
            # l'entrepôt pour les trier ensuite — un client n'a pas à payer le
            # temps de lecture du stock des autres.
            qty_map.update(
                snapshot._compute_qty_at_date(history_date, owner_id=owner.id)
            )

        precision = self.env["decimal.precision"].precision_get(
            "Product Unit of Measure"
        )
        partners = self.env["res.partner"].sudo()
        products = self.env["product.product"].sudo()
        locations = self.env["stock.location"].sudo()
        lots = self.env["stock.lot"].sudo()
        allowed = set(owner_partners.ids)
        lines = []
        for (owner_id, location_id, product_id, lot_id), qty in qty_map.items():
            if owner_id not in allowed or round(qty, precision) <= 0:
                continue
            lines.append(
                _PortalStockLine(
                    products.browse(product_id),
                    locations.browse(location_id),
                    lots.browse(lot_id) if lot_id else lots,
                    partners.browse(owner_id),
                    qty,
                )
            )
        lines.sort(
            key=lambda line: (
                line.product_id.display_name,
                line.location_id.complete_name,
            )
        )
        return lines

    @api.model
    def _wms_allowed_owner_partners(self):
        """Les propriétaires que l'utilisateur courant a le droit de lire.

        Règle de résolution : son partenaire commercial et toute sa descendance,
        pour qu'un utilisateur au niveau société voie ses sites. Un utilisateur
        interne n'est pas contraint ici : le cloisonnement du back-office est
        porté par les règles d'enregistrement.
        """
        if not self.env.user.share:
            return None
        commercial = self.env.user.partner_id.commercial_partner_id
        return (
            self.env["res.partner"]
            .sudo()
            .search([("id", "child_of", commercial.id)])
        )

    def _wms_lines(self):
        """Les lignes de cet export, résolues depuis son périmètre et sa date.

        `owner_partner_ids` est écrit par le contrôleur — mais le modèle porte
        `perm_create` pour le groupe portail et aucune règle d'enregistrement :
        un client peut forger un export au périmètre d'un autre, puis en
        demander le rendu, l'enregistrement étant le sien. La résolution
        historique étant élevée, plus aucune règle ne l'arrêterait. Le
        périmètre demandé est donc réintersecté ici, au moment du rendu, avec
        ce que l'appelant a le droit de lire.
        """
        self.ensure_one()
        # Le périmètre demandé est lu en élévation : sur un export forgé, il
        # nomme des partenaires que l'appelant n'a pas le droit de lire, et la
        # lecture ordinaire lèverait `AccessError` — un refus par accident,
        # dépendant des règles de `res.partner`. C'est l'intersection qui doit
        # décider, et elle seule.
        demandes = self.sudo().owner_partner_ids
        autorises = self._wms_allowed_owner_partners()
        if autorises is not None:
            demandes &= autorises
        return self._wms_stock_lines(demandes.with_env(self.env), self.history_date)
