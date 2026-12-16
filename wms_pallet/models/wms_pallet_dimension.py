# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class WmsPalletDimension(models.Model):
    """Palette format reference data — dimensions shared by every ``wms.pallet``.

    A format is a physical description, not a per-palette measurement: several
    thousand palettes share one record, so the cotes live here rather than being
    repeated on every ``wms.pallet``.
    """

    _name = "wms.pallet.dimension"
    _description = "Pallet Dimension"
    _order = "name"

    name = fields.Char(required=True, translate=True)
    length_mm = fields.Integer(string="Length (mm)", required=True)
    width_mm = fields.Integer(string="Width (mm)", required=True)
    height_mm = fields.Integer(string="Height (mm)", required=True)
    thickness_mm = fields.Integer(string="Thickness (mm)")
    empty_weight_kg = fields.Float(string="Empty Weight (kg)", digits="Stock Weight")
    active = fields.Boolean(default=True)
