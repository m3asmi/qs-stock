# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

"""Route Lot to complete / Expiry date to complete for Pallet reference data."""

from odoo import _, api, models
from odoo.exceptions import AccessError

from .wms_pallet_lot import _TRACEABILITY_AUDIT_TOKEN


class MailActivity(models.Model):  # pylint: disable=too-few-public-methods
    """Route traceability activities to their company/client pallet list."""

    _inherit = "mail.activity"

    def action_open_document(self):
        """Open the exact company/client group represented by the activity."""
        self.ensure_one()
        alert_types = (
            self.env.ref(
                "wms_pallet.activity_type_traceability_follow_up",
                raise_if_not_found=False,
            )
            | self.env.ref(
                "wms_pallet.activity_type_traceability_critical",
                raise_if_not_found=False,
            )
        )
        user_company_ids = self.env.user.company_ids.ids
        representative = (
            self.env["wms.pallet"]
            .with_context(allowed_company_ids=user_company_ids)
            .browse(self.res_id)
            .exists()
        )
        if not representative or not representative.has_access("read"):
            return super().action_open_document()
        if (
            self.res_model == "wms.pallet"
            and self.activity_type_id in alert_types
            and representative.company_id in self.env.user.company_ids
        ):
            representative = representative.with_context(
                allowed_company_ids=representative.company_id.ids
            )
            if not representative.has_access("read"):
                return super().action_open_document()
            return representative.action_open_missing_traceability(
                representative.owner_id.id,
                representative.company_id.id,
            )
        return super().action_open_document()


class MailMessage(models.Model):
    """Protect regulatory traceability messages from later alteration."""

    _inherit = "mail.message"

    @api.model_create_multi
    def create(self, vals_list):
        """Allow audit evidence only from the private line-change path."""
        subtype = self.env.ref(
            "wms_pallet.mt_pallet_traceability_audit",
            raise_if_not_found=False,
        )
        creates_audit = subtype and any(
            vals.get("subtype_id") == subtype.id for vals in vals_list
        )
        trusted = (
            self.env.context.get("wms_traceability_audit_token")
            is _TRACEABILITY_AUDIT_TOKEN
        )
        if creates_audit and not trusted:
            raise AccessError(
                _(
                    "Pallet traceability audit entries cannot be created "
                    "manually."
                )
            )
        return super().create(vals_list)

    def _wms_traceability_audit_messages(self):
        subtype = self.env.ref(
            "wms_pallet.mt_pallet_traceability_audit",
            raise_if_not_found=False,
        )
        return self.filtered(
            lambda message: subtype and message.subtype_id == subtype
        )

    def write(self, vals):
        """Reject mutation of append-only pallet traceability evidence."""
        subtype = self.env.ref(
            "wms_pallet.mt_pallet_traceability_audit",
            raise_if_not_found=False,
        )
        promotes_to_audit = subtype and vals.get("subtype_id") == subtype.id
        trusted = (
            self.env.context.get("wms_traceability_audit_token")
            is _TRACEABILITY_AUDIT_TOKEN
        )
        if self._wms_traceability_audit_messages() or (
            promotes_to_audit and not trusted
        ):
            raise AccessError(
                _("Pallet traceability audit entries are immutable.")
            )
        return super().write(vals)

    def unlink(self):
        """Reject deletion of append-only pallet traceability evidence."""
        if self._wms_traceability_audit_messages():
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise AccessError(
                _("Pallet traceability audit entries are immutable.")
            )
        return super().unlink()
