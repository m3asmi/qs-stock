# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import fields, models


class ResCompany(models.Model):
    """The company has a single insurance rate: ``wms_taux_assurance``."""

    _inherit = "res.company"

    # Ancien nom du taux société, gardé pour les couches qui l'écrivent
    # encore : il lit et écrit le taux des paramètres (wms_reception_valuation),
    # seule source du défaut des contrats. Deux champs stockés divergeaient :
    # le contrat lisait celui qu'aucune vue n'affiche et facturait zéro.
    wms_insurance_rate = fields.Float(
        related="wms_taux_assurance",
        string="Insurance Rate (contracts)",
        readonly=False,
    )
    # Coché par défaut : une société existante reste facturée par la tâche
    # planifiée ; le lancement manuel du DG ne le lit pas.
    wms_month_end_auto = fields.Boolean(
        string="Automatic Month-end Billing",
        default=True,
        help="The scheduled month-end billing bills this company. The month-end "
        "run by hand by the DG bills it either way.",
    )
