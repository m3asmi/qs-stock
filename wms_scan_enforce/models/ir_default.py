# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une marque de scan n'a jamais de valeur par défaut (relecture 25, décision
du lead du 04/11/2026).

Toute valeur par défaut personnelle passe par ``ir.default`` : posée sur la
marque d'une ligne de mouvement, elle marquerait les lignes que l'écran crée
sans scan. Hors sudo, refusée à la création comme à l'écriture."""

from odoo import api, models
from odoo.exceptions import AccessError

from .stock_move_line import _PALLET_SWAP_FIELDS
from .stock_picking import _EXIT_CONTROL_FIELDS

_MARK_FIELDS = ("barcode_scanned", "barcode_scan_state")


class IrDefault(models.Model):
    _inherit = "ir.default"

    # Jugé après super(), dans un point de sauvegarde : un refus attrapé ne
    # laisse aucune valeur par défaut enregistrée (relecture 26).
    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            defaults = super().create(vals_list)
            defaults._wms_check_no_scan_mark()
        return defaults

    def write(self, vals):
        with self.env.cr.savepoint():
            result = super().write(vals)
            self._wms_check_no_scan_mark()
        return result

    def _wms_check_no_scan_mark(self):
        if self.env.su:
            return
        names = {
            default.field_id.name
            for default in self.sudo()
            if default.field_id.model == "stock.move.line"
        }
        if names.intersection(_MARK_FIELDS):
            raise AccessError(
                self.env._("A move line's scan mark never has a default value.")
            )
        # The pallet change and its approval too: the scan alone sets them.
        if names.intersection(_PALLET_SWAP_FIELDS):
            raise AccessError(
                self.env._("The pallet change of a move line is recorded by the scan.")
            )
        # The exit control too: its button alone sets it.
        if any(
            default.field_id.model == "stock.picking"
            and default.field_id.name in _EXIT_CONTROL_FIELDS
            for default in self.sudo()
        ):
            raise AccessError(self.env["stock.picking"]._wms_exit_control_forged_error())
