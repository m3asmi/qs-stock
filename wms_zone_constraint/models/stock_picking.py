# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import models

from .wms_zone_derogation import _INTERNAL_WRITE


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def _wms_backorder_ancestors(self):
        """These transfers and the transfers they are backorders of, up the
        chain."""
        pickings = self
        parents = pickings.backorder_id
        while parents - pickings:
            pickings |= parents
            parents = pickings.backorder_id
        return pickings

    def _wms_regularize_corrective_derogations(self):
        """An active derogation whose corrective transfer is now complete is
        regularized: the goods have left the incompatible zone. Checked on the
        validation of the transfer and of each of its backorders."""
        done = self.filtered(lambda picking: picking.state == "done")
        if not done:
            return
        # sudo : celui qui valide le transfert (un magasinier, un cariste) n'a
        # pas forcément le droit d'écrire une dérogation, ni de la voir dans
        # une autre société ; la régularisation découle de la validation, elle
        # n'est pas une décision de sa part.
        done = done.sudo()
        derogations = self.env["wms.zone.derogation"].sudo().search(
            [
                ("state", "=", "active"),
                (
                    "corrective_picking_id",
                    "in",
                    done._wms_backorder_ancestors().ids,
                ),
            ]
        )
        derogations.filtered(
            lambda derog: derog._wms_corrective_transfer_complete()
        ).with_context(wms_zone_derogation_internal_write=_INTERNAL_WRITE).write(
            {"state": "regularized"}
        )
