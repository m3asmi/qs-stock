# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import AccessError


class QsStockSsccSettings(models.TransientModel):
    """SSCC settings of a company, for the inventory administrator.

    The settings live on the company, which only an administrator may write: this form lets
    the inventory administrator change these two fields, and nothing else of the company.
    """

    _name = "qs.stock.sscc.settings"
    _description = "SSCC Settings"

    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        domain=lambda self: [("id", "in", self.env.companies.ids)],
    )
    gs1_company_prefix = fields.Char(
        string="GS1 Company Prefix",
        compute="_compute_settings",
        store=True,
        readonly=False,
        help="Company prefix allocated by GS1 (4 to 12 digits). Without it, pallets keep "
        "the native package name instead of an SSCC.",
    )
    sscc_extension_digit = fields.Integer(
        string="SSCC Extension Digit",
        compute="_compute_settings",
        store=True,
        readonly=False,
        help="First digit of the SSCC (0 to 9), chosen by the company.",
    )

    @api.depends("company_id")
    def _compute_settings(self):
        for wizard in self:
            wizard.gs1_company_prefix = wizard.company_id.qs_gs1_company_prefix
            wizard.sscc_extension_digit = wizard.company_id.qs_sscc_extension_digit

    def action_save(self):
        self.ensure_one()
        if not self.env.user.has_group("stock.group_stock_manager"):
            raise AccessError(
                self.env._("Only an inventory administrator can change SSCC settings.")
            )
        if self.company_id not in self.env.user.company_ids:
            raise AccessError(self.env._("You cannot change the SSCC settings of this company."))
        # sudo: an inventory administrator may not write the company; only these two fields.
        self.company_id.sudo().write(
            {
                "qs_gs1_company_prefix": self.gs1_company_prefix or False,
                "qs_sscc_extension_digit": self.sscc_extension_digit,
            }
        )
        return {"type": "ir.actions.act_window_close"}
