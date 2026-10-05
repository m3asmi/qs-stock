# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
import logging

import calendar

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_logger = logging.getLogger(__name__)

WMS_TARIFF_MODELS = [
    ("storage", "Storage (per pallet/month)"),
    ("handling", "Handling in/out"),
    ("insurance", "Insurance (% declared value)"),
    ("forfait", "Flat-rate forfait"),
]


class WmsTariffConfig(models.Model):
    """Per-contract-line tariff parameters for the 3PL billing engine.

    One record per active tariff model per contract.  A contract may have
    multiple WmsTariffConfig lines (e.g. storage + handling + insurance all
    billed together), each linked to its own contract.line via ``line_id``.
    """

    _name = "wms.tariff.config"
    _description = "3PL Tariff Configuration"
    _order = "contract_id, tariff_model"

    validation_state = fields.Selection(
        [("draft", "Draft"), ("validated", "Validated")],
        default="draft",
        required=True,
        copy=False,
        index=True,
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
        help="Percentage of declared value (wms_valeur_declaree) to bill as insurance.",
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
    def _compute_display_name(self):
        labels = dict(self._fields["tariff_model"].selection)
        for rec in self:
            model_label = labels.get(rec.tariff_model, rec.tariff_model)
            contract_name = rec.contract_id.name or ""
            rec.display_name = f"{contract_name} / {model_label}" if contract_name else model_label

    # ── Constraints ────────────────────────────────────────────────────────
    @api.constrains("tariff_model", "contract_id")
    def _check_unique_model_per_contract(self):
        for rec in self:
            dups = self.search(
                [
                    ("contract_id", "=", rec.contract_id.id),
                    ("tariff_model", "=", rec.tariff_model),
                    ("id", "!=", rec.id),
                ]
            )
            if dups:
                raise ValidationError(
                    _(
                        "A tariff configuration for model '%s' already exists on "
                        "contract '%s'. Only one config per model per contract is allowed."
                    )
                    % (rec.tariff_model, rec.contract_id.name)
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
                        _("Tariff field '%s' cannot be negative.") % fname
                    )
            if rec.rate_insurance < 0 or rec.rate_insurance > 100:
                raise ValidationError(
                    _("Insurance rate must be between 0 and 100 percent.")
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
        return super().write(vals)

    def unlink(self):
        if not self.env.su and not self.env.user.has_group(
            "wms_security.group_tariff_validate"
        ):
            raise AccessError(_("Only tariff validators may delete tariffs."))
        return super().unlink()

    def action_validate(self):
        if not self.env.su and not self.env.user.has_group(
            "wms_security.group_tariff_validate"
        ):
            raise AccessError(_("Only tariff validators may validate tariffs."))
        invalid = self.filtered(lambda record: record.validation_state != "draft")
        if invalid:
            raise ValidationError(_("Only draft tariffs may be validated."))
        super(WmsTariffConfig, self).write({"validation_state": "validated"})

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
                "calculé sans retomber silencieusement sur le tarif normal."
            )
            % rule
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
