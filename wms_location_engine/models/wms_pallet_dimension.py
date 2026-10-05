# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import fields, models


class WmsPalletDimension(models.Model):
    """Bridge between ``wms.pallet.dimension`` (business reference,
    TASK-051) and ``stock.package.type`` (Odoo native packaging).

    This field is the single link that makes criterion 7 (dimension) work:
    the engine queries ``stock.storage.category.capacity_ids`` keyed on
    ``package_type_id`` to know which storage categories accept this pallet
    format.  When empty, criterion 7 cannot be evaluated for this dimension
    and is silently skipped (fail-open for dimension alone — a pallet too
    large for a slot is an operational nuisance, not a food-safety incident).
    """

    _inherit = "wms.pallet.dimension"

    wms_package_type_id = fields.Many2one(
        comodel_name="stock.package.type",
        string="Odoo Package Type",
        help="Odoo native package type corresponding to this pallet format. "
        "Links to the capacities declared on storage categories "
        "(stock.storage.category.capacity).  When empty, criterion 7 "
        "(dimension) is ignored for this format — the engine cannot "
        "evaluate it.",
    )
