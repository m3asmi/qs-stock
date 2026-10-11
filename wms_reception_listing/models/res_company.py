# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class ResCompany(models.Model):
    """Réglage des palettes multi-lots d'un listing de réception.

    Décision de Rachid du 11 octobre 2026 : une palette qui annonce plusieurs
    lots d'un même article n'est acceptée que si la société le permet. Le
    défaut métier est le refus ; le réglage se lit sur la société du listing.
    """

    _inherit = "res.company"

    wms_accept_multi_lot_pallet = fields.Boolean(
        string="Accept multi-lot pallets",
        default=False,
        help="When enabled, reception listing lines that share a pallet "
        "reference and an article but announce different lots form one "
        "pallet with one allocation per lot. When disabled, these lines are "
        "rejected as inconsistent.",
    )
