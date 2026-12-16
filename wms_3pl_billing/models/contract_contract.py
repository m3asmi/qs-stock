# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import logging
from collections import Counter
from datetime import timedelta

from dateutil.relativedelta import relativedelta
from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import format_date

from ._evidence_capability import (
    has_evidence_write_capability,
    with_evidence_write_capability,
    with_risk_link_capability,
)
from .contract_line import WMS_QTY_TYPE_KEYS

_logger = logging.getLogger(__name__)


class ContractContract(models.Model):
    """Extend contract.contract with 3PL DG validation state and month-end cron."""

    _inherit = "contract.contract"

    _WMS_BILLING_LOCK_NAMESPACE = 57057

    # Destinataires de la notification de fin de mois,
    # réglés en ids ``res.partner`` séparés par des virgules. Vide : le groupe
    # « Responsable logistique », puis le contact de la société.
    MONTH_END_RECIPIENTS_PARAM = "wms_3pl_billing.month_end_recipient_ids"

    # Mois qu'une exécution de fin de mois facture au plus par contrat : un
    # retard plus long se rattrape sur les exécutions suivantes, les plus
    # anciens d'abord, au lieu de produire d'un coup une pile de factures.
    _WMS_MONTH_END_CATCH_UP_MAX = 3

    # ── Validation state ───────────────────────────────────────────────────
    # One approval, by the DG alone (decision of 15 October 2026). It lands on
    # "validated", the state month-end billing already bills
    # (contract_line._check_contract_validated).
    x_wms_validation_state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("validated", "Approved (DG)"),
        ],
        string="3PL Billing State",
        default="draft",
        copy=False,
        tracking=True,
        help=(
            "The DG approves the contract. Month-end billing bills approved "
            "contracts only."
        ),
    )

    # Le progrès de la fin de mois, porté par le contrat : ni une facture (un
    # mois sans rien à facturer n'en a pas) ni une ligne (qui peut ne couvrir
    # aucun des mois, ou être annulée) ne dit qu'un mois a été traité.
    x_wms_month_end_done_until = fields.Date(
        string="Month-end Billing Done Until",
        readonly=True,
        copy=False,
        help=(
            "Last day of the last month the month-end billing processed for "
            "this contract, with or without an invoice. The next run bills "
            "the months after it."
        ),
    )

    wms_tariff_config_ids = fields.One2many(
        "wms.tariff.config",
        "contract_id",
        string="Tariff Configurations",
    )

    # ── Référentiel contractuel (TASK-074) ─────────────────────────
    # Cette couche pose des champs et n'en consomme aucun : le calcul de
    # facturation reste la propriété de contract_line.py et wms_tariff_config.py.

    wms_contract_type = fields.Selection(
        selection=[
            ("non_forfaitaire", "Non forfaitaire"),
            ("forfaitaire", "Forfaitaire"),
        ],
        string="Billing Regime",
        help="Type de contrat. Le régime Forfaitaire impose un montant mensuel "
        "et un tarif de dépassement.",
    )
    wms_date_start = fields.Date(string="Contract Start")
    wms_date_end = fields.Date(string="Contract End")
    wms_initial_date_start = fields.Date(
        string="Initial Contract Start",
        readonly=True,
        copy=False,
        help="Début de la période initiale, figé à la première reconduction. "
        "Le terme reconduit se calcule entre les deux bornes figées : le "
        "dériver du début courant laisserait une modification ultérieure de "
        "la date de début produire un terme négatif, donc une reconduction "
        "qui recule la date de fin.",
    )
    wms_initial_date_end = fields.Date(
        string="Initial Contract End",
        readonly=True,
        copy=False,
        help="Fin de la période initiale, figée à la première reconduction. "
        "Elle sert de base au terme reconduit : sans elle, chaque cycle "
        "recalculerait la période depuis une fin déjà prolongée et la "
        "durée doublerait à chaque reconduction.",
    )
    wms_tacit_renewal = fields.Boolean(
        string="Tacit Renewal",
        help="Case de reconduction. Cochée, la reconduction prolonge la date "
        "de fin d'une période identique à la période initiale — elle ne "
        "l'annule jamais, sans quoi la « période donnée » deviendrait "
        "incalculable.",
    )
    wms_general_conditions = fields.Text(string="General Conditions")
    wms_particular_conditions = fields.Text(string="Particular Conditions")

    wms_allowed_category_ids = fields.Many2many(
        comodel_name="wms.zone.category",
        relation="wms_contract_allowed_category_rel",
        column1="contract_id",
        column2="category_id",
        string="Allowed Product Categories",
        help="Engagement par catégorie et par client, plusieurs choix "
        "possibles. C'est l'engagement contractuel qui dit quelles "
        "catégories ce client a le droit de stocker, donc quelles "
        "chambres lui sont ouvertes. Porté par le contrat et non par le "
        "partenaire, pour qu'un périmètre renégocié reste daté et "
        "historisable.",
    )
    wms_pallet_dimension_ids = fields.Many2many(
        comodel_name="wms.pallet.dimension",
        relation="wms_contract_pallet_dimension_rel",
        column1="contract_id",
        column2="dimension_id",
        string="Contractual Pallet Dimensions",
        help="Dimensions contractuelles, choisies dans le référentiel Euro / "
        "US et jamais saisies en texte libre : le moteur d'emplacement "
        "(critère 7) compare des dimensions à des positions, où du texte "
        "libre serait inexploitable.",
    )

    wms_risk_coverage_rate = fields.Float(
        string="Risk Coverage Rate (%)",
        digits=(10, 4),
        compute="_compute_wms_risk_coverage_rate",
        store=True,
        readonly=False,
        help="Taux de couverture du risque. Il est hérité, par défaut, du taux "
        "de la société, et reste négociable par contrat. La valeur "
        "société n'est pas supprimée : le contrat la surcharge, il ne la "
        "remplace pas.",
    )

    @api.depends("company_id")
    def _compute_wms_risk_coverage_rate(self):
        """Le défaut descend de la société du contrat (INV-107).

        Le taux est celui des paramètres (``wms_taux_assurance``), seul taux
        d'assurance de la société. C'est celui de ``company_id``, et non de
        la société active de l'utilisateur : un contrat créé pour la société B pendant que
        l'utilisateur travaille sur la société A hériterait sinon
        silencieusement du taux de A. ``readonly=False`` avec ``store=True``
        est la forme Odoo d'un défaut négociable : la valeur est proposée par
        la société, puis surchargeable par contrat. La surcharge survit à
        tout enregistrement ordinaire, mais **pas** à un changement de
        ``company_id`` : déplacer un contrat vers une autre société
        réapplique le taux de la nouvelle société et écrase un taux négocié.
        C'est le comportement voulu — un contrat qui change de société change
        de référentiel tarifaire — et il est couvert par un test.
        """
        for contract in self:
            company = contract.company_id or self.env.company
            contract.wms_risk_coverage_rate = company.wms_taux_assurance

    @api.constrains("wms_contract_type")
    def _check_wms_forfait_completeness(self):
        """INV-106 — un Forfaitaire facture un montant mensuel et un dépassement.

        Les deux se lisent là où la facturation les lit : la version validée
        du modèle tarifaire « forfait » (``forfait_amount``, ``rate_overflow``).
        Vérifié à la validation d'une version (``wms.tariff.config``) et ici, à
        la bascule vers Forfaitaire, sur toutes ses versions validées : une
        version remplacée reste facturée pour les mois qu'elle couvrait. Un
        contrat Forfaitaire sans version validée reste enregistrable : ses
        versions viennent après lui.
        """
        forfait_contracts = self.filtered(
            lambda contract: contract.wms_contract_type == "forfaitaire"
        )
        if not forfait_contracts:
            return
        # sudo : qui modifie le contrat peut ne pas lire les tarifs ; seuls
        # leurs montants comptent ici.
        versions = self.env["wms.tariff.config"].sudo().search(
            [
                ("contract_id", "in", forfait_contracts.ids),
                ("tariff_model", "=", "forfait"),
                ("validation_state", "=", "validated"),
            ]
        )
        versions._wms_check_forfait_amounts()

    @api.constrains("wms_risk_coverage_rate")
    def _check_wms_risk_coverage_rate(self):
        """Un taux de couverture négatif ou au-delà de 100 % n'a pas de sens
        métier, comme pour la grille."""
        for contract in self:
            if contract.wms_risk_coverage_rate < 0.0:
                raise ValidationError(
                    _("The risk coverage rate cannot be negative.")
                )
            if contract.wms_risk_coverage_rate > 100.0:
                raise ValidationError(
                    _("The risk coverage rate cannot exceed 100 percent.")
                )

    @api.constrains("wms_date_start", "wms_date_end")
    def _check_wms_contract_period(self):
        """Une période inversée rendrait le dépassement forfaitaire incalculable."""
        for contract in self:
            start, end = contract.wms_date_start, contract.wms_date_end
            if start and end and end < start:
                raise ValidationError(
                    _(
                        "Contract '%(contract)s' ends before it starts.",
                        contract=contract.name or "",
                    )
                )

    # ── Dates de facturation (décision du 11 octobre 2026) ───────────────

    def _wms_is_billing_contract(self):
        """Un contrat de facturation porte un tarif ou une ligne ``wms_*``."""
        self.ensure_one()
        return bool(self.wms_tariff_config_ids) or any(
            line.qty_type in WMS_QTY_TYPE_KEYS for line in self.contract_line_ids
        )

    @api.model
    def _wms_billing_bounds(self, contract):
        """(début, fin) facturables du contrat ; ``None`` : pas de borne.

        Les bornes sont celles du référentiel contractuel, que la reconduction
        tacite prolonge. Une résiliation (``contract_termination``) arrête le
        contrat à sa date quand elle est plus tôt, comme
        ``wms_occupancy_record._contract_covers_datetime``.
        """
        start = contract.wms_date_start or None
        end = contract.wms_date_end or None
        if contract.is_terminated:
            terminate_date = contract.terminate_date
            if terminate_date and (not end or terminate_date < end):
                end = terminate_date
        return start, end

    @api.model
    def _wms_storage_coverage_windows(self, owner_ids, company, period_start, period_end):
        """Inclusive storage coverage by owner, using the reception's policy."""
        if not owner_ids:
            return {}
        windows = {owner_id: [] for owner_id in owner_ids}
        # Reception operators cannot read contracts. The explicit owner and
        # company domain keeps this narrow under sudo, including cron runs.
        contracts = self.sudo().with_context(active_test=True).search([
            ("partner_id", "in", owner_ids),
            ("company_id", "=", company.id),
        ])
        for contract in contracts:
            storage_lines = contract._wms_billable_contract_lines(contract).filtered(
                lambda line: line.qty_type in ("wms_storage", "wms_forfait")
            )
            if not storage_lines:
                continue
            start, end = contract._wms_billing_bounds(contract)
            first = max(period_start, start) if start else period_start
            last = min(period_end, end) if end else period_end
            if first <= last:
                windows[contract.partner_id.id].append((first, last))
        return {owner_id: sorted(bounds) for owner_id, bounds in windows.items()}

    @api.model
    def _wms_first_uncovered_stock_day(self, first, last, coverage):
        """First occupied day not inside any active storage contract window."""
        day = first
        for covered_first, covered_last in coverage:
            if covered_last < day:
                continue
            if covered_first > day:
                return day
            day = max(day, covered_last + timedelta(days=1))
            if day > last:
                return False
        return day if day <= last else False

    @api.model
    def _wms_uncovered_stock_owners(self, company, period_start, period_end):
        """Owners with physical stock at any point of an uncovered business day.

        Seed positions once from the canonical snapshot calculation at the
        opening of the month, then replay only this month's done movements.
        Pallet dates cannot express an unpacked position or a past absence
        erased by a later return. This report never changes the pallet basis
        used for invoices.
        """
        if not company.wms_3pl:
            return []
        Basis = self.env["wms.billing.stock.basis"].with_company(company)
        period_dt_start, period_dt_end = Basis._wms_period_bounds(
            period_start, period_end, company
        )
        Snapshot = self.env["wms.stock.snapshot"].sudo().with_company(
            company
        ).with_context(active_test=False)
        positions = Snapshot._compute_qty_at_date(
            period_start - timedelta(days=1), include_negative=True
        )
        internal_locations = self.env["stock.location"].sudo().with_context(
            active_test=False
        ).search([
            ("company_id", "=", company.id),
            ("usage", "=", "internal"),
        ])
        if not internal_locations:
            return []
        internal_ids = set(internal_locations.ids)
        moves = self.env["stock.move.line"].sudo().with_company(company).search([
            ("company_id", "=", company.id),
            ("owner_id", "!=", False),
            ("state", "=", "done"),
            ("date", ">=", period_dt_start),
            ("date", "<=", period_dt_end),
            "|",
            ("location_id", "in", internal_locations.ids),
            ("location_dest_id", "in", internal_locations.ids),
        ], order="date, id")
        owner_ids = {key[0] for key in positions if key[0]} | set(moves.owner_id.ids)
        coverage = self._wms_storage_coverage_windows(
            list(owner_ids), company, period_start, period_end
        )
        product_ids = {key[2] for key in positions} | set(moves.product_id.ids)
        uoms = {
            product.id: product.uom_id
            for product in self.env["product.product"].sudo().browse(product_ids)
        }
        positive_positions = Counter(
            key[0] for key, qty in positions.items()
            if key[0] and uoms[key[2]].compare(qty, 0.0) > 0
        )
        uncovered = {}

        def present_owners():
            return {owner_id for owner_id, count in positive_positions.items() if count}

        def note_occupancy(owners, first, last):
            for owner_id in owners - uncovered.keys():
                day = self._wms_first_uncovered_stock_day(
                    first, last, coverage.get(owner_id, [])
                )
                if day:
                    uncovered[owner_id] = day

        cursor = period_start
        event_day = None
        occupied_today = set()
        for move in moves:
            day = Basis._wms_business_date(move.date, company)
            if day != event_day:
                if event_day is not None:
                    note_occupancy(occupied_today, event_day, event_day)
                    cursor = event_day + timedelta(days=1)
                if cursor < day:
                    note_occupancy(present_owners(), cursor, day - timedelta(days=1))
                event_day = day
                occupied_today = present_owners()
            owner_id = move.owner_id.id
            product_id = move.product_id.id
            lot_id = move.lot_id.id or False
            qty = move.quantity_product_uom
            uom = uoms[product_id]
            for location, delta in (
                (move.location_id, -qty),
                (move.location_dest_id, qty),
            ):
                if location.id not in internal_ids:
                    continue
                key = (owner_id, location.id, product_id, lot_id)
                before = positions.get(key, 0.0)
                after = before + delta
                was_positive = uom.compare(before, 0.0) > 0
                is_positive = uom.compare(after, 0.0) > 0
                positive_positions[owner_id] += is_positive - was_positive
                positions[key] = after
            if positive_positions[owner_id]:
                occupied_today.add(owner_id)
        if event_day is not None:
            note_occupancy(occupied_today, event_day, event_day)
            cursor = event_day + timedelta(days=1)
        if cursor <= period_end:
            note_occupancy(present_owners(), cursor, period_end)
        owners = self.env["res.partner"].browse(uncovered).sorted("display_name")
        return [
            {
                "owner": owner.display_name,
                "company": company.display_name,
                "month": period_start,
                "first_day": uncovered[owner.id],
            }
            for owner in owners
        ]

    def _wms_billing_window(self, period_start, period_end):
        """Les jours de la période que le contrat couvre, ou ``None``."""
        self.ensure_one()
        start, end = self._wms_billing_bounds(self)
        first = max(period_start, start) if start else period_start
        last = min(period_end, end) if end else period_end
        return (first, last) if first <= last else None

    def _wms_has_late_items(self, period_start):
        """Le contrat validé a-t-il des éléments d'avant la période à facturer ?"""
        self.ensure_one()
        if self.x_wms_validation_state != "validated":
            return False
        return any(
            line._wms_late_items(period_start)
            for line in self._wms_billable_contract_lines(self)
        )

    def _wms_other_billing_contracts(self):
        """Les autres contrats de facturation actifs du client dans la société."""
        self.ensure_one()
        # sudo : un contrat que l'utilisateur ne lit pas compte quand même.
        others = (
            self.sudo()
            .with_context(active_test=True)
            .search(
                [
                    ("id", "!=", self.id),
                    ("partner_id", "=", self.partner_id.id),
                    ("company_id", "=", self.company_id.id),
                ]
            )
        )
        return others.filtered(lambda contract: contract._wms_is_billing_contract())

    def _wms_can_bill(self, qty_type, period_start, period_end):
        """Le contrat peut-il facturer ``qty_type`` pour la période ?

        Il le peut si sa facture de la période se produit et reçoit ce poste :

        - le contrat est approuvé par le DG et dans la devise de sa société
          (``_wms_billing_currency`` refuse sinon la facture) ;
        - il n'a pas déjà de facture de la période (critère de la fin de
          mois) : elle serait sautée, sans recevoir le mois ;
        - aucune de ses lignes facturées par un tarif n'est sans tarif
          validé (``_wms_month_lacks_tariff``, le critère de la fin de mois) :
          la fin de mois refuserait son mois, et le poste cédé ne serait
          facturé par personne ;
        - il a une ligne active de ce poste, avec un tarif validé de ce poste
          en vigueur le 1er (sans tarif, l'entreposage vaut 0).
        """
        self.ensure_one()
        if self.x_wms_validation_state != "validated":
            return False
        if not self._wms_in_company_currency():
            return False
        # sudo : une facture que l'utilisateur ne lit pas compte quand même.
        if self.env["account.move"].sudo().search_count(
            [
                ("move_type", "=", "out_invoice"),
                ("x_wms_contract_id", "=", self.id),
                ("x_wms_period_start", "=", period_start),
                ("x_wms_period_end", "=", period_end),
                ("state", "!=", "cancel"),
            ],
            limit=1,
        ):
            return False
        if self._wms_month_lacks_tariff(period_start, period_end):
            return False
        lines = self._wms_billable_contract_lines(self)
        return any(
            line._get_tariff_config(period_start)
            for line in lines.filtered(lambda line: line.qty_type == qty_type)
        )

    def _wms_bills_whole_month(self, period_start, period_end, qty_type):
        """Le contrat facture-t-il ``qty_type`` (entreposage ou forfait) pour
        la période entière ?

        Oui s'il en couvre au moins un jour et qu'aucun autre contrat de
        facturation du client, commencé après lui dans la période, ne peut
        facturer ce poste : le dernier contrat qui couvre le mois et peut le
        facturer le facture en entier, une fois. Un successeur en brouillon,
        sans ligne de ce type ou sans tarif validé laisse le mois au contrat
        sortant : le lui céder, ce serait ne le faire facturer par personne.
        Un poste qu'un autre contrat du client a déjà facturé pour la période
        ne l'est pas une seconde fois, quel que soit l'ordre des approbations.
        Dans une fin de mois, un successeur qui ne traitera pas la période
        (``_wms_month_end_will_process``) la laisse aussi au contrat sortant.
        """
        own = self._wms_billing_window(period_start, period_end)
        if not own:
            return False
        for other in self._wms_other_billing_contracts():
            window = other._wms_billing_window(period_start, period_end)
            if (
                window
                and window[0] > own[0]
                and other._wms_can_bill(qty_type, period_start, period_end)
                and other._wms_month_end_will_process(period_start, period_end)
            ):
                return False
        return not self._wms_month_billed_elsewhere(period_start, period_end, qty_type)

    def _wms_month_end_will_process(self, period_start, period_end):
        """La fin de mois en cours traitera-t-elle la période pour ce contrat ?

        Hors fin de mois (facture produite à la main), oui. Dans une fin de
        mois (``wms_month_end_run_month`` en contexte, son mois révolu), un
        contrat déjà traité reprend après son dernier mois traité, et refait
        d'abord ses mois traités dont la facture est annulée
        (``_wms_cancelled_processed_months``) ; un contrat jamais traité ne
        commence qu'au mois révolu (``_wms_month_end_periods``) : un mois
        rattrapé avant celui-ci n'est facturé par lui à aucune exécution.
        """
        self.ensure_one()
        run_month = self.env.context.get("wms_month_end_run_month")
        if not run_month:
            return True
        last = self._wms_last_processed_month_end()
        if last:
            return last < period_end or (
                period_start,
                period_end,
            ) in self._wms_cancelled_processed_months(last)
        return period_start >= run_month

    def _wms_month_billed_elsewhere(self, period_start, period_end, qty_type):
        """Un autre contrat du client a-t-il déjà facturé ``qty_type`` pour la
        période ?

        Une facture de la période (critère de la fin de mois : type, contrat,
        période, non annulée), brouillon compris, qui porte une ligne du mois
        pour ce poste : pour le forfait, sa part « forfait », le dépassement
        de chaque contrat restant borné à ses jours. Les éléments arrivés en
        retard (``wms_origin_month``) sont d'un autre mois. Les contrats
        archivés comptent : leur facture reste. Une facture entièrement
        extournée ne compte plus (``account.move._wms_is_fully_reversed``,
        le critère qui libère sa période).
        """
        self.ensure_one()
        # sudo : une facture que l'utilisateur ne lit pas compte quand même.
        others = (
            self.sudo()
            .with_context(active_test=False)
            .search(
                [
                    ("id", "!=", self.id),
                    ("partner_id", "=", self.partner_id.id),
                    ("company_id", "=", self.company_id.id),
                ]
            )
        )
        if not others:
            return False
        domain = [
            ("move_id.move_type", "=", "out_invoice"),
            ("move_id.x_wms_contract_id", "in", others.ids),
            ("move_id.x_wms_period_start", "=", period_start),
            ("move_id.x_wms_period_end", "=", period_end),
            ("move_id.state", "!=", "cancel"),
            ("contract_line_id.qty_type", "=", qty_type),
            ("wms_origin_month", "=", False),
        ]
        if qty_type == "wms_forfait":
            domain.append(("wms_forfait_portion", "=", "forfait"))
        moves = self.env["account.move.line"].sudo().search(domain).move_id
        return any(not move._wms_is_fully_reversed() for move in moves)

    @api.constrains(
        "currency_id",
        "manual_currency_id",
        "journal_id",
        "pricelist_id",
        "partner_id",
        "company_id",
        "contract_line_ids",
        "wms_tariff_config_ids",
    )
    def _check_wms_billing_currency(self):
        self._wms_check_billing_currency()

    def _wms_in_company_currency(self):
        self.ensure_one()
        return self.currency_id == self.company_id.currency_id

    def _wms_check_billing_currency(self):
        """Un contrat de facturation 3PL est dans la devise de sa société.

        Ses tarifs (``wms.tariff.config``, ``price_unit`` des lignes) sont des
        montants sans devise, ceux de la société : mono-devise en dirhams,
        décision écrite (``tasks/plan_ux_menus_vues.md``). Facturés dans une
        autre devise, des dirhams partiraient comme des euros. La devise du
        contrat vient de sa devise propre, sinon de sa liste de prix ou de son
        journal (OCA ``contract._get_computed_currency``) : chacun est vérifié.
        """
        # sudo : qui modifie le contrat peut ne pas lire ses tarifs.
        contracts = self.sudo()
        # Le journal (OCA, calculé stocké) se recalcule après une écriture de
        # la société. Recalculé pendant le calcul de la devise, il relancerait
        # ce contrôle, qui lirait la devise encore en calcul, donc vide.
        contracts._recompute_recordset(["journal_id"])
        for contract in contracts:
            if not contract._wms_is_billing_contract():
                continue
            if not contract._wms_in_company_currency():
                raise contract._wms_currency_error(contract.currency_id)

    def _wms_currency_error(self, other):
        """L'erreur d'un montant 3PL du contrat dans la devise ``other``."""
        self.ensure_one()
        expected = self.company_id.currency_id
        return ValidationError(
            _(
                "Contract '%(contract)s' bills 3PL services, so it must "
                "be in %(currency)s, the currency of its company "
                "'%(company)s', and not in %(other)s: its tariffs are "
                "amounts in %(currency)s. Check its currency, journal "
                "and pricelist.",
                contract=self.name or "",
                currency=expected.name,
                company=self.company_id.display_name,
                other=other.name or "",
            )
        )

    @api.constrains(
        "partner_id",
        "company_id",
        "wms_date_start",
        "wms_date_end",
        "active",
        "contract_line_ids",
        "wms_tariff_config_ids",
        # Lever une résiliation ou la reculer peut créer un chevauchement.
        "is_terminated",
        "terminate_date",
    )
    def _check_wms_single_billing_contract(self):
        """Au plus un contrat de facturation actif par client et société à la fois."""
        for contract in self.sudo():
            if not contract.active or not contract._wms_is_billing_contract():
                continue
            start, end = self._wms_billing_bounds(contract)
            for other in contract._wms_other_billing_contracts():
                other_start, other_end = self._wms_billing_bounds(other)
                if (not start or not other_end or start <= other_end) and (
                    not other_start or not end or other_start <= end
                ):
                    raise ValidationError(
                        _(
                            "Client '%(client)s' already has the active billing "
                            "contract '%(other)s' on these dates in company "
                            "'%(company)s': contract '%(contract)s' cannot "
                            "overlap it.",
                            client=contract.partner_id.display_name,
                            other=other.name or "",
                            company=contract.company_id.display_name,
                            contract=contract.name or "",
                        )
                    )

    def _wms_assert_renewable(self):
        """Refuser toute reconduction que le contrat n'autorise pas."""
        self.ensure_one()
        if not self.wms_tacit_renewal:
            raise ValidationError(
                _(
                    "Contract '%(contract)s' is not marked for tacit "
                    "renewal; no silent extension is possible.",
                    contract=self.name or "",
                )
            )
        if not self.wms_date_start or not self.wms_date_end:
            raise ValidationError(
                _(
                    "Contract '%(contract)s' needs both a start and an end "
                    "date before it can be renewed.",
                    contract=self.name or "",
                )
            )

    def action_wms_apply_tacit_renewal(self):
        """Prolonger le contrat d'une période identique à la période initiale.

        Le référentiel contractuel ne tranche pas entre prolonger la date de fin et l'annuler ;
        la prolongation est retenue parce qu'une date nulle rendrait la
        « période donnée » du dépassement forfaitaire incalculable, et parce qu'elle garde une
        date de fin opposable au client.
        """
        for contract in self:
            contract._wms_assert_renewable()
            # Le terme reconduit est celui de la période *initiale*, dont les
            # DEUX bornes sont figées à la première reconduction. Le dériver
            # d'une fin déjà prolongée doublerait la durée à chaque cycle ;
            # le dériver du début *courant* laisserait une modification
            # ultérieure de la date de début produire un terme négatif, donc
            # une reconduction qui recule la date de fin opposable.
            if not contract.wms_initial_date_end:
                contract.wms_initial_date_start = contract.wms_date_start
                contract.wms_initial_date_end = contract.wms_date_end
            # La période contractuelle est inclusive de ses deux bornes, donc
            # 2026-01-01 → 2026-12-31 est un an et non 364 jours, et le terme
            # se mesure entre les bornes ouvrantes de deux périodes
            # consécutives. On reconduit donc en repartant du lendemain de la
            # fin courante — le début de la période suivante — puis on
            # redescend d'un jour sur sa borne fermante. Ajouter le terme
            # directement à la fin courante ne coïncide que sur les termes
            # annuels : un contrat mensuel y perdrait trois jours dès le
            # deuxième cycle.
            term = relativedelta(
                contract.wms_initial_date_end + timedelta(days=1),
                contract.wms_initial_date_start,
            )
            next_period_start = contract.wms_date_end + timedelta(days=1)
            next_period_end = next_period_start + term - timedelta(days=1)
            if next_period_end <= contract.wms_date_end:
                raise ValidationError(
                    _(
                        "Contract '%(contract)s' has a non-positive renewal "
                        "term; a tacit renewal can only move the end date "
                        "forward.",
                        contract=contract.name or "",
                    )
                )
            contract.wms_date_end = next_period_end
        return True

    @api.model_create_multi
    def create(self, vals_list):
        contracts = super().create(vals_list)
        # Contrôlés après la création : les valeurs par défaut (contexte,
        # ir.default) remplissent aussi ces champs.
        if any(
            state != "draft" for state in contracts.mapped("x_wms_validation_state")
        ) and not has_evidence_write_capability(self):
            raise UserError(_("3PL contract billing state cannot be forged directly."))
        if any(
            contracts.mapped("x_wms_month_end_done_until")
        ) and not has_evidence_write_capability(self):
            raise UserError(_("Only the month-end billing records its progress."))
        return contracts

    def write(self, vals):
        if "x_wms_validation_state" in vals and not has_evidence_write_capability(self):
            raise UserError(_("3PL contract billing state cannot be changed directly."))
        # Avancé à la main, il ferait sauter des mois à la fin de mois.
        if "x_wms_month_end_done_until" in vals and not has_evidence_write_capability(
            self
        ):
            raise UserError(_("Only the month-end billing records its progress."))
        # La règle des sociétés ne filtre qu'avant l'écriture : un contrat, et
        # avec lui ses prestations (société liée stockée), ne passe pas dans
        # une société où l'utilisateur ne travaille pas.
        if (
            "company_id" in vals
            and not self.env.su
            and vals["company_id"] not in self.env.companies.ids
        ):
            raise AccessError(
                _("A contract cannot be moved to a company you are not allowed to work in.")
            )
        # Le taux du contrat facture la couverture du risque : une fois le
        # contrat approuvé, il ne change que comme une version tarifaire
        # validée, par un validateur des tarifs. Changer de société le
        # recalcule aussi ; réécrire la société actuelle ne change rien.
        if (
            {"wms_risk_coverage_rate", "company_id"}.intersection(vals)
            and not self.env.su
            and not self.env.user.has_group("wms_security.group_tariff_validate")
            and self.filtered(
                lambda contract: contract.x_wms_validation_state != "draft"
                and (
                    "wms_risk_coverage_rate" in vals
                    or contract.company_id.id != vals["company_id"]
                )
            )
        ):
            raise AccessError(
                _(
                    "Only tariff validators may change the risk coverage rate of an approved "
                    "contract."
                )
            )
        # Archivé, un contrat sort de la fin de mois (action_archive écrit
        # aussi par ici). Le superutilisateur seul passe outre : la reprise
        # de données est une décision à part. Contrôlé après l'écriture, sur
        # les dates qu'elle pose en même temps.
        archived = self.browse()
        if "active" in vals and not vals["active"] and not self.env.su:
            archived = self.filtered("active")
        # Écrite avec sa valeur actuelle, la société ferait recalculer le
        # journal (OCA, calculé stocké) : un journal choisi à la main
        # retomberait sur celui par défaut. Elle ne s'écrit que si au moins un
        # contrat en change ; le dictionnaire de l'appelant reste intact.
        if "company_id" in vals and all(
            contract.company_id.id == vals["company_id"] for contract in self
        ):
            vals = {key: value for key, value in vals.items() if key != "company_id"}
        result = super().write(vals)
        archived._wms_check_archivable()
        if "company_id" in vals:
            # Les prestations suivent le contrat par leur société liée, sans
            # écriture : leurs palette, bon et ligne de facture se relisent ici.
            self.env["wms.service.event"].sudo().search(
                [("contract_id", "in", self.ids)]
            )._check_company(["pallet_id", "picking_id", "invoice_line_id"])
        return result

    # ── Validation actions ─────────────────────────────────────────────────

    def action_wms_validate(self):
        """The DG approves the contract: month-end billing bills it."""
        self.ensure_one()
        if not self.env.user.has_group("wms_3pl_billing.group_dg"):
            raise UserError(
                _("Only users in the Billing DG group can approve contracts.")
            )
        if self.x_wms_validation_state != "draft":
            raise UserError(
                _("Contract is already in state '%s'.", self.x_wms_validation_state)
            )
        with_evidence_write_capability(self).write(
            {"x_wms_validation_state": "validated"}
        )

    def action_wms_reset_draft(self):
        """Reset validation state to draft (e.g. after corrections)."""
        self.ensure_one()
        if not self.env.user.has_group("wms_3pl_billing.group_dg"):
            raise UserError(_("Only DG users can reset contract validation state."))
        with_evidence_write_capability(self).write({"x_wms_validation_state": "draft"})

    def unlink(self):
        # Its lines go by SQL cascade, without their own unlink.
        self.with_context(active_test=False).contract_line_ids._wms_check_not_billed()
        # The tariff versions go with their contract (ondelete cascade): a
        # validated one, never deleted on its own, must not go this way either.
        # sudo: the caller may not read tariffs; only their existence counts.
        if self.env["wms.tariff.config"].sudo().search_count(
            [("contract_id", "in", self.ids), ("validation_state", "=", "validated")],
            limit=1,
        ):
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise UserError(
                _(
                    "A contract with a validated tariff version cannot be "
                    "deleted: archive it instead."
                )
            )
        return super().unlink()

    # ── Month-end cron ─────────────────────────────────────────────────────

    @api.model
    def _wms_billing_period(self, today=None):
        """Premier et dernier jour du mois **révolu**.

        La facturation de fin de mois couvrait le mois **courant** : lancée
        le 9 octobre, elle facturait « 1 → 31 octobre » alors que vingt-deux
        jours n'avaient pas eu lieu. Les six lignes de contrat déclarent
        pourtant ``recurring_invoicing_type = post-paid``, c'est-à-dire la
        période qui vient de se clore : le code contredisait la donnée qu'il
        sert.

        Le préjudice n'était pas seulement une assiette tronquée. Les
        prestations, la manutention et l'assurance du reste du mois ne
        tombaient dans **aucune** période — ni celle-ci, ni la suivante qui
        borne sur le mois d'après — et étaient donc perdues définitivement.

        Sans date, le jour est celui de la société courante, comme celui du
        relevé de fin de mois (``wms.stock.snapshot._wms_snapshot_today``) :
        le jour UTC du serveur faisait facturer, juste après minuit dans un
        fuseau en avance sur UTC, le mois d'avant.
        """
        today = today or self.env["wms.stock.snapshot"]._wms_snapshot_today()
        period_end = today.replace(day=1) - timedelta(days=1)
        return period_end.replace(day=1), period_end

    @api.model
    def action_wms_billing_month_end(self, companies=None):
        """Month-end billing cron entry point.

        ``companies`` borne la fin de mois à ces sociétés (lancement à la main
        par le DG), cochées ou non ; la tâche planifiée n'en passe pas et ne
        traite que les sociétés où « Automatic Month-end Billing »
        (``res.company.wms_month_end_auto``) est coché : une société décochée
        n'a ni facture, ni relevé, ni récapitulatif de fin de mois.

        Facture le mois **révolu**, conformément au `post-paid` que déclarent
        les lignes de contrat : lancée en octobre, elle couvre septembre. Elle
        bornait auparavant sur le mois courant, ce qui facturait des jours
        non advenus et perdait définitivement les prestations, la manutention
        et l'assurance du reste du mois.

        For each active contract that has 3PL tariff configurations or
        wms_* lines and
        whose dates cover at least one day of the elapsed month:
        1. Trigger wms.stock.snapshot for the last day of the elapsed month.
        2. Iterate all active contract lines with wms_* qty_type.
        3. Compute quantities and generate a draft account.move per contract.

        Errors for individual contracts are caught and logged so one bad contract
        does not block the rest.

        Une tâche planifiée voit les contrats de toutes les sociétés cochées :
        chacune est traitée sous elle-même, avec son jour local pour borner le mois
        révolu, et reçoit son propre récapitulatif.
        """
        if not self.env.su and not self.env.user.has_group("wms_3pl_billing.group_dg"):
            raise AccessError(
                _(
                    "Only Billing DG or the configured system service may "
                    "run month-end billing."
                )
            )

        domain = [
            ("active", "=", True),
            # Un contrat de facturation : un tarif ou une ligne wms_*
            # (un contrat de prestations seules n'a pas de tarif).
            "|",
            ("wms_tariff_config_ids", "!=", False),
            ("contract_line_ids.qty_type", "in", list(WMS_QTY_TYPE_KEYS)),
        ]
        if companies is not None:
            domain.append(("company_id", "in", companies.ids))
        else:
            domain.append(("company_id.wms_month_end_auto", "=", True))
        contracts = self.search(domain)
        result = {
            "created_count": 0,
            "error_count": 0,
            "notified": 0,
            "failures": [],
            "uncovered_stock_count": 0,
            "uncovered_stock": [],
            "uncovered_stock_report_failures": [],
        }
        # A company with stock but no eligible billing contract still needs
        # the read-only month-end warning. Keep the invoice candidate query.
        if companies is None:
            report_domain = [
                ("wms_3pl", "=", True),
                ("wms_month_end_auto", "=", True),
            ]
            if not self.env.su:
                report_domain.append(("id", "in", self.env.companies.ids))
            report_companies = self.env["res.company"].search(report_domain)
        else:
            report_companies = companies.filtered("wms_3pl")
        by_company = contracts.grouped("company_id")
        for company in contracts.company_id | report_companies:
            company_contracts = by_company.get(company, self.browse())
            company_result = self.with_company(
                company
            )._wms_billing_month_end_company(company_contracts.with_company(company))
            for key in result:
                result[key] += company_result[key]
        _logger.info(
            "wms_billing_month_end: done — invoices_created=%d errors=%d notified=%d",
            result["created_count"],
            result["error_count"],
            result["notified"],
        )
        return result

    @api.model
    def action_wms_billing_month_end_manual(self):
        """La fin de mois lancée à la main par le DG, depuis son menu.

        Le DG n'a pas les droits de stock du relevé de fin de mois : une fois
        son groupe contrôlé, la fin de mois tourne comme la tâche planifiée,
        en superutilisateur, mais bornée aux sociétés auxquelles il a accès ; la
        garde d'un contrat déjà facturé pour le mois reste celle de
        ``action_wms_billing_month_end``.
        """
        if not self.env.user.has_group("wms_3pl_billing.group_dg"):
            raise AccessError(
                _(
                    "Only Billing DG or the configured system service may "
                    "run month-end billing."
                )
            )
        # Toutes les sociétés où le DG travaille, pas seulement celles cochées
        # dans le sélecteur : la tâche planifiée est désactivée par défaut,
        # une société décochée resterait sans facture.
        companies = self.env.user.company_ids
        _logger.info(
            "wms_billing_month_end: run by hand by %s for %s",
            self.env.user.login,
            ", ".join(companies.mapped("name")),
        )
        result = self.sudo().action_wms_billing_month_end(companies=companies)
        errors = result["error_count"]
        message = _(
            "%(created)s invoice(s) created, %(errors)s contract(s) in "
            "error, for %(companies)s.",
            created=result["created_count"],
            errors=errors,
            companies=", ".join(companies.mapped("name")),
        )
        # Le DG ne lit pas le journal du serveur : chaque contrat en échec
        # est nommé, avec son client, son mois et sa cause.
        if result["failures"]:
            message = "%s %s" % (
                message,
                _(
                    "In error: %(failures)s",
                    failures="; ".join(
                        _("%(contract)s (%(client)s, %(month)s): %(cause)s", **row)
                        for row in result["failures"]
                    ),
                ),
            )
        if result["uncovered_stock"]:
            message = "%s %s" % (
                message,
                _(
                    "Stock without a covering contract: %(rows)s",
                    rows="; ".join(
                        _("%(owner)s (%(company)s, %(month)s, from %(day)s)",
                          owner=row["owner"],
                          company=row["company"],
                          month=format_date(self.env, row["month"], date_format="MMMM y"),
                          day=format_date(self.env, row["first_day"]))
                        for row in result["uncovered_stock"]
                    ),
                ),
            )
        if result["uncovered_stock_report_failures"]:
            message = "%s %s" % (
                message,
                _(
                    "The stock contract coverage check failed for: %(companies)s. "
                    "Review the server log before closing this month.",
                    companies=", ".join(result["uncovered_stock_report_failures"]),
                ),
            )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Month-end billing"),
                "message": message,
                "type": "warning" if errors or result["uncovered_stock_count"]
                or result["uncovered_stock_report_failures"] else "success",
                "sticky": bool(errors or result["uncovered_stock_count"]
                               or result["uncovered_stock_report_failures"]),
            },
        }

    @api.model
    def _wms_billing_month_end_company(self, contracts):
        """La fin de mois de la société courante, pour ses ``contracts``.

        Chaque contrat facture, du plus ancien au plus récent, les mois
        révolus que la fin de mois n'a pas encore traités pour lui
        (``_wms_month_end_periods``) : un mois sans exécution — serveur
        arrêté le 1er — se rattrape à la suivante au lieu d'être perdu.
        """
        period_start, period_end = self._wms_billing_period()
        # Le partage du mois entre contrats successifs suit ce que cette
        # exécution traitera (_wms_month_end_will_process).
        self = self.with_context(wms_month_end_run_month=period_start)
        contracts = contracts.with_context(wms_month_end_run_month=period_start)

        _logger.info(
            "wms_billing_month_end: running for %s, period %s → %s",
            self.env.company.name,
            period_start,
            period_end,
        )

        created_count = 0
        error_count = 0
        failures = []
        created_moves = self.env["account.move"]
        caught_up_months = set()
        uncovered_stock_report_failures = []
        try:
            with self.env.cr.savepoint():
                uncovered_stock = self._wms_uncovered_stock_owners(
                    self.env.company, period_start, period_end
                )
        except Exception:  # noqa: BLE001 — reporting cannot cancel billing
            uncovered_stock = []
            uncovered_stock_report_failures = [self.env.company.display_name]
            _logger.exception(
                "wms_billing_month_end: stock-without-contract report failed for %s",
                self.env.company.name,
            )

        for contract in contracts:
            for month_start, month_end in contract._wms_month_end_periods(period_start):
                try:
                    # The invoice and every one-way financial link form one
                    # contract-level atomic unit. The catch stays outside the
                    # savepoint so a post-create linking failure rolls all of it back.
                    with self.env.cr.savepoint():
                        move = self._wms_bill_contract_month(
                            contract, month_start, month_end
                        )
                except Exception as e:
                    error_count += 1
                    _logger.error(
                        "wms_billing_month_end: failed for contract %s (%s), "
                        "period %s → %s: %s",
                        contract.name,
                        contract.id,
                        month_start,
                        month_end,
                        e,
                    )
                    failures.append(
                        self._wms_month_end_failure(contract, month_start, e)
                    )
                    # Jamais traité, le contrat ne remonterait pas avant le
                    # mois révolu de l'exécution suivante : son premier mois
                    # en échec serait perdu, et avec lui ce qu'un contrat
                    # sortant lui a cédé (_wms_month_end_will_process). Noté
                    # traité jusqu'à la veille, il est repris le premier.
                    if not contract._wms_last_processed_month_end():
                        contract._wms_mark_month_processed(
                            month_start - timedelta(days=1)
                        )
                    # Les mois suivants attendent celui-ci : facturés avant
                    # lui, ils prendraient ses prestations et sa couverture
                    # pour des éléments arrivés en retard.
                    break
                if move:
                    created_count += 1
                    created_moves |= move
                    if month_start != period_start:
                        caught_up_months.add(month_start)

        # La notification ne peut pas coûter la facturation. Elle arrive après
        # la boucle, dans la même transaction : une exception qui s'en échappe
        # ferait annuler par le planificateur tout ce qui vient d'être écrit —
        # factures brouillon et relevés compris. Un point de reprise ne
        # suffirait pas, il faut que l'exception ne sorte pas.
        try:
            notified = self._wms_notify_month_end(
                created_moves,
                # La période annoncée commence au plus ancien mois rattrapé.
                min(caught_up_months | {period_start}),
                period_end,
                error_count=error_count,
                caught_up_months=sorted(caught_up_months),
                failures=failures,
                uncovered_stock=uncovered_stock,
                uncovered_stock_report_failed=bool(uncovered_stock_report_failures),
            )
        except Exception:  # noqa: BLE001 — prévenir ne doit jamais défaire
            notified = 0
            _logger.exception(
                "wms_billing_month_end : %d facture(s) brouillon écrite(s), "
                "mais la notification a échoué.",
                created_count,
            )
        return {
            "created_count": created_count,
            "error_count": error_count,
            "notified": notified,
            "failures": failures,
            "uncovered_stock_count": len(uncovered_stock),
            "uncovered_stock": uncovered_stock,
            "uncovered_stock_report_failures": uncovered_stock_report_failures,
        }

    @api.model
    def _wms_month_end_failure(self, contract, month_start, error):
        """Un contrat en échec, tel que la fin de mois le nomme : contrat,
        client, mois et cause.

        Une erreur métier (``UserError`` et ses sous-classes) donne son propre
        message ; toute autre exception, une cause technique générique, son
        détail restant au seul journal du serveur.
        """
        if isinstance(error, UserError) and error.args:
            cause = str(error.args[0])
            # Le courriel part dans la langue de la société, quel que soit
            # l'utilisateur qui lance la fin de mois : la cause d'un contrat
            # non validé y est réécrite, le calcul de facturation n'y passe pas.
            line = contract.contract_line_ids[:1]
            if line and cause == line._wms_not_validated_message():
                cause = line.with_context(
                    lang=self.env.company.partner_id.lang
                )._wms_not_validated_message()
        else:
            cause = _("Technical error; the server log gives the detail.")
        return {
            "contract": contract.display_name,
            "client": contract.partner_id.display_name,
            "month": format_date(
                self.env,
                month_start,
                lang_code=self.env.company.partner_id.lang,
                date_format="MMMM y",
            ),
            "cause": cause,
        }

    @api.model
    def _wms_bill_contract_month(self, contract, period_start, period_end):
        """Facturer un mois du contrat ; rend la facture créée, sinon ``None``.

        Une facture non annulée de la période existe déjà : elle est
        contrôlée, jamais refaite. Le mois traité, facture ou non, est noté
        sur le contrat (``_wms_mark_month_processed``).

        Sans facture, un mois qu'une ligne ne peut facturer faute de tarif
        validé (``_wms_month_lacks_tariff``) lève une ``UserError`` avant
        toute écriture : ni facture partielle (ses seules prestations), ni
        mois traité. L'appelant la compte en échec et la notifie, et les
        mois suivants attendent la validation du tarif.
        """
        self._wms_lock_billing_contract(contract)
        existing = self.env["account.move"].search(
            [
                ("move_type", "=", "out_invoice"),
                ("x_wms_contract_id", "=", contract.id),
                ("x_wms_period_start", "=", period_start),
                ("x_wms_period_end", "=", period_end),
                ("state", "!=", "cancel"),
            ],
            limit=1,
        )
        move = None
        if existing:
            self._wms_validate_existing_billing_move(
                existing, contract, period_start, period_end
            )
        else:
            if contract._wms_month_lacks_tariff(period_start, period_end):
                raise UserError(
                    _(
                        "Contract '%(contract)s' has no approved tariff for the "
                        "month starting %(month)s: the month is not billed, and "
                        "the following months wait until the tariff is approved.",
                        contract=contract.display_name,
                        month=period_start,
                    )
                )
            self._wms_generate_and_validate_company_snapshot(
                contract.company_id, period_end
            )
            move = self._generate_invoice_draft(contract, period_start, period_end)
        contract._wms_mark_month_processed(period_end)
        # Ses factures annulées ne laissent plus le mois à refaire, qu'il ait
        # produit une facture ou rien (_wms_cancelled_processed_months).
        # sudo : une facture que l'utilisateur ne lit pas compte quand même.
        redone = (
            self.env["account.move"]
            .sudo()
            .search(
                [
                    ("move_type", "=", "out_invoice"),
                    ("x_wms_contract_id", "=", contract.id),
                    ("x_wms_period_start", "=", period_start),
                    ("x_wms_period_end", "=", period_end),
                    ("state", "=", "cancel"),
                    ("x_wms_month_redone", "=", False),
                ]
            )
        )
        if redone:
            with_evidence_write_capability(redone).write({"x_wms_month_redone": True})
        return move

    def _wms_month_lacks_tariff(self, period_start, period_end):
        """Une ligne du contrat qui se facture par un tarif est-elle sans
        tarif validé pour le mois ?

        Le critère de ``contract_line._get_quantity_to_invoice``, qui rend 0
        à une telle ligne : ce mois n'est pas vide, sa facturation n'est pas
        réglée. Les prestations (``wms_service``) sont tarifées sur leur
        ligne, et le forfait sans tarif lève déjà une erreur.
        """
        self.ensure_one()
        if not self._wms_billing_window(period_start, period_end):
            return False
        return any(
            not line._get_tariff_config(period_start)
            for line in self._wms_billable_contract_lines(self)
            if line.qty_type != "wms_service"
        )

    def _wms_month_end_periods(self, period_start):
        """Les mois que la fin de mois facture au contrat, du plus ancien au
        mois révolu qui commence le ``period_start``.

        Ce sont les mois qui suivent le dernier traité
        (``_wms_last_processed_month_end``), et le mois révolu seul quand aucun
        ne l'a été : la fin de mois ne remonte pas un passé qu'elle n'a jamais
        facturé (contrat repris d'un autre système, début daté d'avant sa mise
        en service) ; un premier mois en échec est repris, la fin de mois
        notant le contrat traité jusqu'à sa veille. Les mois traités dont la
        facture a été annulée, sans facture qui la remplace
        (``_wms_cancelled_processed_months``), sont refaits les premiers,
        même quand des mois suivants l'ont été. Seuls comptent les mois que le contrat couvre
        ou qui lui laissent des éléments arrivés en retard. Au plus
        ``_WMS_MONTH_END_CATCH_UP_MAX``, les plus anciens : les autres
        attendent l'exécution suivante, et un avertissement nomme le contrat.
        """
        self.ensure_one()
        last = self._wms_last_processed_month_end()
        first = last.replace(day=1) + relativedelta(months=1) if last else period_start
        months = self._wms_cancelled_processed_months(last) if last else []
        # Un autre mois traité, facturé ou non, n'est jamais repris.
        month = first
        while month <= period_start:
            month_end = month + relativedelta(months=1, days=-1)
            if self._wms_billing_window(month, month_end) or self._wms_has_late_items(
                month
            ):
                months.append((month, month_end))
            month += relativedelta(months=1)
        # Le mois révolu déjà facturé reste choisi : sa facture est contrôlée
        # (_wms_bill_contract_month), jamais refaite. Traité sans facture, il
        # ne l'est plus.
        period_end = period_start + relativedelta(months=1, days=-1)
        if first > period_start and self.env["account.move"].search_count(
            [
                ("move_type", "=", "out_invoice"),
                ("x_wms_contract_id", "=", self.id),
                ("x_wms_period_start", "=", period_start),
                ("x_wms_period_end", "=", period_end),
                ("state", "!=", "cancel"),
            ],
            limit=1,
        ):
            months.append((period_start, period_end))
        limit = self._WMS_MONTH_END_CATCH_UP_MAX
        if len(months) > limit:
            _logger.warning(
                "wms_billing_month_end : contrat %s (%s), %d mois à facturer ; "
                "facturés maintenant : %s ; laissés à l'exécution suivante : %s",
                self.name,
                self.id,
                len(months),
                ", ".join(str(start) for start, _end in months[:limit]),
                ", ".join(str(start) for start, _end in months[limit:]),
            )
            months = months[:limit]
        return months

    def _wms_cancelled_processed_months(self, last):
        """Les mois traités jusqu'au ``last`` dont la facture a été annulée,
        sans facture non annulée qui la remplace, du plus ancien au plus
        récent : la fin de mois les refait, une fois. Une facture annulée
        qu'elle a déjà refaite (``x_wms_month_redone``) ne compte plus, même
        si son mois n'a rien produit. Les prestations et la
        couverture du risque se jugent sur leurs éléments, non sur la facture
        annulée : le mois compte s'il en reste de non facturés datés jusqu'à
        sa fin, et non s'ils l'ont été ailleurs depuis l'annulation (refait,
        il ne produirait aucune facture et resterait à refaire). Toute autre
        ligne annulée (entreposage, forfait, dépassement reporté) le fait
        refaire tant que le contrat le couvre."""
        self.ensure_one()
        # sudo : une facture que l'utilisateur ne lit pas compte quand même.
        cancelled = (
            self.env["account.move"]
            .sudo()
            .search(
                [
                    ("move_type", "=", "out_invoice"),
                    ("x_wms_contract_id", "=", self.id),
                    ("x_wms_period_start", "!=", False),
                    ("x_wms_period_end", "<=", last),
                    ("state", "=", "cancel"),
                    ("x_wms_month_redone", "=", False),
                ]
            )
        )
        rebuilt_lines = {}
        for move in cancelled:
            period = (move.x_wms_period_start, move.x_wms_period_end)
            rebuilt_lines[period] = rebuilt_lines.get(period, False) or any(
                line.contract_line_id
                and line.contract_line_id.qty_type
                not in ("wms_service", "wms_insurance")
                for line in move.invoice_line_ids
            )
        return [
            (start, end)
            for (start, end), rebuilt in sorted(rebuilt_lines.items())
            if self._wms_month_invoice_cancelled(start, end)
            and (
                (rebuilt and self._wms_billing_window(start, end))
                or self._wms_has_late_items(end + timedelta(days=1))
            )
        ]

    def _wms_month_invoice_cancelled(self, period_start, period_end):
        """La facture du mois a-t-elle été annulée, sans facture non annulée
        qui la remplace ?"""
        self.ensure_one()
        # sudo : une facture que l'utilisateur ne lit pas compte quand même.
        moves = (
            self.env["account.move"]
            .sudo()
            .search(
                [
                    ("move_type", "=", "out_invoice"),
                    ("x_wms_contract_id", "=", self.id),
                    ("x_wms_period_start", "=", period_start),
                    ("x_wms_period_end", "=", period_end),
                ]
            )
        )
        return bool(moves) and all(move.state == "cancel" for move in moves)

    def _wms_last_processed_month_end(self):
        """Le dernier jour que la facturation du contrat a traité, ou ``None``.

        Le progrès de la fin de mois (``x_wms_month_end_done_until``), ou la
        fin de période de la dernière facture 3PL non annulée du contrat, pour
        les mois facturés avant que la fin de mois ne note son progrès.
        """
        self.ensure_one()
        done_until = self.x_wms_month_end_done_until
        dates = [done_until] if done_until else []
        # sudo : une facture que l'utilisateur ne lit pas compte quand même.
        last_move = (
            self.env["account.move"]
            .sudo()
            .search(
                [
                    ("move_type", "=", "out_invoice"),
                    ("x_wms_contract_id", "=", self.id),
                    ("x_wms_period_end", "!=", False),
                    ("state", "!=", "cancel"),
                ],
                order="x_wms_period_end desc",
                limit=1,
            )
        )
        if last_move:
            dates.append(last_move.x_wms_period_end)
        return max(dates, default=None)

    def _wms_mark_month_processed(self, period_end):
        """Noter sur le contrat que la fin de mois a traité le mois qui finit
        le ``period_end``, facture ou non : un mois sans rien à facturer est
        traité et ne retient pas les suivants. Le progrès ne recule jamais."""
        self.ensure_one()
        done_until = self.x_wms_month_end_done_until
        if not done_until or done_until < period_end:
            with_evidence_write_capability(self).write(
                {"x_wms_month_end_done_until": period_end}
            )

    def _wms_check_archivable(self):
        """Un contrat de facturation approuvé ne s'archive qu'une fois la fin
        de mois passée jusqu'à sa date de fin.

        La fin de mois ne facture que les contrats actifs : archivé plus tôt,
        un contrat garde ses mois non traités en attente, et un contrat jamais
        traité les perd au mois suivant (il ne remonte pas avant le mois
        révolu). Comme la fin d'un abonnement ailleurs, on pose la date de
        fin, la fin de mois facture le dernier mois, puis on archive. N'ont
        rien à facturer : le contrat en brouillon, celui qui n'a encore
        couvert aucun jour, et celui qui, jamais traité, a fini avant le mois
        révolu, sans élément arrivé en retard. ``self`` : les contrats qu'on
        archive, lus après l'écriture.
        """
        for contract in self:
            if (
                contract.x_wms_validation_state != "validated"
                or not contract._wms_is_billing_contract()
            ):
                continue
            start, end = self._wms_billing_bounds(contract)
            today = (
                self.env["wms.stock.snapshot"]
                .with_company(contract.company_id)
                ._wms_snapshot_today()
            )
            if start and start > today:
                continue
            last = contract._wms_last_processed_month_end()
            if end and last:
                # Un mois dont la facture est annulée sera refait.
                done = last >= end and not contract._wms_cancelled_processed_months(
                    last
                )
            else:
                done = bool(end) and end < self._wms_billing_period(today)[0]
            # Un élément arrivé après la facture de son mois attend encore la
            # fin de mois suivante.
            if not done or contract._wms_has_late_items(end + timedelta(days=1)):
                raise UserError(
                    _(
                        "Contract '%(contract)s' cannot be archived until "
                        "month-end billing has billed it up to its end date: "
                        "set its end date, let month-end bill its last month, "
                        "then archive it.",
                        contract=contract.display_name,
                    )
                )

    # ── Fin de mois : notification du responsable logistique ─────────────

    @api.model
    def _wms_month_end_recipients(self):
        """Destinataires de la notification de fin de mois.

        La notification vise un rôle — le responsable logistique — et
        non des personnes. La résolution suit donc trois rangs : les
        destinataires explicitement réglés, sinon les membres du groupe
        « Responsable logistique », sinon le contact de la société. Ce dernier
        rang existe pour que l'étape 7 ne disparaisse jamais en silence :
        une facture brouillon que personne ne vérifie est une facture qui
        part fausse.

        Le récapitulatif est celui de la société courante : à chaque rang, un
        contact dont un utilisateur n'est pas autorisé sur elle est écarté.
        """
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(self.MONTH_END_RECIPIENTS_PARAM, "")
            or ""
        )
        ids = [
            int(token)
            for token in raw.replace(";", ",").split(",")
            if token.strip().isdigit()
        ]
        partners = self.env["res.partner"].browse(ids).exists()
        # Le récapitulatif nomme tous les clients facturés et leurs montants :
        # il ne part pas à un contact externe.
        internal = partners.browse(
            partners.sudo()
            .with_context(active_test=False)
            .filtered(lambda partner: not any(user.share for user in partner.user_ids))
            .ids
        )
        rejected = partners - internal
        if rejected:
            _logger.warning(
                "wms_billing_month_end : notification refusée à %s — un "
                "contact externe ne lit pas les factures de tous les clients.",
                ", ".join(rejected.mapped("display_name")),
            )
        allowed = self._wms_month_end_company_partners(internal)
        if allowed:
            return allowed
        group = self.env.ref(
            "wms_security.group_responsable_logistique", raise_if_not_found=False
        )
        if group:
            users = self.env["res.users"].search(
                [
                    ("active", "=", True),
                    ("share", "=", False),
                    ("all_group_ids", "in", group.id),
                    ("company_ids", "in", self.env.company.id),
                ]
            )
            members = self._wms_month_end_company_partners(users.partner_id)
            if members:
                return members
        # Dernier recours, la société elle-même : passée au même filtre, un
        # compte d'une autre société lié à son contact ne le reçoit pas.
        return self._wms_month_end_company_partners(self.env.company.partner_id)

    @api.model
    def _wms_month_end_company_partners(self, partners):
        """Ceux des contacts dont tous les utilisateurs, archivés compris, sont
        autorisés sur la société courante ; les autres sont journalisés. Un
        compte archivé d'une autre société ne laisse pas passer son contact."""
        company = self.env.company
        allowed = partners.sudo().with_context(active_test=False).filtered(
            lambda partner: all(company in user.company_ids for user in partner.user_ids)
        )
        allowed = partners.browse(allowed.ids)
        if partners - allowed:
            _logger.info(
                "wms_billing_month_end : récapitulatif de %s non envoyé à %s, "
                "qui n'ont pas accès à cette société.",
                company.name,
                ", ".join((partners - allowed).sudo().mapped("display_name")),
            )
        return allowed

    @api.model
    def _wms_notify_month_end(
        self,
        moves,
        period_start,
        period_end,
        error_count=0,
        caught_up_months=None,
        failures=None,
        uncovered_stock=None,
        uncovered_stock_report_failed=False,
    ):
        """Prévenir le responsable logistique de l'issue du mois.

        Une seule notification par exécution, récapitulative : quinze clients
        font quinze factures, pas quinze courriels. Elle nomme les mois
        rattrapés (``caught_up_months``, premiers jours des mois facturés avant
        le mois révolu), qu'une exécution manquée avait laissés.

        Le courriel part aussi — et surtout — quand des contrats ont échoué.
        Un traitement de fin de mois qui ne produit rien est le cas où
        prévenir compte le plus : sans cela, un mois entier peut passer sans
        facture, et la seule trace serait une ligne de journal serveur que
        personne ne lit. Il nomme chaque contrat en échec, son client, son mois
        et sa cause (``failures``, de ``_wms_month_end_failure``). Ne se taire
        que lorsqu'il n'y a réellement rien à dire : aucun brouillon, et aucun
        échec.

        :return: nombre de courriels mis en file (0 ou 1)
        """
        if (
            not moves
            and not error_count
            and not uncovered_stock
            and not uncovered_stock_report_failed
        ):
            return 0
        template = self.env.ref(
            "wms_3pl_billing.mail_template_month_end_review",
            raise_if_not_found=False,
        )
        if not template:
            # Le modèle de courriel est une donnée : supprimé, il ne doit pas
            # faire échouer une facturation déjà écrite en base.
            _logger.warning(
                "wms_billing_month_end : modèle de notification introuvable, "
                "%d brouillon(s) non notifié(s).",
                len(moves),
            )
            return 0
        rows = [
            {
                "invoice": move.name or _("Brouillon"),
                "client": move.partner_id.display_name,
                "amount": move.amount_total,
                "currency": move.currency_id.name,
            }
            for move in moves
        ]
        recipients = self._wms_month_end_recipients()
        if not recipients:
            _logger.warning(
                "wms_billing_month_end : récapitulatif de %s non envoyé, aucun "
                "destinataire autorisé sur cette société.",
                self.env.company.name,
            )
            return 0
        lang = self.env.company.partner_id.lang
        rendered = template.with_context(
            # Les dates s'écrivent dans la langue de la société, comme les mois
            # rattrapés, jamais en ISO.
            wms_period_start=format_date(self.env, period_start, lang_code=lang),
            wms_period_end=format_date(self.env, period_end, lang_code=lang),
            wms_invoice_rows=rows,
            wms_invoice_count=len(moves),
            wms_error_count=error_count,
            wms_error_rows=failures or [],
            wms_caught_up_months=", ".join(
                format_date(self.env, month, lang_code=lang, date_format="MMMM y")
                for month in caught_up_months or []
            ),
        )
        email_values = {
            "recipient_ids": [(4, partner.id) for partner in recipients]
        }
        if uncovered_stock or uncovered_stock_report_failed:
            # Render first, then append. The template is noupdate and can be
            # customised by the administrator; replacing its XML on upgrade
            # would discard that work. Use the same per-record language as
            # send_mail_batch; Markup escapes every owner name.
            effective_template, _res_ids = next(iter(
                rendered._classify_per_lang([self.env.company.id]).values()
            ))
            body = effective_template._render_field("body_html", [self.env.company.id])[
                self.env.company.id
            ]
            self = self.with_context(lang=effective_template.env.lang or lang)
            body_html = Markup(body or "")
            if uncovered_stock:
                rows_html = Markup("").join(
                    Markup("<li>%s — %s</li>") % (
                        row["owner"],
                        format_date(
                            self.env, row["first_day"], lang_code=self.env.lang
                        ),
                    )
                    for row in uncovered_stock
                )
                body_html += Markup("<p><strong>%s</strong></p><ul>%s</ul>") % (
                    _("Stock without a covering contract"), rows_html
                )
            if uncovered_stock_report_failed:
                body_html += Markup("<p><strong>%s</strong></p>") % _(
                    "The stock contract coverage check failed. Review the "
                    "server log before closing this month."
                )
            email_values["body_html"] = body_html
        rendered.send_mail(
            self.env.company.id,
            email_values=email_values,
        )
        return 1

    @api.model
    def _wms_lock_billing_contract(self, contract):
        """Serialize one contract's billing until the transaction ends."""
        contract.ensure_one()
        self.env.cr.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (self._WMS_BILLING_LOCK_NAMESPACE, contract.id),
        )

    @api.model
    def _wms_generate_and_validate_company_snapshot(self, company, snapshot_date):
        """Create and verify one company snapshot inside the caller savepoint."""
        Snapshot = self.env["wms.stock.snapshot"].with_company(company)
        Snapshot._create_snapshot(snapshot_date, snapshot_type="monthly")
        expected = {
            key: quantity
            for key, quantity in Snapshot._compute_qty_at_date(snapshot_date).items()
            if key[0]
        }
        actual_records = Snapshot.search(
            [
                ("date", "=", snapshot_date),
                ("snapshot_type", "=", "monthly"),
                ("company_id", "=", company.id),
            ]
        )
        actual = {
            (
                snapshot.owner_id.id,
                snapshot.location_id.id,
                snapshot.product_id.id,
                snapshot.lot_id.id or False,
            ): snapshot.qty
            for snapshot in actual_records
        }
        if actual != expected:
            raise UserError(
                _(
                    "The month-end stock snapshot for company '%(company)s' "
                    "is stale or incomplete. Billing was rolled back; regenerate "
                    "the snapshot after correcting its source evidence.",
                    company=company.display_name,
                )
            )
        return actual_records

    @api.model
    def _wms_validate_existing_billing_move(
        self, move, contract, period_start, period_end
    ):
        """Reject poisoned exact-identity invoices instead of suppressing billing."""
        return move._wms_validate_canonical_billing_move(
            contract.with_company(contract.company_id), period_start, period_end
        )

    def _generate_invoice_draft(self, contract, period_start, period_end):
        """Generate and link one invoice atomically for every caller."""
        with self.env.cr.savepoint():
            return self._generate_invoice_draft_atomic(
                contract, period_start, period_end
            )

    @api.model
    def _wms_billable_contract_lines(self, contract):
        return contract.contract_line_ids.with_company(contract.company_id).filtered(
            lambda line: (
                line.qty_type
                in (
                    "wms_storage",
                    "wms_handling",
                    "wms_insurance",
                    "wms_forfait",
                    # Code SERV — la quantité vient des prestations
                    # confirmées de la période (TASK-076), pas d'un
                    # wms.tariff.config.
                    "wms_service",
                    # Code RISK-OVR — couverture du risque portant sur le
                    # surplus d'un dépassement forfaitaire (TASK-077).
                    "wms_overrun_insurance",
                )
                and not line.is_canceled
            )
        )

    @api.model
    def _wms_fiscal_position(self, contract, company):
        """La position fiscale du client, choisie comme le fait la facture
        Odoo (``account.move._compute_fiscal_position_id``)."""
        partner = contract.partner_id
        delivery = partner.browse(partner.address_get(["delivery"])["delivery"])
        return (
            self.env["account.fiscal.position"]
            .with_company(company)
            ._get_fiscal_position(partner, delivery=delivery)
        )

    @api.model
    def _wms_billing_currency(self, contract, company):
        """La devise d'une facture 3PL : celle de la société, la seule de ses
        tarifs. Un contrat enregistré dans une autre devise avant la règle
        n'est pas facturé."""
        contract._wms_check_billing_currency()
        return company.currency_id

    def _wms_billing_payment_term(self):
        """La condition de paiement d'une facture 3PL : celle du contrat, sinon
        celle du client dans la société du contrat, comme toute facture client.
        Le constructeur et le contrôle d'identité à la création lisent tous deux
        cette valeur."""
        self.ensure_one()
        return (
            self.payment_term_id
            or self.partner_id.with_company(self.company_id).property_payment_term_id
        )

    @api.model
    def _wms_invoice_values(self, contract, company, period_start, period_end):
        values = {
            "move_type": "out_invoice",
            "partner_id": contract.partner_id.id,
            "company_id": company.id,
            "currency_id": self._wms_billing_currency(contract, company).id,
            "fiscal_position_id": self._wms_fiscal_position(contract, company).id,
            "invoice_date": period_end,
            "x_wms_validation_state": "draft",
            "x_wms_contract_id": contract.id,
            "x_wms_period_start": period_start,
            "x_wms_period_end": period_end,
            # What OCA's _prepare_invoice sets, which this builder bypasses.
            "invoice_origin": contract.name,
            "invoice_line_ids": [],
        }
        if contract.journal_id:
            values["journal_id"] = contract.journal_id.id
        values["invoice_payment_term_id"] = contract._wms_billing_payment_term().id
        return values

    @api.model
    def _wms_invoice_line_command(
        self,
        line,
        contract,
        company,
        quantity,
        forfait_portion=False,
        extra_vals=None,
        origin_month=False,
    ):
        company_line = line.with_company(company)
        taxes = company_line.product_id.taxes_id.filtered(
            lambda tax: not tax.company_id or tax.company_id == contract.company_id
        )
        # Les taxes et le compte de produits de l'article, puis ceux que la
        # position fiscale du client leur substitue (zone franche, export),
        # comme sur une facture Odoo saisie à la main.
        fiscal_position = self._wms_fiscal_position(contract, company)
        taxes = fiscal_position.map_tax(taxes)
        account_id = self.with_company(company)._get_invoice_account(company_line)
        if account_id:
            account_id = fiscal_position.map_account(
                self.env["account.account"].browse(account_id)
            ).id
        name = line.name or line.product_id.name or ""
        if forfait_portion == "overrun":
            # La ligne doit énoncer sa propre nature : le CGI marocain
            # (art. 145-III-5°) exige « les prix, quantité et nature » des
            # services rendus, et un dépassement n'est pas le forfait.
            name = _("%(name)s — dépassement", name=name)
        if origin_month:
            # Un élément arrivé après la facture de son mois : la ligne dit
            # de quel mois il est, dans la langue du client.
            name = "%s — %s" % (
                name,
                format_date(
                    self.env,
                    origin_month,
                    lang_code=contract.partner_id.lang,
                    date_format="MMMM y",
                ),
            )
        line_vals = {
            "product_id": line.product_id.id,
            "name": name,
            "quantity": quantity,
            "price_unit": line.price_unit,
            "account_id": account_id,
            "tax_ids": [(6, 0, taxes.ids)],
            "contract_line_id": line.id,
            "wms_forfait_portion": forfait_portion,
            "wms_origin_month": origin_month,
        }
        if forfait_portion == "forfait" and all(
            tax.amount_type in ("percent", "division")
            for tax in taxes.flatten_taxes_hierarchy()
        ):
            # Le forfait se lit « 1 × son montant » : la quantité en dirhams
            # devient le prix de l'unité. Arrondie comme Odoo arrondit la
            # quantité, le prix n'étant pas arrondi : le sous-total reste le
            # produit d'avant, au centime. Le dépassement garde ses dirhams en
            # quantité : le report d'un mois les compte (wms_forfait_overrun).
            # Seulement sous des taxes en pourcentage : une taxe fixe (ou de
            # tout autre calcul) se compte par unité, et changerait.
            digits = self.env["decimal.precision"].precision_get("Product Unit")
            line_vals["quantity"] = 1.0
            line_vals["price_unit"] = (
                fields.Float.round(quantity, precision_digits=digits) * line.price_unit
            )
        if not line_vals["account_id"]:
            # Ni l'article ni sa catégorie n'ont de compte de produits :
            # écrire un compte vide serait refusé par la base. Sans la clé,
            # Odoo applique son repli standard, le compte par défaut du
            # journal de la facture elle-même.
            del line_vals["account_id"]
        if extra_vals:
            # TASK-077 : la base retenue par _qty_overrun_insurance —
            # réelle ou estimée, volume, valeur du surplus, taux — voyage
            # jusqu'ici pour être FIGÉE sur la ligne. C'est elle, et jamais
            # un recalcul, que la régularisation comparera à la valeur réelle
            # (INV-115).
            line_vals.update(extra_vals)
        return (0, 0, line_vals)

    @api.model
    def _wms_storage_line_commands(self, line, contract, company):
        """Une ligne d'entreposage par tarif, d'après les parts que
        ``contract.line._qty_storage`` vient de mémoriser.

        Chaque ligne dit un nombre entier de palettes et le tarif de la
        version en vigueur auquel elles se facturent — jamais le prix saisi
        sur la ligne de contrat, jamais une quantité équivalente arrondie, qui
        perdait des centimes sous la Règle fin de mois. Les parts sont dans
        l'ordre des lignes créées : ``_wms_link_storage_basis_invoice_lines``
        gèle chacune sur la sienne dans le même ordre.
        """
        commands = []
        for part in line._wms_pending_storage_parts():
            extra_vals = {"price_unit": part["price_unit"]}
            if part["late"]:
                extra_vals["name"] = _(
                    "%(name)s — month-end reduced rate",
                    name=line.name or line.product_id.name or "",
                )
            commands.append(
                self._wms_invoice_line_command(
                    line,
                    contract,
                    company,
                    float(len(part["rows"])),
                    extra_vals=extra_vals,
                )
            )
        return commands

    @api.model
    def _wms_finalize_generated_invoice(self, billing_model, values, contract):
        move = billing_model._wms_create_billing_move(values)
        billing_model._wms_link_risk_coverage_invoice_lines(move)
        billing_model._wms_link_service_event_invoice_lines(move)
        billing_model._wms_link_overrun_episode_invoice_lines(move)
        billing_model._wms_link_storage_basis_invoice_lines(move)
        _logger.info(
            "wms_billing_month_end: created draft invoice %s for contract %s",
            move.name,
            contract.name,
        )
        return move

    def _generate_invoice_draft_atomic(self, contract, period_start, period_end):
        """Generate a draft account.move for the given contract and period.

        Returns the created account.move or None if no billable lines.
        """
        contract.ensure_one()
        contract = contract.with_company(contract.company_id)
        # Les jours du mois que le contrat couvre : ses événements s'y bornent.
        window = contract._wms_billing_window(period_start, period_end)
        wms_lines = self._wms_billable_contract_lines(contract)
        if not wms_lines:
            return None
        company = contract.company_id or self.env.company
        billing_model = self.with_company(company)
        invoice_vals = self._wms_invoice_values(
            contract, company, period_start, period_end
        )
        # Sans jour couvert dans la période (contrat terminé), seuls ses
        # éléments arrivés en retard se facturent, plus bas.
        for line in wms_lines if window else wms_lines.browse():
            qty = line._get_quantity_to_invoice(period_start, period_end, period_end)
            if line.qty_type == "wms_forfait":
                # INV-110 : le forfait et son dépassement sont deux
                # prestations de nature différente, donc deux lignes. Fusionnées,
                # la rubrique A affichait zéro les mois de dépassement alors même
                # que le forfait avait été consommé — et une ligne unique ne peut
                # énoncer ni le prix ni la quantité de chacune des deux.
                forfait_amount, overrun_amount = line._wms_pop_forfait_split(qty)
                for portion, amount in (
                    ("forfait", forfait_amount),
                    ("overrun", overrun_amount),
                ):
                    if amount != 0.0:
                        invoice_vals["invoice_line_ids"].append(
                            self._wms_invoice_line_command(
                                line, contract, company, amount, forfait_portion=portion
                            )
                        )
                continue
            if line.qty_type == "wms_service":
                # INV-111 : la seule exception à la garde « qty != 0 ».
                # Une prestation accessoire rendue reste visible sur la facture
                # même tarifée à zéro — c'est la preuve qu'elle a eu lieu, et
                # sa gratuité est un geste commercial que le client doit voir.
                # La supprimer « parce qu'elle est nulle » viole la règle d'affichage
                # des services accessoires.
                #
                # L'exception est délibérément étroite : pour STO, STO-LW, HAND
                # et RISK, zéro veut dire « rien à facturer ce mois-ci », et
                # relâcher la garde pour tous produirait des lignes vides sur
                # chaque facture. La décision d'émettre se prend donc sur
                # l'existence d'une prestation confirmée (INV-112), jamais sur
                # un montant — même principe qu'INV-110 : la classification
                # appartient à la ligne, pas à sa valeur.
                if line._wms_service_line_is_billable(*window):
                    invoice_vals["invoice_line_ids"].append(
                        self._wms_invoice_line_command(line, contract, company, qty)
                    )
                continue
            if line.qty_type == "wms_storage":
                if qty != 0.0:
                    invoice_vals["invoice_line_ids"].extend(
                        self._wms_storage_line_commands(line, contract, company)
                    )
                continue
            # TASK-077 : la base retenue est dépilée quoi qu'il arrive,
            # pour ne rien laisser traîner dans cr.precommit.data quand la
            # ligne n'est finalement pas émise. La garde « qty != 0 »
            # ci-dessous n'est DÉLIBÉRÉMENT pas relâchée pour ce poste : à la
            # différence des services accessoires, un montant nul y signifie « pas de surplus à
            # couvrir », donc pas de fait générateur, donc pas de ligne.
            extra_vals = (
                line._wms_pop_overrun_insurance_basis()
                if line.qty_type == "wms_overrun_insurance"
                else None
            )
            if qty != 0.0:
                invoice_vals["invoice_line_ids"].append(
                    self._wms_invoice_line_command(
                        line,
                        contract,
                        company,
                        qty,
                        extra_vals=extra_vals,
                    )
                )
        # Décision du 11 octobre 2026 : ce qui est arrivé après la facture de
        # son mois se facture ici, une ligne par mois d'origine.
        # Le dépassement d'un mois reporté pour un trou dans la série
        # d'Occupation y entre aussi, sur sa ligne de dépassement et de RISK-OVR.
        for line in wms_lines:
            for month, qty in line._wms_late_months(period_start):
                extra_vals = (
                    line._wms_pop_overrun_insurance_basis(month)
                    if line.qty_type == "wms_overrun_insurance"
                    else None
                )
                if line.qty_type == "wms_service":
                    # INV-111 : même règle d'affichage que la ligne du mois.
                    keep = bool(line.price_unit or line.wms_service_catalog_id.show_when_zero)
                else:
                    keep = qty != 0.0
                if keep:
                    invoice_vals["invoice_line_ids"].append(
                        self._wms_invoice_line_command(
                            line,
                            contract,
                            company,
                            qty,
                            forfait_portion=(
                                "overrun" if line.qty_type == "wms_forfait" else False
                            ),
                            extra_vals=extra_vals,
                            origin_month=month,
                        )
                    )
        if not invoice_vals["invoice_line_ids"]:
            return None
        return self._wms_finalize_generated_invoice(
            billing_model, invoice_vals, contract
        )

    @api.model
    def _wms_create_billing_move(self, invoice_vals):
        """Create one internally-authenticated 3PL billing move."""
        Move = self.env["account.move"]
        Move._wms_validate_billing_identity_values(invoice_vals)
        contract = self.env["contract.contract"].browse(
            invoice_vals["x_wms_contract_id"]
        )
        move = with_evidence_write_capability(Move).create(invoice_vals)
        move.with_env(self.env)._wms_validate_canonical_billing_move(
            contract,
            invoice_vals["x_wms_period_start"],
            invoice_vals["x_wms_period_end"],
        )
        # Never leak the non-serializable capability on the returned recordset.
        return move.with_env(self.env)

    def _wms_link_risk_coverage_invoice_lines(self, move):
        """Relier la ligne de facture de couverture aux palettes réglées.

        ``account.move.line`` n'existe pas encore quand
        ``contract.line._qty_insurance`` calcule le montant à facturer ; le
        rapprochement se fait donc ici, juste après la création réelle de la
        facture, dans la même transaction (TASK-055, INV-029).

        TASK-055 fix cycle 1 (F-1) : c'est aussi ICI, et seulement ici, que
        ``risk_coverage_invoiced`` passe à ``True`` — jamais dans
        ``_qty_insurance``. Cette méthode ne s'exécute qu'après le succès
        réel de ``self.env["account.move"].create(...)`` dans
        ``_generate_invoice_draft`` ; si une exception survient n'importe où
        avant cet appel (calcul d'une autre ligne du même contrat,
        ``account.move.create()`` lui-même), ``_qty_insurance`` n'a laissé
        aucune écriture sur les palettes à annuler — il n'y a donc rien à
        rembobiner : le drapeau à sens unique ne peut plus être posé sans
        facture réelle.
        """
        for inv_line in move.invoice_line_ids:
            contract_line = inv_line.contract_line_id
            if not contract_line or contract_line.qty_type != "wms_insurance":
                continue
            pallets = contract_line._wms_pop_pending_risk_coverage_pallets(
                inv_line.wms_origin_month
            )
            if pallets:
                with_risk_link_capability(pallets).write(
                    {
                        "risk_coverage_invoiced": True,
                        "risk_coverage_invoice_line_id": inv_line.id,
                    }
                )

    @api.model
    def _get_contracts_to_invoice_domain(self, date_ref=None):
        """Le planificateur d'OCA, s'il est réactivé, ne choisit aucun contrat
        que la fin de mois facture : il passe sans erreur, et facture encore
        les autres contrats de la société."""
        domain = super()._get_contracts_to_invoice_domain(date_ref)
        domain.append(
            (
                "contract_line_ids",
                "not any",
                [
                    ("qty_type", "in", list(WMS_QTY_TYPE_KEYS)),
                    ("is_canceled", "=", False),
                ],
            )
        )
        return domain

    def _recurring_create_invoice(self, date_ref=False):
        """La fin de mois est le seul générateur d'un contrat qui a des lignes
        3PL (``data/wms_disarm_oca_invoice_cron.xml``).

        La facture d'OCA n'a ni contrat ni période 3PL : la fin de mois ne la
        voit pas et refacture le mois, et le contrôle Resp. Admin / DG ne
        s'applique pas à elle. Le bouton « Créer les factures » la refuse."""
        for contract in self:
            if self._wms_billable_contract_lines(contract):
                raise UserError(
                    _(
                        "Contract '%(contract)s' has 3PL billing lines: only the "
                        "month-end billing invoices it, for its period and "
                        "through the Resp. Admin and DG approval.",
                        contract=contract.name or "",
                    )
                )
        return super()._recurring_create_invoice(date_ref)

    def _wms_link_service_event_invoice_lines(self, move):
        """Relier chaque prestation facturée à sa ligne de facture.

        Même patron que la couverture du risque : le lien n'est posé qu'après
        la création réelle de la facture. Une prestation liée ne se facture
        plus et ne se modifie plus tant que sa facture n'est pas annulée.
        """
        for inv_line in move.invoice_line_ids:
            contract_line = inv_line.contract_line_id
            if not contract_line or contract_line.qty_type != "wms_service":
                continue
            events = contract_line._wms_pop_pending_service_events(
                inv_line.wms_origin_month
            )
            if events:
                with_evidence_write_capability(events).write(
                    {"invoice_line_id": inv_line.id}
                )

    def _wms_link_storage_basis_invoice_lines(self, move):
        """Geler l'assiette facturable sur la ligne d'entreposage qu'elle a produite.

        Même patron transactionnel que
        :meth:`_wms_link_risk_coverage_invoice_lines` : les lignes
        ``wms.billing.stock.basis`` sont mesurées et persistées par
        ``contract.line._qty_storage``, mais elles ne sont RATTACHÉES à leur
        ligne de facture qu'ici, strictement après le succès réel de
        ``account.move.create()``. Ce rattachement est ce qui les gèle : à
        partir de cet instant, ``_wms_measure_period`` les rend telles
        quelles au lieu de remesurer — une facture émise ne se réécrit pas, et
        l'assiette est la pièce que le client peut contester six mois plus
        tard.

        Si une exception survient n'importe où avant cet appel, aucune ligne
        n'a été gelée : la mesure reste un brouillon que la prochaine
        génération remplacera, il n'y a rien à rembobiner.

        Sous la Règle fin de mois, une ligne d'entreposage devient une ligne
        par tarif (``_wms_storage_line_commands``) : chaque part de
        l'assiette est gelée sur la ligne qui la facture, dans l'ordre de
        création. Un nombre de lignes qui ne répond pas à celui des parts
        lève, et la facture n'est pas créée ; sans assiette mesurée, il n'y a
        rien à geler.
        """
        Basis = self.env["wms.billing.stock.basis"]
        storage_lines = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.contract_line_id.qty_type == "wms_storage"
        )
        for contract_line in storage_lines.contract_line_id:
            parts = contract_line._wms_pop_pending_storage_basis()
            if not parts:
                continue
            inv_lines = storage_lines.filtered(
                lambda inv_line, line=contract_line: inv_line.contract_line_id == line
            ).sorted("id")
            for part, inv_line in zip(parts, inv_lines, strict=True):
                Basis._wms_freeze_to_invoice_line(part["rows"], inv_line)

    def _wms_link_overrun_episode_invoice_lines(self, move):
        """Geler les épisodes de dépassement facturés (TASK-057, INV-040).

        Point d'extension appelé strictement après le succès réel de
        ``self.env["account.move"].create(...)`` dans
        ``_generate_invoice_draft``, même patron transactionnel que
        :meth:`_wms_link_risk_coverage_invoice_lines` ci-dessus. Seul,
        ``wms_3pl_billing`` ne connaît pas d'épisode : rien à geler.
        ``wms_forfait_overrun``, qui dépend de ce module, le redéfinit pour
        rattacher ses épisodes à la ligne de facture qui les porte.
        """

    def _get_invoice_account(self, contract_line):
        """Return the income account for a contract line.

        Falls back to the product's default income account.
        """
        product = contract_line.product_id
        if not product:
            return False
        account = product.property_account_income_id
        if not account:
            account = product.categ_id.property_account_income_categ_id
        return account.id if account else False
