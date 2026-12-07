# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    # Le seuil du « dernier lot » d'un bon de sortie : neutre ici (0, stock
    # épuisé), la couche d'un client le redéfinit.
    wms_last_lot_threshold = fields.Integer(
        string="Last Lot Threshold (cartons)",
        default=0,
        help="A delivery is flagged as last lot when, for one of its articles and "
        "lots, the owner's balance in cartons after it is at or below this "
        "number. 0: flagged only when the stock is used up.",
    )
