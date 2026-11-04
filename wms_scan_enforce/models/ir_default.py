# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une marque de scan n'a jamais de valeur par défaut (relecture 25, décision
du lead du 04/11/2026).

Toute valeur par défaut personnelle passe par ``ir.default`` : posée sur la
marque d'une ligne de mouvement, elle marquerait les lignes que l'écran crée
sans scan. Hors sudo, refusée à la création comme à l'écriture."""

from odoo import api, models
from odoo.exceptions import AccessError

_MARK_FIELDS = ("barcode_scanned", "barcode_scan_state")


class IrDefault(models.Model):
    _inherit = "ir.default"

    @api.model_create_multi
    def create(self, vals_list):
        defaults = super().create(vals_list)
        defaults._wms_check_no_scan_mark()
        return defaults

    def write(self, vals):
        result = super().write(vals)
        self._wms_check_no_scan_mark()
        return result

    def _wms_check_no_scan_mark(self):
        if self.env.su:
            return
        if any(
            default.field_id.model == "stock.move.line"
            and default.field_id.name in _MARK_FIELDS
            for default in self.sudo()
        ):
            raise AccessError(
                self.env._("A move line's scan mark never has a default value.")
            )
