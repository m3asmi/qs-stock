# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import models


class CommentWizard(models.TransientModel):
    _inherit = "comment.wizard"

    def add_comment(self):
        self.ensure_one()
        if self.res_model == "stock.picking":
            picking = self.env["stock.picking"].browse(self.res_id)
            # Validate the target before OCA writes to the selected reviews.
            picking._wms_check_shipment_tier_action(self.review_ids)
            if self.validate_reject in ("validate", "reject") and (
                picking._wms_check_reception_admin_approval_access(self.review_ids)
            ):
                self.review_ids = picking._wms_reception_admin_reviews(
                    self.validate_reject
                )
            if (
                self.validate_reject == "reject"
                and picking.company_id.wms_3pl
                and picking.picking_type_code in ("incoming", "outgoing")
            ):
                picking._rejected_tier(self.review_ids, reason=self.comment)
                picking._update_counter({"review_deleted": True})
                return
        return super().add_comment()
