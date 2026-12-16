# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Prestations déjà facturées : rattachées à leur facture.

La colonne ``invoice_line_id`` vient d'être créée, vide. Sans elle, la
facturation suivante prendrait chaque prestation confirmée d'un mois déjà
facturé pour une prestation arrivée en retard, et la refacturerait. Chaque
prestation confirmée datée dans la période d'une facture non annulée de son
contrat est rattachée à la ligne de cette facture qui tarife sa prestation.
Rejouable : seules les prestations non rattachées sont lues.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    linked = env["wms.service.event"]._wms_link_invoiced_history()
    _logger.info(
        "wms_3pl_billing: %s service(s) of invoiced periods linked to their invoice line",
        len(linked),
    )
