# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""Justification du dépassement forfaitaire, consultable depuis la facture.

La règle de facturation exige que les informations historisées (« Palettes concernées »)
servent à la « Facturation » ; ce module met le lien dans l'autre sens
aussi : depuis la facture, retrouver les épisodes qui ont produit sa ligne
de dépassement (TASK-057, module_map : « justification consultable depuis
la ligne de facture »).

Champ non stocké, volontairement : le nombre d'épisodes liés à une facture
est trivial à recalculer et ne mérite pas une colonne à maintenir.
"""
from odoo import fields, models


class AccountMove(models.Model):
    _inherit = "account.move"

    wms_overrun_episode_count = fields.Integer(
        string="Épisodes de dépassement",
        compute="_compute_wms_overrun_episode_count",
        help="Nombre d'épisodes de dépassement forfaitaire dont la ligne de "
        "facture appartient à cette facture.",
    )

    def _compute_wms_overrun_episode_count(self):
        Episode = self.env["wms.overrun.episode"]
        for move in self:
            move.wms_overrun_episode_count = Episode.search_count(
                [("invoice_line_id", "in", move.invoice_line_ids.ids)]
            )

    def action_wms_view_overrun_episodes(self):
        self.ensure_one()
        Episode = self.env["wms.overrun.episode"]
        episodes = Episode.search(
            [("invoice_line_id", "in", self.invoice_line_ids.ids)]
        )
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "wms_forfait_overrun.action_wms_overrun_episode"
        )
        action["domain"] = [("id", "in", episodes.ids)]
        action["context"] = {}
        return action

    def _wms_has_financial_evidence(self):
        """Extend the central predicate with TASK-057 episode evidence."""
        self.ensure_one()
        if super()._wms_has_financial_evidence():
            return True
        line_ids = self.line_ids.ids
        if not line_ids:
            return False
        # Financial links may be invisible through a user's company rules;
        # sudo is limited to an existence check on this move's exact lines.
        return bool(
            self.env["wms.overrun.episode"].sudo().search_count(
                [("invoice_line_id", "in", line_ids)]
            )
        )
