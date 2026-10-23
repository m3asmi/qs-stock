# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import SUPERUSER_ID, api, models
from odoo.exceptions import UserError


class StockLot(models.Model):
    """Un lot qui a servi ne s'efface pas (exigence MKZ du 12 octobre 2026).

    Odoo laisse tout utilisateur du stock supprimer un lot, et les lignes de
    mouvement comme les lignes de lot des palettes le perdent alors en silence
    (``ondelete='set null'``) : l'historique d'un lot sorti disparaîtrait.
    """

    _inherit = "stock.lot"

    @api.ondelete(at_uninstall=False)
    def _unlink_except_traced_wms(self):
        traced = self._wms_traced_lots()
        if traced:
            raise UserError(
                self.env._(
                    "Lot %(lots)s appears in stock moves or on pallets: it cannot "
                    "be deleted, its history must stay traceable.",
                    lots=", ".join(traced.mapped("display_name")),
                )
            )
        # sudo() et le superutilisateur (installation, tâches planifiées)
        # passent. Un lot sans société peut servir une société 3PL : il reste
        # gardé ; celui d'une autre société suit Odoo.
        if (
            self.filtered(lambda lot: not lot.company_id or lot.company_id.wms_3pl)
            and not self.env.su
            and self.env.uid != SUPERUSER_ID
            and not self.env.user.has_group("stock.group_stock_manager")
        ):
            raise UserError(self.env._("Only a stock manager can delete a lot."))

    def _wms_traced_lots(self):
        # sudo : une ligne d'un autre propriétaire ou d'une autre société que
        # l'utilisateur ne voit pas compte aussi.
        groups = self.env["stock.move.line"].sudo()._read_group(
            [("lot_id", "in", self.ids)], ["lot_id"]
        )
        lot_ids = {lot.id for (lot,) in groups}
        # `wms_pallet` dépend de ce module : sa table n'existe que s'il est installé.
        if "wms.pallet.lot" in self.env:
            groups = (
                self.env["wms.pallet.lot"]
                .sudo()
                .with_context(active_test=False)
                ._read_group([("lot_id", "in", self.ids)], ["lot_id"])
            )
            lot_ids |= {lot.id for (lot,) in groups}
        return self.filtered(lambda lot: lot.id in lot_ids)
