# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Marque des lignes réservées par Odoo hors stratégie (décision du 11 octobre 2026)."""

from odoo import api, fields, models

from .security import check_server_owned


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    wms_native_topup = fields.Boolean(
        string="Réservée hors stratégie",
        readonly=True,
        copy=False,
        help="Ligne créée par la réservation native d'Odoo pour compléter ce "
        "que les palettes de la stratégie du bon de sortie ne couvraient pas.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        check_server_owned(self, vals_list, ["wms_native_topup"])
        return super().create(vals_list)

    def write(self, vals):
        check_server_owned(self, [vals], ["wms_native_topup"])
        return super().write(vals)
