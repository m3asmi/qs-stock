# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Justification du dépassement forfaitaire, consultable depuis la facture.

La règle de facturation exige que les informations historisées (« Palettes concernées »)
servent à la « Facturation » ; ce module met le lien dans l'autre sens
aussi : depuis la facture, retrouver les épisodes qui ont produit sa ligne
de dépassement (TASK-057, module_map : « justification consultable depuis
la ligne de facture »).

Champ non stocké, volontairement : le nombre d'épisodes liés à une facture
est trivial à recalculer et ne mérite pas une colonne à maintenir.
"""
from odoo import _, fields, models
from odoo.exceptions import UserError


class AccountMove(models.Model):
    _inherit = "account.move"

    wms_overrun_episode_count = fields.Integer(
        string="Épisodes de dépassement",
        compute="_compute_wms_overrun_episode_count",
        help="Nombre d'épisodes de dépassement forfaitaire dont la ligne de "
        "facture appartient à cette facture.",
    )

    def _compute_wms_overrun_episode_count(self):
        # sudo : un comptable sans profil WMS ouvre la facture sans lire les
        # épisodes ; seul leur nombre sort, borné aux lignes de cette facture.
        # Le bouton qui les ouvre reste réservé à qui peut les lire (vue).
        Episode = self.env["wms.overrun.episode"].sudo()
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
            # Les lignes qui ont réglé un mois ouvert (décision du 11 octobre
            # 2026) sont des preuves au même titre.
            or self._wms_overrun_deferrals()
        )

    def _wms_release_never_posted_evidence(self):
        """After the base release, give the overrun episodes of these
        never-posted drafts back to the month-end billing."""
        res = super()._wms_release_never_posted_evidence()
        self.env["wms.overrun.episode"]._wms_release_billing(self.sudo().line_ids)
        return res

    def _wms_overrun_deferrals(self):
        # sudo : comme ci-dessus, la recherche se borne aux lignes de ces
        # factures.
        return self.env["wms.overrun.deferral"].sudo().search(
            [("invoice_line_ids", "in", self.line_ids.ids)]
        )

    def button_cancel(self):
        """Une annulation (privilégiée : les preuves la refusent sinon) rouvre
        les mois que la facture réglait ; la facture suivante les refacture."""
        deferrals = self._wms_overrun_deferrals()
        result = super().button_cancel()
        deferrals._wms_reopen()
        return result

    def button_draft(self):
        """Annulée, la facture a rouvert les mois qu'elle réglait : la
        remettre en brouillon les facturerait deux fois. Refusé même en
        chemin privilégié."""
        cancelled = self.filtered(lambda move: move.state == "cancel")
        if cancelled._wms_overrun_deferrals():
            raise UserError(
                _(
                    "Cette facture réglait un dépassement reporté pour un trou "
                    "dans la série d'Occupation. Son annulation a rouvert le "
                    "mois, qui sera facturé à nouveau sur la prochaine facture : "
                    "elle ne peut pas revenir en brouillon."
                )
            )
        return super().button_draft()

    def unlink(self):
        deferrals = self._wms_overrun_deferrals()
        result = super().unlink()
        deferrals.exists()._wms_reopen()
        return result
