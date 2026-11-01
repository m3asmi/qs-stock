# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import logging

import calendar
from datetime import date

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_logger = logging.getLogger(__name__)

WMS_TARIFF_MODELS = [
    ("storage", "Storage (per pallet/month)"),
    ("handling", "Handling in/out"),
    ("insurance", "Insurance (% declared value)"),
    ("forfait", "Flat-rate forfait"),
]


# Contract line types billed from each tariff model (contract_line.py).
TARIFF_MODEL_QTY_TYPES = {
    "storage": ("wms_storage",),
    "handling": ("wms_handling",),
    "insurance": ("wms_insurance",),
    # La couverture du risque sur dépassement lit le même modèle « forfait ».
    "forfait": ("wms_forfait", "wms_overrun_insurance"),
}

# Ce qu'une version validée fige : tout ce qui fait un montant facturé, et
# son état, pour qu'aucun retour en brouillon ne la rende modifiable.
_VERSION_LOCKED_FIELDS = frozenset({
    "validation_state",
    "contract_id",
    "line_id",
    "tariff_model",
    "effective_month",
    "rate_storage",
    "late_rule",
    "late_rule_fixed_day",
    "rate_storage_late",
    "rate_handling_in",
    "rate_handling_out",
    "rate_insurance",
    "forfait_amount",
    "forfait_threshold",
    "rate_overflow",
    "forfait_declared_value",
})


class WmsTariffConfig(models.Model):
    """Per-contract-line tariff parameters for the 3PL billing engine.

    Dated versions per tariff model and contract (decision of 11 October
    2026): a validated version applies from the billing month that follows
    its validation and is never edited again; a change is a new draft version
    (:meth:`action_new_version`). The first validated version of a model has
    no predecessor and applies since always. Every reader goes through
    :meth:`_wms_in_force`.
    """

    _name = "wms.tariff.config"
    _description = "3PL Tariff Configuration"
    _order = "contract_id, tariff_model, effective_month desc nulls last, id desc"

    validation_state = fields.Selection(
        [("draft", "Draft"), ("validated", "Validated")],
        default="draft",
        required=True,
        copy=False,
        index=True,
    )
    effective_month = fields.Date(
        string="Effective Month",
        copy=False,
        readonly=True,
        index=True,
        help="First day of the billing month from which this validated version "
        "applies. Empty: since always, the first validated version of this "
        "tariff model on the contract.",
    )

    # ── Links ──────────────────────────────────────────────────────────────
    contract_id = fields.Many2one(
        "contract.contract",
        string="Contract",
        required=True,
        ondelete="cascade",
        index=True,
    )
    line_id = fields.Many2one(
        "contract.line",
        string="Contract Line",
        domain="[('contract_id', '=', contract_id)]",
        ondelete="set null",
        help="Optional: link to a specific contract line for this tariff.",
    )

    # ── Tariff model ───────────────────────────────────────────────────────
    tariff_model = fields.Selection(
        selection=WMS_TARIFF_MODELS,
        string="Tariff Model",
        required=True,
        default="storage",
    )

    # ── Storage rates ──────────────────────────────────────────────────────
    rate_storage = fields.Float(
        string="Storage Rate (DH/pallet/month)",
        default=0.0,
        digits=(10, 2),
        help="Standard rate per palette per month (billing Modèle 1).",
    )
    late_rule = fields.Selection(
        selection=[
            ("none", "Aucune"),
            ("last_7_days", "7 derniers jours"),
            ("last_10_days", "10 derniers jours"),
            ("fixed_day_23", "Jour fixe (historique)"),
        ],
        string="Règle fin de mois",
        default="none",
        required=True,
        help="Les palettes dont la première entrée tombe dans la fenêtre de "
        "fin de mois sont facturées au tarif réduit, pour le premier mois "
        "d'entreposage uniquement. Par défaut, aucune règle : le tarif "
        "réduit ne s'applique pas.",
    )
    late_rule_fixed_day = fields.Integer(
        string="Jour fixe",
        default=28,
        help="Utilisé uniquement par la règle « Jour fixe ». Se règle par "
        "contrat sans nouvelle livraison. Borné à 1–28 : le "
        "seuil vaut ce jour + 1, et un seuil au-delà de 29 n'existe pas en "
        "février.",
    )
    late_threshold_day_display = fields.Integer(
        string="Seuil du mois courant",
        compute="_compute_late_threshold_day_display",
        help="Jour à partir duquel le tarif réduit s'applique ce mois-ci. "
        "Les règles J-7 et J-10 donnent un seuil qui dépend de la longueur du "
        "mois ; l'afficher évite d'avoir à le recalculer de tête.",
    )
    rate_storage_late = fields.Float(
        string="Tarif réduit fin de mois (DH/palette)",
        default=0.0,
        digits=(10, 2),
        help="Tarif appliqué au premier mois d'entreposage des palettes dont "
        "la première entrée tombe dans la fenêtre de fin de mois définie "
        "par `late_rule` (aucune / 7 derniers jours / 10 derniers jours / "
        "jour fixe historique).",
    )

    # ── Handling rates ─────────────────────────────────────────────────────
    rate_handling_in = fields.Float(
        string="Handling-in Rate (DH/pallet received)",
        default=0.0,
        digits=(10, 2),
    )
    rate_handling_out = fields.Float(
        string="Handling-out Rate (DH/pallet shipped)",
        default=0.0,
        digits=(10, 2),
    )

    # ── Insurance rate ─────────────────────────────────────────────────────
    rate_insurance = fields.Float(
        string="Insurance Rate (%)",
        default=0.0,
        digits=(10, 4),
        help="History only: risk coverage is billed at the contract's "
        "negotiated rate (Risk Coverage Rate), not at this one.",
    )

    # ── Forfait (flat-rate hybrid) ─────────────────────────────────────────
    forfait_amount = fields.Float(
        string="Forfait Amount (DH/month)",
        default=0.0,
        digits=(10, 2),
        help="Fixed monthly amount regardless of pallet count.",
    )
    forfait_threshold = fields.Float(
        string="Forfait Threshold (pallets)",
        default=0.0,
        digits=(10, 2),
        help="When actual pallets exceed this, the overflow is billed at rate_overflow.",
    )
    rate_overflow = fields.Float(
        string="Overflow Rate (DH/pallet over threshold)",
        default=0.0,
        digits=(10, 2),
        help="Per-pallet rate for pallets exceeding the forfait threshold.",
    )
    forfait_declared_value = fields.Float(
        string="Valeur déclarée contractuelle (DH)",
        default=0.0,
        digits=(16, 2),
        help="Valeur de la marchandise déclarée au contrat pour les "
        "``forfait_threshold`` palettes contractuelles. Elle sert de base "
        "à l'estimation au prorata de la valeur du surplus quand le "
        "client n'a pas communiqué la valeur réelle de son dépassement : "
        "(palettes en dépassement / palettes contractuelles) × cette "
        "valeur. Elle vit ici, à côté des palettes contractuelles dont "
        "elle est le pendant, pour que le numérateur et le dénominateur "
        "de cette fraction ne puissent pas diverger de référentiel.",
    )

    # ── Display name ───────────────────────────────────────────────────────
    @api.depends("tariff_model", "contract_id.name")
    @api.depends_context("lang")
    def _compute_display_name(self):
        # The tariff model's label in the user's language
        labels = dict(self._fields["tariff_model"]._description_selection(self.env))
        for rec in self:
            model_label = labels.get(rec.tariff_model, rec.tariff_model)
            contract_name = rec.contract_id.name or ""
            rec.display_name = f"{contract_name} / {model_label}" if contract_name else model_label

    # ── Constraints ────────────────────────────────────────────────────────
    @api.model
    def _wms_check_version_slot(self, contract_id, tariff_model, state, month, exclude_ids=()):
        """At most one draft, and one validated version per effective month.

        Checked before writing, for its message: the unique indexes below
        hold the rule against concurrent transactions, but a database error
        is all they say.
        """
        domain = [
            ("contract_id", "=", contract_id),
            ("tariff_model", "=", tariff_model),
            ("validation_state", "=", state),
            ("id", "not in", list(exclude_ids)),
        ]
        if state == "validated":
            domain.append(("effective_month", "=", month))
        if not self.search_count(domain, limit=1):
            return
        contract = self.env["contract.contract"].browse(contract_id)
        if state == "draft":
            raise ValidationError(
                _(
                    "Contract '%(contract)s' already has a draft version "
                    "of this tariff model: validate or delete it first.",
                    contract=contract.name,
                )
            )
        raise ValidationError(
            _(
                "Contract '%(contract)s' already has a version of this tariff "
                "model validated for that month: validate the new one next month.",
                contract=contract.name,
            )
        )

    # Les index tiennent la règle de _wms_check_version_slot entre deux
    # transactions concurrentes, qu'une recherche préalable ne voit pas.
    _one_draft_per_model = models.UniqueIndex(
        "(contract_id, tariff_model) WHERE validation_state = 'draft'",
        "Un contrat n'a qu'une version brouillon par modèle tarifaire.",
    )
    _one_validated_per_month = models.UniqueIndex(
        "(contract_id, tariff_model, COALESCE(effective_month, '0001-01-01'::date))"
        " WHERE validation_state = 'validated'",
        "Un contrat n'a qu'une version validée par modèle tarifaire et par mois.",
    )

    _late_rule_fixed_day_range = models.Constraint(
        "CHECK(late_rule_fixed_day >= 1 AND late_rule_fixed_day <= 28)",
        "Le jour fixe de fin de mois doit être compris entre 1 et 28.",
    )

    @api.constrains("rate_storage", "rate_storage_late", "rate_handling_in",
                    "rate_handling_out", "rate_insurance", "rate_overflow",
                    "forfait_declared_value")
    def _check_positive_rates(self):
        for rec in self:
            for fname in (
                "rate_storage",
                "rate_storage_late",
                "rate_handling_in",
                "rate_handling_out",
                "rate_overflow",
                # Une valeur déclarée négative rendrait la couverture du
                # risque sur dépassement négative — un avoir spontané.
                "forfait_declared_value",
            ):
                if rec[fname] < 0:
                    raise ValidationError(
                        _("Tariff field '%s' cannot be negative.", fname)
                    )
            if rec.rate_insurance < 0 or rec.rate_insurance > 100:
                raise ValidationError(
                    _("Insurance rate must be between 0 and 100 percent.")
                )

    @api.constrains("validation_state", "late_rule", "rate_storage_late")
    def _check_wms_late_rate(self):
        """Décision du 20 octobre 2026 : une version validée dont la règle de
        fin de mois est active porte un tarif réduit positif. À zéro, les
        palettes entrées en fin de mois seraient facturées 0 leur premier
        mois (``contract.line``, part tardive au ``rate_storage_late``)."""
        for version in self:
            if (
                version.validation_state == "validated"
                and version.late_rule != "none"
                and version.rate_storage_late <= 0
            ):
                raise ValidationError(
                    _(
                        "Contract '%(contract)s': the month-end late rule is "
                        "active, so the tariff needs a late rate above zero. "
                        "Enter the late rate, or choose no month-end rule.",
                        contract=version.contract_id.name or "",
                    )
                )

    @api.constrains(
        "validation_state", "tariff_model", "forfait_amount", "forfait_threshold", "rate_overflow"
    )
    def _check_wms_forfait_completeness(self):
        """INV-106 — la version forfait validée d'un contrat Forfaitaire porte
        le montant mensuel, le seuil de palettes et le tarif de dépassement que
        la facturation lit (``contract.line._qty_forfait``). Un seuil laissé à
        zéro ferait facturer tout le volume en dépassement en plus du forfait :
        le cahier des charges ne lui donne aucun sens. La bascule du contrat
        vers Forfaitaire est vérifiée côté contrat."""
        self._wms_check_forfait_amounts()

    def _wms_check_forfait_amounts(self):
        for version in self:
            if (
                version.validation_state != "validated"
                or version.tariff_model != "forfait"
                or version.contract_id.wms_contract_type != "forfaitaire"
            ):
                continue
            missing = []
            if not version.forfait_amount:
                missing.append(_("monthly amount"))
            if not version.forfait_threshold:
                missing.append(_("pallet threshold"))
            if not version.rate_overflow:
                missing.append(_("overrun tariff"))
            if missing:
                raise ValidationError(
                    _(
                        "Contract '%(contract)s' is Forfaitaire, so its "
                        "validated forfait tariff must carry its %(missing)s.",
                        contract=version.contract_id.name or "",
                        missing=", ".join(missing),
                    )
                )

    @api.constrains("contract_id")
    def _check_wms_single_billing_contract(self):
        """Un tarif fait de son contrat un contrat de facturation : au plus un
        actif par client et société sur une même période."""
        self.contract_id._check_wms_single_billing_contract()

    @api.constrains("contract_id")
    def _check_wms_billing_currency(self):
        """Un tarif fait de son contrat un contrat de facturation : ses
        montants sont dans la devise de la société, le contrat aussi."""
        self.contract_id._wms_check_billing_currency()

    def _wms_check_contract_access(self, contract_id):
        """Un tarif suit la société de son contrat : la règle d'accès ne filtre
        qu'avant l'écriture, la société du contrat visé se contrôle donc ici,
        sans exiger le droit de lire les contrats (le commercial propose sans)."""
        if not contract_id:
            return
        company = self.env["contract.contract"].browse(contract_id).sudo().company_id
        if company not in self.env.companies:
            raise AccessError(
                _("This contract belongs to a company you are not allowed to work in.")
            )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            if not self.env.user.has_group("wms_security.group_tariff_propose"):
                raise AccessError(_("Only tariff proposers may create tariff drafts."))
            for vals in vals_list:
                if vals.get("validation_state", "draft") != "draft":
                    raise AccessError(_("A tariff must be created as a draft."))
                vals["validation_state"] = "draft"
                self._wms_check_contract_access(vals.get("contract_id"))
        for vals in vals_list:
            self._wms_check_version_slot(
                vals.get("contract_id"),
                vals.get("tariff_model") or self._fields["tariff_model"].default(self),
                vals.get("validation_state", "draft"),
                vals.get("effective_month", False),
            )
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            can_validate = self.env.user.has_group(
                "wms_security.group_tariff_validate"
            )
            if not self.env.user.has_group("wms_security.group_tariff_propose"):
                raise AccessError(_("Only tariff proposers may modify tariff drafts."))
            # Context is caller-controlled over RPC and cannot authenticate a
            # state transition. action_validate() bypasses this override only
            # after checking the validator group.
            if "validation_state" in vals:
                raise AccessError(_("Use the Validate action to validate a tariff."))
            validated = self.filtered(
                lambda record: record.validation_state == "validated"
            )
            if validated and not can_validate:
                raise AccessError(_("Only tariff validators may modify validated tariffs."))
            if "contract_id" in vals:
                self._wms_check_contract_access(vals["contract_id"])
        # Superuser included: an invoice already computed from a validated
        # version must stay explainable by it.
        if _VERSION_LOCKED_FIELDS.intersection(vals) and self.filtered(
            lambda record: record.validation_state == "validated"
        ):
            raise ValidationError(
                _(
                    "A validated tariff version cannot be modified: create a new "
                    "version from it, then validate it."
                )
            )
        if {"contract_id", "tariff_model"}.intersection(vals):
            for rec in self:
                self._wms_check_version_slot(
                    vals.get("contract_id", rec.contract_id.id),
                    vals.get("tariff_model", rec.tariff_model),
                    rec.validation_state,
                    rec.effective_month,
                    exclude_ids=self.ids,
                )
        return super().write(vals)

    def unlink(self):
        if not self.env.su and not self.env.user.has_group(
            "wms_security.group_tariff_validate"
        ):
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise AccessError(_("Only tariff validators may delete tariffs."))
        # Superuser included: a validated version may have been read by an
        # invoice; only a draft is deleted.
        if self.filtered(lambda record: record.validation_state == "validated"):
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise UserError(
                _("A validated tariff version cannot be deleted; only a draft can.")
            )
        return super().unlink()

    # pylint: disable-next=missing-return  # super() is the parent's write, past the guard
    def action_validate(self):
        if not self.env.su and not self.env.user.has_group(
            "wms_security.group_tariff_validate"
        ):
            raise AccessError(_("Only tariff validators may validate tariffs."))
        invalid = self.filtered(lambda record: record.validation_state != "draft")
        if invalid:
            raise ValidationError(_("Only draft tariffs may be validated."))
        for rec in self:
            # The first validated version has no predecessor: it applies since
            # always, so the month of its validation is billed with it.
            has_predecessor = self.search_count(
                [
                    ("contract_id", "=", rec.contract_id.id),
                    ("tariff_model", "=", rec.tariff_model),
                    ("validation_state", "=", "validated"),
                ],
                limit=1,
            )
            month = rec._wms_next_billing_month() if has_predecessor else False
            self._wms_check_version_slot(
                rec.contract_id.id, rec.tariff_model, "validated", month, exclude_ids=rec.ids
            )
            super(WmsTariffConfig, rec).write(
                {"validation_state": "validated", "effective_month": month}
            )

    def _wms_next_billing_month(self):
        """First day of the month after today, in the company's timezone."""
        self.ensure_one()
        partner_tz = self.contract_id.company_id.partner_id.tz
        record = self.with_context(tz=partner_tz) if partner_tz else self
        return fields.Date.context_today(record).replace(day=1) + relativedelta(months=1)

    def action_new_version(self):
        """Copy a validated version into a new draft version, and open it."""
        self.ensure_one()
        if self.validation_state != "validated":
            raise UserError(_("A new version is created from a validated tariff."))
        version = self.copy()
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": version.id,
            "view_mode": "form",
            "target": "current",
        }

    @api.model
    def _wms_in_force(self, domain, on_date):
        """Validated versions in force on ``on_date`` among ``domain``.

        Per contract and tariff model, the version with the latest effective
        month on or before ``on_date``; an empty month reads "since always".
        Keeps the search order of the versions returned.
        """
        versions = self.search(
            list(domain)
            + [
                ("validation_state", "=", "validated"),
                "|",
                ("effective_month", "=", False),
                ("effective_month", "<=", on_date),
            ]
        )
        latest = {}
        for version in versions:
            key = (version.contract_id.id, version.tariff_model)
            month = version.effective_month or date.min
            if key not in latest or month > (latest[key].effective_month or date.min):
                latest[key] = version
        return versions.filtered(
            lambda version: latest[(version.contract_id.id, version.tariff_model)] == version
        )

    @api.model
    def _wms_get_late_threshold_day(self, rule, year, month):
        """Premier jour du mois **auquel** le tarif réduit s'applique.

        Un seul sens, pour qu'une seule comparaison suffise : ``jour >= seuil``.
        L'ambiguïté coûterait un jour entier de facturation, et un décalage
        d'un jour dans un seuil est le genre d'erreur qui ne se voit qu'à la
        facture du client.

        Renvoie ``None`` quand aucune règle ne s'applique — une absence, pas un
        jour 0 ou 32 qui se comparerait par accident.

        Les fenêtres J-7 et J-10 sont calendaires et bornes comprises :
        « 7 derniers jours » d'un mois de 30 jours couvre du 24 au 30, ce que la
        table d'exemples de la Règle fin de mois confirme (23 normal, 24 réduit).
        Un jour fixe serait arithmétiquement faux les cinq mois qui ne comptent
        pas 30 jours.

        La règle historique disait « après le 23 », donc réduit **à partir du
        24** : ``fixed_day_23`` renvoie donc le jour fixe + 1, pour que les
        contrats existants ne changent pas d'un centime.
        """
        if rule == "none":
            return None
        if rule == "fixed_day_23":
            fixed_day = self.late_rule_fixed_day or self._fields[
                "late_rule_fixed_day"
            ].default(self)
            return fixed_day + 1
        days_in_month = calendar.monthrange(year, month)[1]
        if rule == "last_7_days":
            return days_in_month - 6
        if rule == "last_10_days":
            return days_in_month - 9
        raise UserError(
            _(
                "Règle fin de mois inconnue : '%s'. Le tarif ne peut pas être "
                "calculé sans retomber silencieusement sur le tarif normal.",
                rule,
            )
        )

    def _wms_get_late_threshold_date(self, rule, period_first_date):
        """Le seuil comme date, ou ``None`` si la fenêtre est vide ce mois-là.

        Un seuil supérieur à la longueur du mois n'est pas une erreur de
        saisie : « jour fixe 28 » donne un seuil au 29, qui n'existe pas en
        février commun. La fenêtre réduite est alors vide et le tarif normal
        s'applique. Construire la date ici, en un seul endroit, évite qu'un
        ``replace(day=...)`` hors bornes ne fasse tomber le calcul de
        facturation — un plantage de cron plutôt qu'une facture.
        """
        day = self._wms_get_late_threshold_day(
            rule, period_first_date.year, period_first_date.month
        )
        if day is None:
            return None
        days_in_month = calendar.monthrange(
            period_first_date.year, period_first_date.month
        )[1]
        if day < 1 or day > days_in_month:
            return None
        return period_first_date.replace(day=day)

    @api.depends("late_rule", "late_rule_fixed_day")
    def _compute_late_threshold_day_display(self):
        today = fields.Date.context_today(self)
        for config in self:
            threshold = config._wms_get_late_threshold_day(
                config.late_rule, today.year, today.month
            )
            config.late_threshold_day_display = threshold or 0
