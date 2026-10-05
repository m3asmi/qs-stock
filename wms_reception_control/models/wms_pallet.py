# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from odoo import _, fields, models
from odoo.exceptions import UserError


class WmsPallet(models.Model):
    _inherit = "wms.pallet"

    wms_missing_lot = fields.Boolean(
        string="Lot to Complete",
        compute="_compute_reception_control_tags",
        search="_search_wms_missing_lot",
    )
    wms_missing_dlc = fields.Boolean(
        string="Expiry Date to Complete",
        compute="_compute_reception_control_tags",
        search="_search_wms_missing_dlc",
    )

    def _compute_reception_control_tags(self):
        tagged_lot = (
            self.env["wms.reception.control.line"]
            .search(
                [("pallet_id", "in", self.ids), ("missing_lot", "=", True)]
            )
            .pallet_id
        )
        tagged_dlc = (
            self.env["wms.reception.control.line"]
            .search(
                [("pallet_id", "in", self.ids), ("missing_dlc", "=", True)]
            )
            .pallet_id
        )
        for pallet in self:
            pallet.wms_missing_lot = pallet in tagged_lot
            pallet.wms_missing_dlc = pallet in tagged_dlc

    def _search_wms_missing_lot(self, operator, value):
        return self._search_reception_control_tag(
            "missing_lot", operator, value
        )

    def _search_wms_missing_dlc(self, operator, value):
        return self._search_reception_control_tag(
            "missing_dlc", operator, value
        )

    def _search_reception_control_tag(self, field_name, operator, value):
        if operator not in ("=", "!=") or not isinstance(value, bool):
            raise UserError(
                _("Missing-data pallet tags only support boolean searches.")
            )
        pallet_ids = (
            self.env["wms.reception.control.line"]
            .search([(field_name, "=", True), ("pallet_id", "!=", False)])
            .pallet_id.ids
        )
        positive = (operator == "=" and value) or (
            operator == "!=" and not value
        )
        return [("id", "in" if positive else "not in", pallet_ids)]
