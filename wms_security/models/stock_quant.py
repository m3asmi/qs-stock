# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import SUPERUSER_ID, models
from odoo.exceptions import UserError


class StockQuant(models.Model):
    """Le magasinier compte, un responsable applique (décision du 9 octobre 2026).

    En Odoo 20, tout utilisateur du stock applique un écart d'inventaire, donc
    change la quantité de la palette d'un client. Chaque chemin, ligne, assistant
    d'en-tête, conflit, « Mettre à jour la quantité » ou scanner, passe par
    ``_apply_inventory`` : la règle s'y pose, avant toute écriture. Elle juge
    l'utilisateur réel, que ``sudo()`` conserve ; seul le superutilisateur
    (installation, tâches planifiées, données de démonstration) passe sans être
    responsable de stock. La règle ne vaut que pour les quants d'une société
    logistique 3PL (``res.company.wms_3pl``) : celle du quant, ou, pour un
    emplacement partagé sans société, la société courante, à laquelle le cœur
    attribue alors le mouvement (``_get_inventory_move_values``).
    """

    _inherit = "stock.quant"

    def _apply_inventory(self, date=None):
        if (
            self.env.uid != SUPERUSER_ID
            and self.filtered(
                lambda quant: (quant.company_id or self.env.company).wms_3pl
            )
            and not self.env.user.has_group("stock.group_stock_manager")
        ):
            raise UserError(
                self.env._(
                    "Only a stock manager can apply an inventory difference: "
                    "the storekeeper counts, a manager applies."
                )
            )
        return super()._apply_inventory(date)
