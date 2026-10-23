# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import SUPERUSER_ID, api, models
from odoo.exceptions import UserError


class StockInventory(models.Model):
    """Seul un responsable termine un ajustement d'inventaire.

    OCA ``stock_inventory`` laisse tout utilisateur du stock clore un ajustement.
    Même règle que ``stock.quant._apply_inventory`` : le magasinier compte, un
    responsable applique les comptages puis termine. Seulement pour un
    ajustement d'une société logistique 3PL (``res.company.wms_3pl``) ou sans
    société ; les autres sociétés suivent Odoo.
    """

    _inherit = "stock.inventory"

    def _wms_check_can_finish(self):
        if self.env.su or self.env.uid == SUPERUSER_ID:
            return
        if not self.filtered(
            lambda inventory: not inventory.company_id or inventory.company_id.wms_3pl
        ):
            return
        if not self.env.user.has_group("stock.group_stock_manager"):
            raise UserError(
                self.env._(
                    "Only a stock manager can finish an inventory adjustment: "
                    "the storekeeper counts, a manager applies the counts."
                )
            )

    # The state field is writable by every stock user (OCA ir.access.csv):
    # writing it to done directly would bypass the button.
    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        # Checked on the created records: a context default can set the state.
        records.filtered(lambda record: record.state == "done")._wms_check_can_finish()
        return records

    def write(self, vals):
        # Passé dans une société hors 3PL, l'ajustement sortirait de la règle.
        leaves_3pl = vals.get("company_id") and not (
            self.env["res.company"].browse(vals["company_id"]).wms_3pl
        )
        if vals.get("state") == "done" or leaves_3pl:
            self._wms_check_can_finish()
        result = super().write(vals)
        # Et sur la société d'arrivée : terminé en passant dans une société
        # 3PL, il y entrerait sans responsable.
        if vals.get("state") == "done" or "company_id" in vals:
            self.filtered(lambda record: record.state == "done")._wms_check_can_finish()
        return result

    def action_state_to_done(self):
        self._wms_check_can_finish()
        return super().action_state_to_done()
