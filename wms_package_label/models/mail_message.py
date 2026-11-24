# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Keep pallet-label PDF evidence separate from editable chatter notes."""

from odoo import _, api, models
from odoo.exceptions import AccessError


_WMS_LABEL_PRINT_TOKEN = object()


class MailMessage(models.Model):
    _inherit = "mail.message"

    def _wms_label_print_subtype(self):
        return self.env.ref(
            "wms_package_label.mt_pallet_label_print_audit",
            raise_if_not_found=False,
        )

    @api.model_create_multi
    def create(self, vals_list):
        subtype = self._wms_label_print_subtype()
        if subtype:
            default_subtype = (
                self.default_get(["subtype_id"]).get("subtype_id")
                if any("subtype_id" not in vals for vals in vals_list)
                else False
            )
            creates_evidence = any(
                str(vals.get("subtype_id", default_subtype)) == str(subtype.id)
                for vals in vals_list
            )
            if (
                creates_evidence
                and self.env.context.get("wms_package_label_print_token")
                is not _WMS_LABEL_PRINT_TOKEN
            ):
                raise AccessError(
                    _("Pallet label print evidence cannot be created manually.")
                )
        return super().create(vals_list)

    def _wms_label_print_evidence(self):
        subtype = self._wms_label_print_subtype()
        return self.filtered(lambda message: subtype and message.subtype_id == subtype)

    def write(self, vals):
        subtype = self._wms_label_print_subtype()
        promotes_to_evidence = subtype and str(vals.get("subtype_id")) == str(subtype.id)
        if self._wms_label_print_evidence() or promotes_to_evidence:
            raise AccessError(_("Pallet label print evidence is immutable."))
        return super().write(vals)

    def unlink(self):
        if not self.env.su and self._wms_label_print_evidence():
            # mail.thread unlinks a pallet's messages under sudo when the
            # pallet is deleted; the normal user's direct path remains closed.
            # pylint: disable-next=no-raise-unlink
            raise AccessError(_("Pallet label print evidence is immutable."))
        return super().unlink()
