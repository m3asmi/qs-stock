# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from odoo import _, api, models
from odoo.exceptions import AccessError, ValidationError


class IrAttachment(models.Model):
    """Protect evidence documents from being rebound across controls."""

    _inherit = "ir.attachment"

    _RECEPTION_CONTROL_MODEL = "wms.reception.control"

    @api.model_create_multi
    def create(self, vals_list):
        self._check_reception_control_targets(vals_list)
        attachments = super().create(vals_list)
        attachments._check_reception_control_ownership()
        attachments._invalidate_reception_tier_approvals()
        return attachments

    def write(self, vals):
        self._check_reception_control_write(vals)
        controls = self._get_reception_controls()
        result = super().write(vals)
        self._check_reception_control_ownership()
        (controls | self._get_reception_controls())._invalidate_tier_approvals()
        return result

    def unlink(self):
        self._get_reception_controls()._invalidate_tier_approvals()
        return super().unlink()

    @api.model
    def _check_reception_control_targets(self, vals_list):
        for vals in vals_list:
            if vals.get("res_model") != self._RECEPTION_CONTROL_MODEL:
                continue
            control = self.env[self._RECEPTION_CONTROL_MODEL].browse(
                vals.get("res_id")
            ).exists()
            if not control:
                raise ValidationError(
                    _("A reception-control attachment must reference its control.")
                )
            self._check_reception_control_company(control, vals.get("company_id"))

    def _check_reception_control_write(self, vals):
        for attachment in self:
            res_model = vals.get("res_model", attachment.res_model)
            res_id = vals.get("res_id", attachment.res_id)
            if attachment.res_model == self._RECEPTION_CONTROL_MODEL and (
                res_model != self._RECEPTION_CONTROL_MODEL
                or res_id != attachment.res_id
            ):
                raise AccessError(
                    _("A reception-control attachment cannot be rebound.")
                )
            if res_model != self._RECEPTION_CONTROL_MODEL:
                continue
            control = self.env[self._RECEPTION_CONTROL_MODEL].browse(res_id).exists()
            if not control:
                raise ValidationError(
                    _("A reception-control attachment must reference its control.")
                )
            self._check_reception_control_company(
                control, vals.get("company_id", attachment.company_id.id)
            )

    def _check_reception_control_ownership(self):
        for attachment in self.filtered(
            lambda item: item.res_model == self._RECEPTION_CONTROL_MODEL
        ):
            control = self.env[self._RECEPTION_CONTROL_MODEL].browse(
                attachment.res_id
            ).exists()
            if not control:
                raise ValidationError(
                    _("A reception-control attachment must reference its control.")
                )
            self._check_reception_control_company(control, attachment.company_id.id)

    @api.model
    def _check_reception_control_company(self, control, company_id):
        if control != control._filtered_access("write"):
            raise AccessError(
                _("You are not allowed to attach a document to this control.")
            )
        if company_id != control.company_id.id:
            raise ValidationError(
                _("The attachment company must match the reception control company.")
            )

    def _get_reception_controls(self):
        return self.env[self._RECEPTION_CONTROL_MODEL].browse(
            [
                attachment.res_id
                for attachment in self
                if attachment.res_model == self._RECEPTION_CONTROL_MODEL
                and attachment.res_id
            ]
        ).exists()

    def _invalidate_reception_tier_approvals(self):
        self._get_reception_controls()._invalidate_tier_approvals()
