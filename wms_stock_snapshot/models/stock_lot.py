# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import fields, models


class StockLot(models.Model):
    _inherit = "stock.lot"

    # Posée par l'alerte DLC quand elle crée l'activité : l'échéance de
    # l'activité se reporte, cette date non. Une activité traitée n'est pas
    # recréée tant que la DLC alertée reste celle-ci.
    wms_dlc_alerted_expiry = fields.Date(
        string="Alerted Expiry Date",
        readonly=True,
        copy=False,
        help="Expiry date for which the expiry alert last scheduled an activity.",
    )
