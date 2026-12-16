# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import SUPERUSER_ID, api, models


class StockQuant(models.Model):
    """Pas de livraison négative, sans porte dérobée (décision du 9 octobre 2026).

    ``stock_no_negative`` saute sa règle quand le contexte porte
    ``skip_negative_qty_check`` : un appel distant pose n'importe quelle clé de
    contexte, et un utilisateur validerait ainsi une sortie au-delà du stock.
    Rien dans le métier, les modules OCA ni le cœur d'Odoo ne pose cette clé :
    seul le superutilisateur la garde. Le stock s'écrit toujours en
    ``sudo()`` (``stock.quant._update_available_quantity``) : c'est donc
    l'utilisateur réel, que ``sudo()`` conserve, qui décide, pas ``env.su``.
    Les cases « stock négatif permis » de l'article, de sa catégorie et de
    l'emplacement restent un choix de configuration du responsable de stock.
    """

    _inherit = "stock.quant"

    @api.constrains("product_id", "quantity")
    def check_negative_qty(self):
        quants = self
        if (
            self.env.context.get("skip_negative_qty_check")
            and self.env.uid != SUPERUSER_ID
        ):
            quants = self.with_context(skip_negative_qty_check=False)
        return super(StockQuant, quants).check_negative_qty()
