# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    wms_blind_reception = fields.Boolean(
        string="Blind Reception",
        help="La fiche de contrôle d'une réception de ce client ne reprend du "
        "listing que la palette et l'article : cartons, lot et DLC sont "
        "comptés sans voir l'annonce. L'écart annoncé / reçu reste calculé "
        "contre le listing.",
    )

    @api.model
    def _wms_carrier_domain(self):
        """Les contacts proposés comme transporteur d'un camion à l'arrivée.

        Jamais le contact d'un utilisateur interne ni OdooBot : Entrée retenait
        « Administrator », premier par ordre alphabétique (recette MKZ du 29
        octobre 2026). Une couche client restreint davantage en surchargeant
        cette méthode.
        """
        return [("partner_share", "=", True)]
