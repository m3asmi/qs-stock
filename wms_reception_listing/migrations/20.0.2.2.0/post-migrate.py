# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Les lignes rejetées avant ``rejection_detail`` reçoivent leur détail.

Leur motif enregistré est comparé aux modèles anglais : une ligne reconnue se
relit ensuite dans la langue du lecteur ; une ligne qu'aucun modèle ne décrit
garde son texte. Rejouable : une seconde passe ne voit que les lignes restées
sans détail.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    rebuilt = env["wms.reception.listing.line"]._wms_rebuild_rejection_details()
    _logger.info(
        "wms_reception_listing: rejection detail rebuilt for %s line(s)", len(rebuilt)
    )
