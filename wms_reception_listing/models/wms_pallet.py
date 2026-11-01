# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, models
from odoo.exceptions import UserError


class WmsPallet(models.Model):
    _inherit = "wms.pallet"

    def _wms_action_print_labels(self):
        """Imprimer les étiquettes de ces palettes en un seul lot, dans l'ordre
        de profondeur de l'impression par lot (§28) : la palette destinée au
        fond du rayon d'abord.

        Une palette s'étiquette par son colis : celle qui n'en a pas encore est
        nommée, plutôt qu'écartée en silence d'un lot qui paraîtrait complet.
        """
        if not self:
            raise UserError(_("There is no pallet to label."))
        missing = self.filtered(lambda pallet: not pallet.package_id)
        if missing:
            raise UserError(
                _(
                    "These pallets have no package yet and cannot be labelled: %s",
                    ", ".join(missing.mapped("name")),
                )
            )
        return self.package_id._wms_action_print_labels()
