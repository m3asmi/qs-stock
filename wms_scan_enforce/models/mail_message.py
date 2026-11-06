# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le message « Scanner indisponible » du fil d'un bon ne se modifie ni ne se
supprime, et ne se crée que par la déclaration (même règle que la trace de
traçabilité palette de ``wms_pallet``)."""

from odoo import api, models
from odoo.exceptions import AccessError

from .stock_picking import (
    SCANNER_UNAVAILABLE_MESSAGE_KEY,
    SCANNER_UNAVAILABLE_MESSAGE_TOKEN,
)


class MailMessage(models.Model):
    _inherit = "mail.message"

    def _wms_scanner_unavailable_subtype(self):
        return self.env.ref(
            "wms_scan_enforce.mt_scanner_unavailable", raise_if_not_found=False
        )

    def _wms_scanner_unavailable_trusted(self):
        return (
            self.env.context.get(SCANNER_UNAVAILABLE_MESSAGE_KEY)
            is SCANNER_UNAVAILABLE_MESSAGE_TOKEN
        )

    @api.model_create_multi
    def create(self, vals_list):
        # Jugé sur les messages créés : un sous-type par défaut (contexte
        # ``default_subtype_id``) s'ajoute après les valeurs passées.
        messages = super().create(vals_list)
        subtype = self._wms_scanner_unavailable_subtype()
        if (
            subtype
            and messages.filtered(lambda message: message.subtype_id == subtype)
            and not self._wms_scanner_unavailable_trusted()
        ):
            raise AccessError(
                self.env._(
                    "The scanner unavailability message is written by its "
                    "declaration."
                )
            )
        return messages

    def write(self, vals):
        subtype = self._wms_scanner_unavailable_subtype()
        if subtype and (
            self.filtered(lambda message: message.subtype_id == subtype)
            or vals.get("subtype_id") == subtype.id
        ):
            raise AccessError(
                self.env._("The scanner unavailability message cannot be changed.")
            )
        return super().write(vals)

    def unlink(self):
        subtype = self._wms_scanner_unavailable_subtype()
        if subtype and self.filtered(lambda message: message.subtype_id == subtype):
            # Refusé avant le contrôle d'accès, que suivrait @api.ondelete.
            # pylint: disable-next=no-raise-unlink
            raise AccessError(
                self.env._("The scanner unavailability message cannot be changed.")
            )
        return super().unlink()
