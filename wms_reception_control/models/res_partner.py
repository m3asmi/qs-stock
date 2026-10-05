# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    wms_blind_reception = fields.Boolean(
        string="Blind Reception",
        help="La fiche de contrôle d'une réception de ce client ne reprend du "
        "listing que la palette et l'article : cartons, lot et DLC sont "
        "comptés sans voir l'annonce. L'écart annoncé / reçu reste calculé "
        "contre le listing.",
    )
