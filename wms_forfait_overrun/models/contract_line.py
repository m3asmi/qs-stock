# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Facturation du dépassement forfaitaire par les épisodes (TASK-057).

``wms_3pl_billing`` facture seul le calcul historique du dépassement ; ce
module, qui en dépend (TASK-056), redéfinit ses points d'extension pour
facturer le volume soutenu de ses épisodes, en couvrir le risque avec le même
volume et régulariser les mois reportés pour un trou dans la série
d'Occupation.
"""

import logging

from odoo import fields, models

from .wms_overrun_episode import _INSURANCE_DUE_KEY

_logger = logging.getLogger(__name__)

# Même patron que la couverture du risque de ``wms_3pl_billing``, pour les
# épisodes de dépassement forfaitaire dont le volume soutenu vient d'être
# inclus dans _wms_forfait_overflow_episodes (TASK-057), en attente de la
# création réelle de la ligne de facture. Voir la docstring de
# _wms_stash_pending_overrun_episodes. La clé garde son nom d'origine.
_OVERRUN_PENDING_KEY = "wms_3pl_billing.pending_overrun_episodes"


class ContractLine(models.Model):
    _inherit = "contract.line"

    def _wms_forfait_overflow(self, tariff, period_first_date, period_last_date, owner):
        """Le dépassement est le volume soutenu des épisodes, à la place du
        calcul historique de ``wms_3pl_billing``."""
        self.ensure_one()
        return self._wms_forfait_overflow_episodes(
            tariff, period_first_date, period_last_date, owner
        )

    def _wms_forfait_overflow_episodes(self, tariff, period_first_date, period_last_date, owner):
        """Dépassement forfaitaire via la machine à états (TASK-057).

        Le volume facturé du mois est le maximum (jamais la somme,
        INV-039) des ``sustained_overrun`` des épisodes facturables non
        encore facturés touchant la période. Un trou dans la série
        d'Occupation rend un volume nul : ``wms_forfait_overrun`` reporte le
        dépassement du mois (décision du 11 octobre 2026).

        Les épisodes candidats sont seulement mémorisés ici
        (:meth:`_wms_stash_pending_overrun_episodes`) — jamais marqués
        facturés à ce stade : ``account.move.line`` n'existe pas encore.
        Voir l'avertissement de sécurité transactionnelle de TASK-057 et
        son pendant déjà en place pour la couverture du risque
        (``_qty_insurance`` de ``wms_3pl_billing``, TASK-055 F-1, INV-029) : le
        rapprochement définitif — et la pose de
        ``wms.overrun.episode.billed = True`` — se fait dans
        ``contract.contract._wms_link_overrun_episode_invoice_lines``, qui
        ne s'exécute que strictement après le succès réel de
        ``account.move.create()``.
        """
        self.ensure_one()
        volume, episodes = self._wms_billable_overrun_episodes(
            owner, period_first_date, period_last_date
        )
        if not volume:
            return 0.0
        if not tariff.rate_overflow:
            return 0.0
        self._wms_stash_pending_overrun_episodes(episodes)
        _logger.debug(
            "wms_3pl_billing: overrun owner=%s volume=%s episodes=%s rate_overflow=%.2f",
            owner.name,
            volume,
            episodes.ids,
            tariff.rate_overflow,
        )
        return volume * tariff.rate_overflow

    def _wms_billable_overrun_episodes(self, owner, period_first_date, period_last_date):
        """(volume retenu, épisodes) du mois — l'unique lecture de TASK-057.

        Point d'entrée partagé par les deux postes que le dépassement
        alimente : le dépassement lui-même (``_wms_forfait_overflow_
        episodes``) et sa couverture du risque (``_qty_overrun_
        insurance``). Les deux doivent facturer le MÊME volume ; leur donner
        chacun son appel les laisserait diverger à la première évolution de
        la qualification, et la couverture assurerait alors un surplus que le
        dépassement ne facture pas — ou l'inverse (failure mode (d) de TASK-077).

        Le volume est le maximum (jamais la somme, INV-039) des
        ``sustained_overrun`` — volume soutenu d'un épisode d'au moins 48 h,
        jamais le pic instantané. Rien n'est recalculé ici : la
        qualification appartient à ``wms.overrun.episode``.
        """
        self.ensure_one()
        # Episodes are financial evidence: business roles are deliberately
        # read-only. This private server-side billing path is the sole writer.
        Episode = (
            self.env["wms.overrun.episode"]
            .sudo()
            .with_company(self.contract_id.company_id)
        )
        return Episode._get_monthly_billable_overrun(
            owner.id, self.contract_id.id, period_first_date, period_last_date
        )

    def _wms_stash_pending_overrun_episodes(self, episodes, origin_month=False):
        """Mémoriser les épisodes candidats à la facturation du dépassement.

        Même patron transactionnel que
        :meth:`_wms_stash_pending_risk_coverage` : si aucune facture n'est
        jamais créée pour ce contrat (exception ailleurs dans le contrat,
        ``account.move.create()`` en échec), ces épisodes ne sont jamais
        mutés — l'entrée reste simplement non récupérée dans
        ``cr.precommit.data`` jusqu'à la fin de la transaction, sans effet
        sur la base (TASK-057, avertissement de sécurité transactionnelle).
        """
        self.ensure_one()
        data = self.env.cr.precommit.data.setdefault(_OVERRUN_PENDING_KEY, {})
        data[(self.id, origin_month)] = episodes

    def _wms_pop_pending_overrun_episodes(self, origin_month=False):
        """Récupérer et oublier les épisodes en attente de rapprochement."""
        self.ensure_one()
        data = self.env.cr.precommit.data.get(_OVERRUN_PENDING_KEY, {})
        return data.pop((self.id, origin_month), self.env["wms.overrun.episode"])

    def _wms_retained_overrun_pallets(
        self, tariff, period_first_date, period_last_date, owner
    ):
        """Le volume et les épisodes de la machine à états, à la place du
        repli de ``wms_3pl_billing`` : la couverture du risque assure le même
        volume que le dépassement facture."""
        self.ensure_one()
        return self._wms_billable_overrun_episodes(
            owner, period_first_date, period_last_date
        )

    def _wms_declared_surplus_value(self, overrun_pallets, episodes):
        """Valeur réelle du surplus communiquée, ou 0,0 si elle ne l'est pas.

        La valeur communiquée est celle que l'épisode a figée à partir des
        relevés d'Occupation (``surplus_declared_value``, INV-071 =
        ``sustained_overrun × surplus_avg_declared_value``) — lue, jamais
        réécrite, et jamais recomposée depuis les palettes. Sans épisode, la
        version de ``wms_3pl_billing`` répond : rien n'est communiqué.

        Plusieurs épisodes facturables dans le même mois : le volume facturé
        est celui d'un seul d'entre eux (le maximum, INV-039), donc la valeur
        du surplus retenue est celle de ce même épisode — jamais la somme des
        épisodes, qui compterait deux fois un surplus dont une seule
        occurrence est facturée. Si plusieurs épisodes portent ce volume, le
        plus élevé l'emporte : sous-assurer un surplus attesté serait le
        défaut le plus coûteux des deux.
        """
        if not episodes:
            return super()._wms_declared_surplus_value(overrun_pallets, episodes)
        deciding = episodes.filtered(
            lambda episode: episode.sustained_overrun == overrun_pallets
        )
        values = (deciding or episodes).mapped("surplus_declared_value")
        return max(values) if values else 0.0

    def _wms_deferred_overrun_months(self, period_first_date):
        """La régularisation d'un mois ouvert pour un trou dans la série
        d'Occupation (décision du 11 octobre 2026) : ce que le mois aurait dû
        facturer sur la série complète, au tarif et au taux de son mois, moins
        ce que sa facture a porté. Jamais négatif.

        Remplace la version de ``wms_3pl_billing``, qui seule ne reporte aucun
        mois."""
        self.ensure_one()
        line = self.with_company(self.contract_id.company_id)
        # Même accès que _wms_billable_overrun_episodes : preuve financière,
        # lue par ce seul chemin serveur de facturation.
        Episode = self.env["wms.overrun.episode"].sudo().with_company(
            self.contract_id.company_id
        )
        months = []
        owner = self._get_owner()
        if not owner:
            return months
        forfait_lines = self.contract_id.contract_line_ids.filtered(
            lambda other: other.qty_type == "wms_forfait" and not other.is_canceled
        )
        if self.qty_type == "wms_overrun_insurance" and not forfait_lines:
            # Sans ligne de forfait, le dépassement reporté ne part pas et son
            # report reste ouvert : sa couverture partirait à chaque facture.
            return months
        for (
            month,
            volume,
            episodes,
            rate,
            billed_overrun,
            billed_insurance,
            risk_billable,
        ) in Episode._get_regularised_overrun(
            owner.id, self.contract_id.id, period_first_date
        ):
            tariff = line._get_tariff_config(month)
            if not tariff:
                continue
            if line.qty_type == "wms_forfait":
                # Le volume du mois est un maximum, au tarif de dépassement du
                # mois ; ce que les factures non annulées portent déjà s'en déduit.
                due = volume * tariff.rate_overflow - billed_overrun
            elif not risk_billable:
                # Le mois ne facturait pas de RISK-OVR : rien n'est dû.
                continue
            else:
                amount = line._wms_overrun_insurance_amount(
                    tariff,
                    volume,
                    episodes,
                    month,
                    fields.Date.end_of(month, "month"),
                    origin_month=month,
                    rate=rate,
                )
                # Le mois ne se clôt que si sa couverture due est facturée.
                self.env.cr.precommit.data.setdefault(
                    _INSURANCE_DUE_KEY, {}
                )[(self.contract_id.id, month)] = amount
                due = amount - billed_insurance
            if due < 0:
                _logger.warning(
                    "wms_3pl_billing: régularisation négative ignorée, contrat %s "
                    "mois %s poste %s : %.2f",
                    self.contract_id.name,
                    month,
                    line.qty_type,
                    due,
                )
            if due > 0:
                months.append((month, due))
        return months
