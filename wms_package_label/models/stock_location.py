# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# TASK-072 (G-15, UAT-25): the business requirement itself warns that the batch print
# order can produce the exact defect it is meant to avoid if the real racking
# direction is guessed wrong. wms_print_direction is therefore a data field on
# stock.location, never a hard-coded reverse=True in the wizard below -- a
# wrong chamber can be corrected in place, without a new delivery.
#
# This field is deliberately left without a Python-level default. It can be
# declared once on an ancestor location or, when the optional TASK-071 chamber
# relation is present, on any location assigned to that chamber. Giving it a
# selection default would make every freshly created stock.location "declare"
# a value and would defeat both resolution paths silently.
#
# This module also reads stock.package -- the underlying Odoo package that a
# Palette wraps via wms.pallet.package_id in the Pallet reference data
# (Référentiel palette) -- but wms_package_label carries no manifest
# dependency on wms_pallet, so it never reads or writes wms.pallet itself.


class StockLocation(models.Model):
    _inherit = "stock.location"

    wms_print_direction = fields.Selection(
        selection=[
            ("mur_vers_couloir", "Wall to corridor (descending depth)"),
            ("couloir_vers_mur", "Corridor to wall (ascending depth)"),
        ],
        string="Pallet label print direction",
        help="Declared on an ancestor or a location assigned to the chamber. "
        "The batch pallet label print wizard resolves the chamber setting "
        "first, then walks the package location's ancestors, and defaults "
        "to 'Wall to corridor' when neither path declares one.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        locations = super().create(vals_list)
        if any(
            "wms_print_direction" in vals or "wms_chamber_id" in vals
            for vals in vals_list
        ):
            locations._check_wms_chamber_print_direction()
        return locations

    def write(self, vals):
        result = super().write(vals)
        if "wms_print_direction" in vals or "wms_chamber_id" in vals:
            self._check_wms_chamber_print_direction()
        return result

    def _check_wms_chamber_print_direction(self):
        """Keep optional TASK-071 chamber configuration unambiguous."""
        if "wms_chamber_location_ids" not in self._fields:
            return
        chambers = self.mapped("wms_chamber_id")
        for chamber in chambers.sorted("id"):
            # Serialize configuration changes per chamber. Without this lock,
            # opposite directions written concurrently could both pass a
            # read/check constraint under READ COMMITTED isolation.
            self.env.cr.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)",
                (72072, chamber.id),
            )
            chamber.invalidate_recordset(["wms_chamber_location_ids"])
            chamber_locations = chamber.wms_chamber_location_ids
            chamber_locations.invalidate_recordset(["wms_print_direction"])
            directions = set(
                chamber_locations.filtered("wms_print_direction").mapped(
                    "wms_print_direction"
                )
            )
            if len(directions) > 1:
                raise ValidationError(
                    _(
                        "Locations in the same chamber must use one pallet "
                        "label print direction."
                    )
                )
