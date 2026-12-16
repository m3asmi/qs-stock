# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Fin de mois : prévenir le responsable administratif des dépassements
reportés pour un trou dans la série d'Occupation (décision du 11 octobre
2026). Un courriel par société et par exécution, qui liste ses reports encore
ouverts : un report non comblé est signalé à nouveau chaque mois. La tâche
planifiée ne prévient que les sociétés dont la fin de mois automatique est
cochée."""

import logging

from odoo import api, models

_logger = logging.getLogger(__name__)


class ContractContract(models.Model):
    _inherit = "contract.contract"

    @api.model
    def action_wms_billing_month_end(self, companies=None):
        result = super().action_wms_billing_month_end(companies=companies)
        # Comme la notification de fin de mois : prévenir ne doit jamais
        # défaire les factures déjà écrites.
        try:
            notified = self._wms_notify_overrun_deferrals(companies=companies)
        except Exception:  # noqa: BLE001
            notified = 0
            _logger.exception(
                "wms_billing_month_end : la notification des dépassements "
                "reportés a échoué."
            )
        result["overrun_deferrals_notified"] = notified
        return result

    def _wms_has_late_items(self, period_start):
        """Un contrat terminé est encore facturé pour un mois reporté dont la
        série est désormais complète : seules ses lignes reportées partent."""
        if super()._wms_has_late_items(period_start):
            return True
        if self.x_wms_validation_state not in ("validated", "invoiced"):
            return False
        # sudo : la sélection de fin de mois lit le report, preuve de facturation.
        deferrals = self.env["wms.overrun.deferral"].sudo().search(
            [
                ("contract_id", "=", self.id),
                ("state", "=", "open"),
                ("date_end", "<", period_start),
            ]
        )
        return any(deferral._wms_series_complete() for deferral in deferrals)

    def _generate_invoice_draft_atomic(self, contract, period_start, period_end):
        """Le report se clôt avec la facture de fin de mois qui porte ses
        lignes, jamais au calcul des quantités (le bouton OCA ne les porte
        pas). Sans facture, seul un report sans dépassement se clôt."""
        move = super()._generate_invoice_draft_atomic(contract, period_start, period_end)
        self.env["wms.overrun.episode"].sudo()._wms_close_regularised_deferrals(
            contract.id, period_start, move or self.env["account.move"]
        )
        return move

    def _wms_link_overrun_episode_invoice_lines(self, move):
        """Geler les épisodes de dépassement facturés (TASK-057, INV-040).

        Même patron transactionnel que
        ``_wms_link_risk_coverage_invoice_lines`` de ``wms_3pl_billing``,
        appliqué à ``wms.overrun.episode.billed`` : ce drapeau à sens unique
        ne passe à ``True`` (et ``invoice_line_id`` n'est posé) qu'ICI,
        strictement après le succès réel de
        ``self.env["account.move"].create(...)`` dans
        ``_generate_invoice_draft`` — jamais dans
        ``contract.line._wms_forfait_overflow_episodes``, qui ne fait que
        mémoriser les épisodes candidats. Si une exception survient
        n'importe où avant cet appel, aucun épisode n'a été muté : il n'y a
        rien à rembobiner.
        """
        res = super()._wms_link_overrun_episode_invoice_lines(move)
        for inv_line in move.invoice_line_ids:
            contract_line = inv_line.contract_line_id
            if not contract_line or contract_line.qty_type != "wms_forfait":
                continue
            # Depuis INV-110, une ligne de forfait produit DEUX lignes de
            # facture. L'épisode est la preuve financière du dépassement : il
            # doit pointer la ligne qui le facture (rubrique B), jamais celle
            # du forfait, qui ne le porte pas.
            if inv_line.wms_forfait_portion != "overrun":
                continue
            episodes = contract_line._wms_pop_pending_overrun_episodes(
                inv_line.wms_origin_month
            )
            if episodes:
                episodes._wms_mark_billed(inv_line)
        return res

    @api.model
    def _wms_overrun_deferral_recipients(self, company):
        """Les responsables administratifs de cette société, sinon son contact."""
        group = self.env.ref("wms_3pl_billing.group_resp_admin")
        # sudo : les utilisateurs d'une autre société ne sont pas visibles
        # depuis la société courante ; le filtre sur la société reste explicite.
        users = self.env["res.users"].sudo().search(
            [
                ("active", "=", True),
                ("share", "=", False),
                ("all_group_ids", "in", group.id),
                ("company_ids", "in", company.id),
            ]
        )
        return users.partner_id or company.partner_id

    @api.model
    def _wms_notify_overrun_deferrals(self, companies=None):
        """Un courriel par société listant ses reports ouverts ; rend leur nombre.

        ``companies`` : celles d'une fin de mois lancée à la main, seules
        prévenues, cochées ou non ; la tâche planifiée n'en passe pas et ne
        prévient que les sociétés où « Automatic Month-end Billing »
        (``res.company.wms_month_end_auto``) est coché, comme sa facturation."""
        # sudo : la fin de mois tourne en service ; le report se lit seulement
        # par le responsable administratif. Chaque société reçoit ses seuls
        # reports, à ses seuls responsables.
        domain = [("state", "=", "open")]
        if companies is not None:
            domain.append(("company_id", "in", companies.ids))
        else:
            domain.append(("company_id.wms_month_end_auto", "=", True))
        deferrals = self.env["wms.overrun.deferral"].sudo().search(
            domain, order="date_start, id"
        )
        if not deferrals:
            return 0
        template = self.env.ref(
            "wms_forfait_overrun.mail_template_overrun_deferral",
            raise_if_not_found=False,
        )
        if not template:
            _logger.warning(
                "wms_billing_month_end : modèle de notification des reports "
                "introuvable, %d report(s) non signalé(s).",
                len(deferrals),
            )
            return 0
        sent = 0
        for company in deferrals.company_id:
            company_deferrals = deferrals.filtered(lambda d, c=company: d.company_id == c)
            recipients = self._wms_overrun_deferral_recipients(company)
            rows = company_deferrals._wms_notification_rows(company.partner_id.lang)
            template.sudo().with_company(company).with_context(
                wms_deferral_rows=rows
            ).send_mail(
                company_deferrals[0].id,
                email_values={
                    "recipient_ids": [(4, partner.id) for partner in recipients]
                },
            )
            sent += 1
        return sent
