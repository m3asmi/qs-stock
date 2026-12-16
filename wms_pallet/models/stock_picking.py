# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def _wms_is_legitimate_server_origin(self):
        """Vrai pour un transfert que le serveur crée pour une raison propre.

        Crochet commun aux modules frères : ``wms_outbound_request`` l'accepte
        comme origine d'une sortie sans demande du client, et un module qui
        crée de telles sorties (le retour d'une palette en quarantaine,
        ``wms_relay_zone``) le redéfinit. Faux par défaut.
        """
        self.ensure_one()
        return False
