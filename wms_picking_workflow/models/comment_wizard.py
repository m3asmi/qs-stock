# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import models


class CommentWizard(models.TransientModel):
    _inherit = "comment.wizard"

    def add_comment(self):
        self.ensure_one()
        if self.res_model == "stock.picking":
            picking = self.env["stock.picking"].browse(self.res_id)
            # The OCA wizard writes comments before the picking action.
            picking._wms_check_shipment_tier_action(self.review_ids)
            if self.validate_reject in ("validate", "reject") and (
                picking._wms_check_reception_admin_approval_access(self.review_ids)
            ):
                self.review_ids = picking._wms_reception_admin_reviews(
                    self.validate_reject
                )
        return super().add_comment()
