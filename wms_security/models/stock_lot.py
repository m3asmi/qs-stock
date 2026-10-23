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

    def _wms_guarded_lots(self):
        # Un lot sans société peut servir une société 3PL : il reste gardé.
        return self.filtered(lambda lot: not lot.company_id or lot.company_id.wms_3pl)

    def _wms_may_delete(self):
        return (
            self.env.su
            or self.env.uid == SUPERUSER_ID
            or self.env.user.has_group("stock.group_stock_manager")
        )

    def write(self, vals):
        # Passé dans une société hors 3PL, un lot gardé se supprimerait sans
        # responsable.
        if (
            vals.get("company_id")
            and not self.env["res.company"].browse(vals["company_id"]).wms_3pl
            and self._wms_guarded_lots()
            and not self._wms_may_delete()
        ):
            raise UserError(
                self.env._(
                    "Only a stock manager can move a lot out of a 3PL company."
                )
            )
        return super().write(vals)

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
        # passent ; un lot d'une société hors 3PL suit Odoo.
        if self._wms_guarded_lots() and not self._wms_may_delete():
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
