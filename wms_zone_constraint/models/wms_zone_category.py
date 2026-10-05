# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import fields, models


class WmsZoneCategory(models.Model):
    """Storage category for warehouse zones.

    Used to declare incompatible pairings between product storage categories
    and zone storage categories (e.g. fresh produce ≠ fish).
    """

    _name = "wms.zone.category"
    _description = "Zone Storage Category"
    _order = "name"

    name = fields.Char(string="Category Name", required=True, translate=True)
    code = fields.Char(
        index=True,
        help="Short technical code, never translated: what an operator reads "
        "on the chamber plan and in the location engine's messages.",
    )
    active = fields.Boolean(
        default=True,
        help="Uncheck to disable this category without deleting it "
        "(useful during data migration to bypass the zone constraint).",
    )
    incompatible_category_ids = fields.Many2many(
        comodel_name="wms.zone.category",
        relation="wms_zone_category_incompatible_rel",
        column1="category_id",
        column2="incompatible_id",
        string="Incompatible Categories",
        help="Products assigned to any of these categories cannot be moved "
        "into zones that carry this category.",
    )

    def is_incompatible_with(self, other):
        """Return True if self and other are mutually incompatible.

        The check is bidirectional so a single-sided declaration (A -> B) also
        blocks the reverse direction (B -> A) without requiring both pairs to be
        entered. Design choice: evaluate symmetry at check-time rather than
        mirroring writes to avoid data drift.
        """
        self.ensure_one()
        return other in self.incompatible_category_ids or self in other.incompatible_category_ids
