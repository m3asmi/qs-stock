# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, models
from odoo.exceptions import AccessError


class StockMoveLine(models.Model):
    """Une ligne de mouvement ne s'écrit que par un utilisateur du stock.

    Odoo donne à tout utilisateur interne la création, l'écriture et la
    suppression des lignes de mouvement. Un profil sans rôle de stock (ADV,
    qualité, comptabilité) changerait alors par appel direct la quantité d'une
    ligne faite (les quants suivent), un scan ou un lot (décision du 16 octobre
    2026). Les flux d'Odoo qui en créent pour d'autres utilisateurs tournent en
    sudo et ne sont pas touchés.
    """

    _inherit = "stock.move.line"

    def _wms_check_stock_user(self):
        if not self.env.su and not self.env.user.has_group("stock.group_stock_user"):
            raise AccessError(
                self.env._("Only a stock user can create, change or delete a move line.")
            )

    @api.model_create_multi
    def create(self, vals_list):
        self._wms_check_stock_user()
        return super().create(vals_list)

    def write(self, vals):
        self._wms_check_stock_user()
        return super().write(vals)

    def unlink(self):
        self._wms_check_stock_user()
        return super().unlink()
