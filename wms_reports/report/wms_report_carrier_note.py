# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Bordereau transporteur.

L'exploitation demande quatre documents de sortie et en distingue deux
que rien ne confondait jusqu'ici : le bon de livraison, qui prouve au **client
propriétaire** la sortie de SON stock, et le bordereau transporteur, qui dit au
**transporteur** ce qu'il emporte — expédition, poids, destinataire,
informations transporteur. Ce sont deux lecteurs et deux responsabilités : le
premier reçoit le détail article par article, le second n'a pas à connaître la
valeur ni le détail du stock d'un client.

Le poids vient des palettes réellement sorties par ce picking. Aucun
référentiel transporteur n'est déclaré : `carrier_id` appartient au module
`stock_delivery`, qui entraînerait `sale_stock` — l'application Ventes entière
— dans un WMS 3PL qui ne vend rien. Le transporteur est donc une mention
documentaire, figée à la validation comme les autres (INV-134).
"""
from odoo import models


class WmsReportCarrierNote(models.AbstractModel):
    """Modèle de rendu du bordereau transporteur."""

    _name = "report.wms_reports.report_wms_carrier_note"
    _description = "Carrier Note Report"

    def _get_report_values(self, docids, data=None):
        pickings = self.env["stock.picking"].browse(docids)
        return {
            "docs": pickings,
            "doc_ids": docids,
            "doc_model": "stock.picking",
        }
