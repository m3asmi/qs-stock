# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    wms_reorg_consolidation_threshold = fields.Float(
        string="Seuil de consolidation de rayon (%)",
        default=50.0,
        help="Taux d'occupation plancher (%) en dessous duquel un rayon "
        "devient candidat à la consolidation quotidienne. Le dossier ne "
        "fixe pas de seuil formel : il est donc paramétrable par société "
        "— le bon seuil dépend du débit réel, que seul l'entrepôt connaît — "
        "plutôt que codé en dur.",
    )
