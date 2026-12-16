# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class StockMove(models.Model):
    _inherit = "stock.move"

    wms_announced_lot_id = fields.Many2one(
        comodel_name="stock.lot",
        string="Announced Lot",
        readonly=True,
        # Recopié par le reliquat (``_split`` passe par ``copy_data``) : la
        # demande restante garde son lot annoncé.
        copy=True,
        index="btree_not_null",
        help="Lot annoncé par le listing client pour cette demande.",
    )

    def _prepare_merge_moves_distinct_fields(self):
        """Un mouvement par (article, lot) annoncé : deux lots ne fusionnent pas.

        Le cœur ne distingue pas les mouvements par lot ; sans ce champ, les
        demandes de deux lots d'un même article se confondent à la
        confirmation et le lot annoncé disparaît de la réception.
        """
        return super()._prepare_merge_moves_distinct_fields() + [
            "wms_announced_lot_id"
        ]

    def _action_cancel(self):
        """Toute annulation de mouvements qui annule une réception de listing
        — bouton, annulation propagée, appel serveur — en tire la suite."""
        result = super()._action_cancel()
        self.picking_id._wms_cancel_listing_receptions()
        return result
