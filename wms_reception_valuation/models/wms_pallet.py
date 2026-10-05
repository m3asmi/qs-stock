# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Lien palette → réception (TASK-055).

``wms.pallet`` ne portait jusqu'ici aucune référence à la réception
(``stock.picking``) qui l'a fait entrer en stock — un cas réel montre
pourtant une réception qui mélange plusieurs palettes
(850 kg / 65 DH et 720 kg / 70 DH), ce que l'agrégat
``stock.picking.wms_valeur_declaree`` doit désormais recalculer.

``wms_reception_valuation`` possède ce lien (et non ``wms_3pl_billing`` ni
``wms_pallet``) : c'est le seul module dont la responsabilité est
justement de porter un agrégat de lecture par réception (ownership_boundaries
de TASK-055 — « wms_reception_valuation ne possède plus qu'un agrégat de
lecture »).
"""
from odoo import _, fields, models


class WmsPallet(models.Model):
    _inherit = "wms.pallet"

    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Réception",
        index=True,
        help="Réception d'origine de la palette. Sert de base à l'agrégat "
        "stock.picking.wms_valeur_declaree / wms_montant_assurance.",
    )

    def action_view_reception(self):
        """Bouton intelligent « Réception » : la réception d'origine."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Reception"),
            "res_model": "stock.picking",
            "view_mode": "form",
            "res_id": self.picking_id.id,
        }
