# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import SUPERUSER_ID, api, models
from odoo.exceptions import UserError


class StockInventory(models.Model):
    """Seul un responsable termine un ajustement d'inventaire.

    OCA ``stock_inventory`` laisse tout utilisateur du stock clore un ajustement.
    Même règle que ``stock.quant._apply_inventory`` : le magasinier compte, un
    responsable applique les comptages puis termine.
    """

    _inherit = "stock.inventory"

    def _wms_check_can_finish(self):
        if self.env.su or self.env.uid == SUPERUSER_ID:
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
        if any(record.state == "done" for record in records):
            self._wms_check_can_finish()
        return records

    def write(self, vals):
        if vals.get("state") == "done":
            self._wms_check_can_finish()
        return super().write(vals)

    def action_state_to_done(self):
        self._wms_check_can_finish()
        return super().action_state_to_done()
