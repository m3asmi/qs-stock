# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ResCompany(models.Model):
    _inherit = "res.company"

    qs_inventory_recount_threshold = fields.Float(
        string="Recount Threshold (%)",
        default=5.0,
        help="An inventory count that differs from the on-hand quantity by more than "
        "this percentage needs a recount, and its campaign is applied only by a variance "
        "validator who counted none of these lines. A count on a zero on-hand quantity "
        "differs by 100 %.",
    )

    @api.constrains("qs_inventory_recount_threshold")
    def _check_qs_inventory_recount_threshold(self):
        if any(company.qs_inventory_recount_threshold < 0 for company in self):
            raise ValidationError(self.env._("The recount threshold cannot be negative."))
