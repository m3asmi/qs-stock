# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Machine à états 24 h/48 h du dépassement forfaitaire (TASK-057).

Un ``wms.overrun.episode`` transforme la série d'``Occupation`` de
``wms.occupancy.record`` (TASK-056, lue ici, jamais modifiée) en décision de
facturation : un épisode démarre au premier relevé en dépassement, se ferme
au premier relevé repassé sous le seuil, et n'est facturable — pour son
volume **soutenu**, jamais son pic — qu'à partir de 48 h de dépassement
continu. Un épisode de moins de 24 h est enregistré mais jamais
facturé (tolérance explicite) ; entre 24 h et 48 h il est seulement
« surveillé ».

Trois champs figent, au niveau de l'épisode, l'identité et la valeur du
surplus :

* ``surplus_pallet_ids`` — l'**union** des ``overrun_pallet_ids`` de tous
  les relevés de l'épisode : c'est la traçabilité (« quelles marchandises
  ont été en dépassement »), et son cardinal peut dépasser
  ``sustained_overrun`` quand les palettes tournent sous un dépassement
  stable (INV-070).
* ``surplus_avg_declared_value`` — la moyenne, sur les relevés de
  l'épisode, du rapport ``record.surplus_declared_value /
  record.overrun_count`` : la valeur (« combien vaut le surplus »),
  jamais une somme sur l'union (INV-071).
* ``surplus_declared_value`` — ``sustained_overrun × surplus_avg_declared_
  value`` : un compte (de positions) multiplié par une moyenne, exactement
  la forme du repli de la couverture du risque.

Ces trois champs sont calculés une fois, en Python, et **gelés** dès que
l'épisode est clos (INV-072) — jamais des champs ``compute``/``@api.depends``
recalculés depuis l'état courant des relevés ou des palettes, pour la même
raison que ``wms.occupancy.record`` (voir sa docstring) : les relevés
horaires sont purgés après la période de conservation, et l'épisode doit
rester lisible après cette purge.
"""

import logging
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import format_date

_logger = logging.getLogger(__name__)

TOLERATED = "tolerated"
WATCHED = "watched"
BILLABLE = "billable"

OVERRUN_STATES = [
    (TOLERATED, "Toléré (< 24 h)"),
    (WATCHED, "Surveillé (24-48 h)"),
    (BILLABLE, "Facturable (>= 48 h)"),
]

# Paliers du dépassement — deux seuils, trois états, rien de plus (Simplicity Budget).
WATCHED_HOURS = 24.0
BILLABLE_HOURS = 48.0

# Non-serializable capability used only by the private transition method.
# An RPC caller cannot forge object identity through ``context``.
_MARK_BILLED_TOKEN = object()
# Same kind, held only by _wms_release_billing: the release of a never-posted
# draft that is cancelled.
_RELEASE_BILLING_TOKEN = object()

# Mois ouverts recalculés pour la facture en cours, clos à sa création :
# {(contrat, premier jour du mois facturé):
#     {report: (volume dû, [(dépassement soutenu, valeur du surplus)])}}.
# RISK-OVR due d'un mois ouvert, posée par wms_3pl_billing (contract_line).
_INSURANCE_DUE_KEY = "wms_3pl_billing.deferred_insurance_due"
_REGULARISED_KEY = "wms_forfait_overrun.regularised_deferrals"

# Champs figés une fois l'épisode clos (end_datetime posé) et a fortiori une
# fois facturé (INV-040, INV-072). La même écriture qui pose end_datetime ou
# billed pour la première fois reste autorisée : le filtre ci-dessous lit
# l'état *avant* l'écriture en cours.
_FROZEN_ONCE_CLOSED_FIELDS = {
    "peak_overrun",
    "sustained_overrun",
    "surplus_pallet_ids",
    "surplus_avg_declared_value",
    "surplus_declared_value",
    "state",
    "end_datetime",
    "duration_hours",
}

_IMMUTABLE_IDENTITY_FIELDS = {
    "owner_id",
    "contract_id",
    "start_datetime",
    "company_id",
    "currency_id",
}


class OccupancyGapError(UserError):
    """Trou dans la série d'Occupation : le seul cas où la facture part sans
    son dépassement (décision du 11 octobre 2026). Toute autre erreur reste
    une ``UserError`` ordinaire et annule la facture du contrat."""

    def __init__(self, message, missing):
        super().__init__(message)
        self.missing = missing


class WmsOverrunEpisode(models.Model):
    _name = "wms.overrun.episode"
    _inherit = ["mail.thread"]
    _description = "Épisode de dépassement forfaitaire"
    _order = "start_datetime desc"
    _check_company_auto = True

    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client",
        required=True,
        index=True,
        readonly=True,
    )
    contract_id = fields.Many2one(
        comodel_name="contract.contract",
        check_company=True,
        string="Contrat",
        required=True,
        index=True,
        readonly=True,
    )
    start_datetime = fields.Datetime(
        string="Début",
        required=True,
        readonly=True,
        index=True,
        help="Datetime du premier relevé en dépassement de l'épisode.",
    )
    end_datetime = fields.Datetime(
        string="Fin",
        readonly=True,
        index=True,
        help="Datetime du premier relevé repassé sous le seuil, ou de la "
        "clôture de facturation qui a figé un épisode encore ouvert. Vide "
        "tant que l'épisode reste ouvert et non facturé.",
    )
    duration_hours = fields.Float(
        string="Durée (h)",
        readonly=True,
        digits=(10, 2),
    )
    # Un épisode porte un niveau (des palettes, une valeur), pas un flux :
    # plusieurs épisodes ne s'additionnent pas. La facturation retient le plus
    # fort du mois (INV-039, _wms_declared_surplus_value de contract_line dans
    # ce module) ; les
    # regroupements et le tableau croisé montrent donc le maximum.
    peak_overrun = fields.Integer(
        string="Pic de dépassement",
        readonly=True,
        aggregator="max",
        help="Nombre maximal de palettes en dépassement observé pendant "
        "l'épisode. Ce pic ne sert jamais de base à la facturation : "
        "c'est le dépassement soutenu qui la porte.",
    )
    sustained_overrun = fields.Integer(
        string="Dépassement soutenu",
        readonly=True,
        aggregator="max",
        help="Volume de dépassement réellement facturable : le plus haut volume "
        "tenu 48 heures d'affilée, ou le minimum de l'épisode s'il n'a pas "
        "encore duré 48 heures. Un pic bref n'est jamais facturé.",
    )
    state = fields.Selection(
        selection=OVERRUN_STATES,
        string="Statut",
        required=True,
        readonly=True,
        index=True,
        tracking=True,
    )
    billed = fields.Boolean(
        string="Facturé",
        default=False,
        readonly=True,
        copy=False,
        index=True,
        help="Drapeau à sens unique : ne passe à True que strictement après le "
        "succès réel de account.move.create — jamais avant (voir "
        "contract_line._wms_forfait_overflow_episodes dans "
        "wms_3pl_billing). N'en revient que si sa facture, encore brouillon "
        "et jamais comptabilisée, est annulée.",
    )
    invoice_line_id = fields.Many2one(
        comodel_name="account.move.line",
        check_company=True,
        string="Ligne de facture",
        readonly=True,
        copy=False,
        help="Ligne de facture ayant réglé le dépassement du mois. Plusieurs "
        "épisodes facturables du même mois peuvent partager la même ligne "
        "(le volume du mois est le maximum, pas la somme, des épisodes "
        "facturables).",
    )
    surplus_pallet_ids = fields.Many2many(
        comodel_name="wms.pallet",
        check_company=True,
        relation="wms_overrun_episode_pallet_rel",
        column1="episode_id",
        column2="pallet_id",
        ondelete="restrict",
        string="Palettes en surplus",
        readonly=True,
        help="Union des overrun_pallet_ids de tous les relevés de l'épisode — "
        "traçabilité exigée par le contrat. Son cardinal peut dépasser "
        "sustained_overrun quand les palettes tournent sous un "
        "dépassement stable; ce n'est pas une anomalie.",
    )
    surplus_avg_declared_value = fields.Monetary(
        string="Valeur déclarée moyenne du surplus",
        currency_field="currency_id",
        readonly=True,
        aggregator="avg",
        help="Moyenne, sur les relevés de l'épisode, de "
        "record.surplus_declared_value / record.overrun_count.",
    )
    surplus_declared_value = fields.Monetary(
        string="Valeur déclarée du surplus",
        currency_field="currency_id",
        readonly=True,
        aggregator="max",
        help="Valeur estimée du surplus facturable, calculée au prorata du "
        "dépassement soutenu — jamais la somme des valeurs déclarées des "
        "palettes concernées.",
    )
    currency_id = fields.Many2one(
        comodel_name="res.currency",
        default=lambda self: self.env.company.currency_id,
        required=True,
        readonly=True,
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self.env.company,
        required=True,
        index=True,
        readonly=True,
    )

    _sustained_le_peak = models.Constraint(
        "CHECK(sustained_overrun <= peak_overrun)",
        "le dépassement soutenu ne peut jamais dépasser le pic.",
    )
    _peak_non_negative = models.Constraint(
        "CHECK(peak_overrun >= 0)",
        "Le pic de dépassement ne peut pas être négatif.",
    )
    _sustained_non_negative = models.Constraint(
        "CHECK(sustained_overrun >= 0)",
        "Le dépassement soutenu ne peut pas être négatif.",
    )
    _end_after_start = models.Constraint(
        "CHECK(end_datetime IS NULL OR end_datetime > start_datetime)",
        "La fin d'un épisode doit être postérieure à son début.",
    )
    _contract_start_uniq = models.Constraint(
        "UNIQUE(contract_id, start_datetime)",
        "Un contrat ne peut avoir qu'un épisode pour une même heure de début.",
    )

    @api.depends("owner_id.display_name", "start_datetime")
    @api.depends_context("lang", "tz")
    def _compute_display_name(self):
        """Le fil d'ariane affichait « wms.overrun.episode,1 ».

        Un épisode n'a pas de nom à lui : il se désigne par son client et le
        jour de son début, dans la langue et le fuseau du lecteur, comme dans
        les messages qui le citent.
        """
        for episode in self:
            start = format_date(self.env, episode.start_datetime)
            episode.display_name = " — ".join(
                part for part in (episode.owner_id.display_name, start) if part
            )

    @api.model_create_multi
    def create(self, vals_list):
        """Canonicalize immutable ownership and monetary identity at creation."""
        for vals in vals_list:
            if vals.get("billed") or "invoice_line_id" in vals:
                raise UserError(
                    _(
                        "Un épisode est toujours créé non facturé et sans ligne "
                        "de facture ; seul _wms_mark_billed peut effectuer cette transition."
                    )
                )
            contract = (
                self.env["contract.contract"].browse(vals.get("contract_id")).exists()
            )
            if not contract:
                continue
            if vals.get("owner_id") != contract.partner_id.id:
                raise ValidationError(
                    _("Le client de l'épisode doit être celui du contrat.")
                )
            company = contract.company_id or self.env.company
            if vals.get("company_id") and vals["company_id"] != company.id:
                raise ValidationError(
                    _("La société de l'épisode doit être celle du contrat.")
                )
            if (
                vals.get("currency_id")
                and vals["currency_id"] != contract.currency_id.id
            ):
                raise ValidationError(
                    _("La devise de l'épisode doit être celle du contrat.")
                )
            vals["company_id"] = company.id
            vals["currency_id"] = contract.currency_id.id
        return super().create(vals_list)

    @api.constrains("billed", "state")
    def _check_billed_requires_billable(self):
        for episode in self:
            if episode.billed and episode.state != BILLABLE:
                raise ValidationError(
                    _(
                        "L'épisode %(episode)s ne peut pas être marqué "
                        "facturé dans l'état '%(state)s' : seul un "
                        "épisode facturable (>= 48 h) peut l'être.",
                        episode=episode.display_name,
                        state=episode.state,
                    )
                )

    def _check_immutable_identity_write(self, vals):
        identity_touched = _IMMUTABLE_IDENTITY_FIELDS & vals.keys()
        if identity_touched:
            raise UserError(
                _(
                    "L'identité contractuelle, la société et la devise d'un "
                    "épisode sont immuables : %(fields)s.",
                    fields=", ".join(sorted(identity_touched)),
                )
            )

    def _check_billing_release(self, vals):
        """À sens unique, sauf la libération d'un brouillon jamais
        comptabilisé, que l'on annule : la fin de mois refacture l'épisode."""
        moves = self.sudo().invoice_line_id.move_id
        if (
            vals != {"billed": False, "invoice_line_id": False}
            or not all(self.mapped("invoice_line_id"))
            or not all(move._wms_is_never_posted_draft() for move in moves)
        ):
            raise UserError(
                _(
                    "Un épisode facturé n'est rendu à la facturation que par "
                    "l'annulation d'une facture brouillon jamais comptabilisée."
                )
            )

    @api.model
    def _wms_release_billing(self, invoice_lines):
        """Rendre à la facturation les épisodes réglés par ces lignes d'un
        brouillon jamais comptabilisé (vérifié à l'écriture). L'épisode reste
        clos à la fin que sa facturation lui a donnée.

        sudo : qui annule la facture n'écrit pas forcément les épisodes."""
        episodes = self.sudo().search([("invoice_line_id", "in", invoice_lines.ids)])
        episodes.with_context(_wms_release_billing_token=_RELEASE_BILLING_TOKEN).write(
            {"billed": False, "invoice_line_id": False}
        )
        return episodes

    def _check_billing_transition_write(self, vals):
        transition_fields = {"billed", "invoice_line_id"} & vals.keys()
        if (
            transition_fields
            and self.env.context.get("_wms_release_billing_token")
            is _RELEASE_BILLING_TOKEN
        ):
            self._check_billing_release(vals)
            return
        if (
            transition_fields
            and self.env.context.get("_wms_mark_billed_token") is not _MARK_BILLED_TOKEN
        ):
            raise UserError(
                _(
                    "Le statut facturé et la ligne de facture ne peuvent être "
                    "posés que par le rapprochement interne de facturation."
                )
            )

        if "billed" in vals:
            already_billed = self.filtered("billed")
            if already_billed:
                raise UserError(_("Un épisode facturé ne peut jamais être dé-facturé."))
            if (
                vals["billed"]
                and not vals.get("invoice_line_id")
                and all(episode.state == BILLABLE for episode in self)
            ):
                raise UserError(
                    _("Un épisode ne peut être marqué facturé sans ligne de facture.")
                )
        if "invoice_line_id" in vals:
            linked = self.filtered(lambda e: e.billed or e.invoice_line_id)
            if linked:
                raise UserError(_("La ligne de facture d'un épisode est définitive."))
            if not vals.get("billed"):
                raise UserError(
                    _(
                        "La ligne de facture ne peut être liée que lors du passage à facturé."
                    )
                )

    def _check_closed_episode_write(self, vals):
        touched = _FROZEN_ONCE_CLOSED_FIELDS & vals.keys()
        if touched:
            locked = self.filtered(lambda e: e.billed or e.end_datetime)
            if locked:
                raise UserError(
                    _(
                        "L'épisode %(episode)s est déjà clos ou facturé : "
                        "%(fields)s ne peut plus être modifié. "
                        "L'historique fait foi.",
                        episode=", ".join(locked.mapped("display_name")),
                        fields=", ".join(sorted(touched)),
                    )
                )

    def write(self, vals):
        """Protect immutable identity, billing transitions, and closed evidence."""
        self._check_immutable_identity_write(vals)
        self._check_billing_transition_write(vals)
        self._check_closed_episode_write(vals)
        return super().write(vals)

    def unlink(self):
        if self.filtered("billed"):
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise UserError(_("Un épisode facturé ne peut pas être supprimé."))
        return super().unlink()

    # ── Classification pure (bornes 24 h/48 h) ──────────────────────────

    @api.model
    def _classify_state(self, duration_hours):
        """Convention de bornes explicite (Resolved Decisions) :
        < 24 h toléré, 24 h <= d < 48 h surveillé, >= 48 h facturable.
        Fonction pure, testée directement sur les quatre bornes exactes
        (23h59, 24h00, 47h59, 48h00) sans avoir besoin de relevés réels.
        """
        if duration_hours >= BILLABLE_HOURS:
            return BILLABLE
        if duration_hours >= WATCHED_HOURS:
            return WATCHED
        return TOLERATED

    # ── Métriques d'un épisode à partir de ses relevés ──────────────────

    @api.model
    def _sustained_overrun(self, records, end_datetime):
        """Le plus haut volume tenu 48 heures d'affilée (INV-038).

        Un relevé vaut pour l'heure qui le suit. Pour chaque relevé à t, la
        fenêtre réunit les relevés de [t, t + 48 h) et compte quand l'épisode
        dure jusqu'à t + 48 h (``end_datetime``, la fin retenue pour sa
        durée) ; le volume soutenu est le plus grand minimum de ces fenêtres.
        Un pic bref, même au dernier relevé du mois, n'est jamais tenu
        48 heures : il n'est jamais facturé. Un épisode qui n'a pas encore
        duré 48 heures donne son minimum.
        """
        readings = records.sorted("record_datetime")
        times = readings.mapped("record_datetime")
        counts = readings.mapped("overrun_count")
        window = timedelta(hours=BILLABLE_HOURS)
        held = [
            min(
                count
                for at, count in zip(times, counts)
                if window_start <= at < window_start + window
            )
            for window_start in times
            if window_start + window <= end_datetime
        ]
        return max(held) if held else min(counts)

    @api.model
    def _surplus_metrics(self, records):
        pallets = self.env["wms.pallet"]
        ratios = []
        for reading in records:
            pallets |= reading.overrun_pallet_ids
            if reading.overrun_count > 0:
                # Un relevé figé avant le plancher peut être négatif : il
                # compte pour zéro, sans être réécrit.
                ratios.append(
                    max(reading.surplus_declared_value, 0.0) / reading.overrun_count
                )
                continue
            _logger.warning(
                "wms_forfait_overrun: relevé %s (owner_id=%s, "
                "record_datetime=%s) appartient à un épisode en "
                "dépassement mais porte overrun_count<=0 — anomalie, "
                "exclu du calcul de surplus_avg_declared_value (TASK-057)",
                reading.id,
                reading.owner_id.id,
                reading.record_datetime,
            )
        average = sum(ratios) / len(ratios) if ratios else 0.0
        return pallets, average

    @api.model
    def _compute_episode_metrics(self, records, closing_datetime=None):
        """Compute immutable episode metrics from one contiguous run."""
        if not records:
            raise ValueError("_compute_episode_metrics requiert un recordset non vide")
        start_dt = records[0].record_datetime
        last_dt = records[-1].record_datetime
        end_for_duration = closing_datetime or last_dt
        duration_hours = (end_for_duration - start_dt).total_seconds() / 3600.0

        peak_overrun = max(records.mapped("overrun_count"))
        sustained_overrun = self._sustained_overrun(records, end_for_duration)
        state = self._classify_state(duration_hours)
        surplus_pallets, surplus_avg_declared_value = self._surplus_metrics(records)
        surplus_declared_value = sustained_overrun * surplus_avg_declared_value
        return {
            "start_datetime": start_dt,
            "end_datetime": closing_datetime or False,
            "duration_hours": duration_hours,
            "peak_overrun": peak_overrun,
            "sustained_overrun": sustained_overrun,
            "state": state,
            "surplus_pallet_ids": [(6, 0, surplus_pallets.ids)],
            "surplus_avg_declared_value": surplus_avg_declared_value,
            "surplus_declared_value": surplus_declared_value,
        }

    # ── Segmentation de la série en épisodes ────────────────────────────

    @api.model
    def _episode_scan_start(self, owner_id, contract_id, date_start, date_end):
        existing_open = self.search(
            [
                ("owner_id", "=", owner_id),
                ("contract_id", "=", contract_id),
                ("end_datetime", "=", False),
                ("billed", "=", False),
            ],
            limit=1,
            order="start_datetime asc",
        )
        scan_start = (
            min(existing_open.start_datetime, date_start)
            if existing_open
            else date_start
        )
        return min(scan_start, date_end)

    @api.model
    def _check_complete_series(self, occupancy, owner_id, contract_id, start, end):
        missing = occupancy._check_series_continuity(
            owner_id, start, end, contract_id=contract_id
        )
        if missing:
            raise OccupancyGapError(
                _(
                    "Trou dans la série d'Occupation du client entre "
                    "%(start)s et %(end)s : %(count)s heure(s) manquante(s), "
                    "la première étant %(first)s. La segmentation en "
                    "épisodes de dépassement ne peut pas se fier à "
                    "une série incomplète : combler le trou par le "
                    "rattrapage (wms.occupancy.record.action_backfill_"
                    "occupancy) avant de recalculer la facturation — jamais "
                    "un épisode silencieusement raccourci.",
                    start=start,
                    end=end,
                    count=len(missing),
                    first=missing[0],
                ),
                missing,
            )

    @api.model
    def _unfrozen_overrun_runs(self, series, owner_id, contract_id):
        frozen = self.search(
            [
                ("owner_id", "=", owner_id),
                ("contract_id", "=", contract_id),
                ("billed", "=", True),
            ]
        )
        frozen_until = max(frozen.mapped("end_datetime")) if frozen else None
        runs = []
        current_ids = []
        for reading in series:
            if frozen_until and reading.record_datetime <= frozen_until:
                current_ids = []
                continue
            if reading.is_over_threshold:
                current_ids.append(reading.id)
            elif current_ids:
                runs.append((current_ids, reading.record_datetime))
                current_ids = []
        if current_ids:
            runs.append((current_ids, None))
        return runs

    def _wms_upsert_episode_from_run(
        self, owner_id, contract_id, records, closing_datetime
    ):
        """Crée ou prolonge l'épisode correspondant à ce run.

        Un épisode encore ouvert (``end_datetime`` vide) et non facturé,
        déjà connu pour ce ``start_datetime``, est mis à jour en place —
        c'est ainsi qu'un épisode à cheval sur deux appels de synchro (par
        exemple deux mois consécutifs) reste le même enregistrement tant
        qu'il n'a pas été facturé ou naturellement refermé.
        """
        start_dt = records[0].record_datetime
        existing = self.search(
            [
                ("owner_id", "=", owner_id),
                ("contract_id", "=", contract_id),
                ("start_datetime", "=", start_dt),
            ],
            limit=1,
        )
        metrics = self._compute_episode_metrics(
            records, closing_datetime=closing_datetime
        )
        if existing:
            if existing.billed or existing.end_datetime:
                # Dernier filet : un épisode déjà clos/facturé ne devrait
                # jamais être retrouvé ici, puisque _sync_episodes exclut
                # ses relevés des runs futurs (frozen_until). On le laisse
                # simplement intact plutôt que de lever, pour rester
                # idempotent si cette méthode est rappelée par erreur sur
                # une plage déjà traitée.
                return existing
            metrics.pop("start_datetime", None)
            existing.write(metrics)
            return existing
        contract = self.env["contract.contract"].browse(contract_id)
        metrics.update(
            {
                "owner_id": owner_id,
                "contract_id": contract_id,
                "company_id": contract.company_id.id or self.env.company.id,
                "currency_id": contract.currency_id.id,
            }
        )
        return self.create(metrics)

    @api.model
    def _sync_episodes(self, owner_id, contract_id, date_start, date_end):
        """Segment a complete occupancy series into unfrozen overrun episodes."""
        occupancy = self.env["wms.occupancy.record"]
        scan_start = self._episode_scan_start(
            owner_id, contract_id, date_start, date_end
        )
        self._check_complete_series(
            occupancy, owner_id, contract_id, scan_start, date_end
        )
        series = occupancy._get_occupancy_series(
            owner_id, scan_start, date_end, contract_id=contract_id
        )
        if not series:
            return self.browse()
        episodes = self.browse()
        for record_ids, closing_datetime in self._unfrozen_overrun_runs(
            series, owner_id, contract_id
        ):
            run_records = occupancy.browse(record_ids)
            episodes |= self._wms_upsert_episode_from_run(
                owner_id, contract_id, run_records, closing_datetime
            )
        return episodes

    # ── Interface consommée par wms_3pl_billing (facturation mensuelle) ─

    @api.model
    def _get_monthly_billable_overrun(
        self, owner_id, contract_id, period_first_date, period_last_date
    ):
        """Return maximum monthly sustained volume and unbilled episodes.

        Décision du 11 octobre 2026 : un trou dans la série ne bloque plus la
        facture. Un mois dont la série est incomplète est facturé sans
        dépassement ni RISK-OVR et noté ouvert (``wms.overrun.deferral``). Les
        mois ouverts dont la série est devenue complète sont recalculés à
        chaque facture, sans rien écrire (:meth:`_wms_ideal_overrun`), et
        leur différence part sur la facture en cours.

        Un mois qui a déjà un report (refacturé après annulation) ne se
        facture que par ce recalcul : un seul chemin règle un mois reporté.

        Après un mois reporté, les épisodes enregistrés ne reflètent plus la
        série : le mois reprend au départ que la série seule désigne
        (:meth:`_wms_resume_start`), après avoir figé les épisodes ouverts
        plus anciens (:meth:`_wms_freeze_stale_episodes`).
        """
        self._wms_regularise_deferrals(owner_id, contract_id, period_first_date)
        Deferral = self.env["wms.overrun.deferral"]
        if Deferral.search_count(
            [("contract_id", "=", contract_id), ("date_start", "=", period_first_date)]
        ):
            return 0, self.browse()
        after_deferred_month = Deferral.search_count(
            [("contract_id", "=", contract_id), ("date_end", "<", period_first_date)]
        )
        try:
            if not after_deferred_month:
                result = self._billable_overrun_of_period(
                    owner_id, contract_id, period_first_date, period_last_date
                )
            else:
                sync_start = self._wms_resume_start(
                    owner_id, contract_id, period_first_date
                )
                self._wms_freeze_stale_episodes(owner_id, contract_id, sync_start)
                result = self._billable_overrun_of_period(
                    owner_id,
                    contract_id,
                    period_first_date,
                    period_last_date,
                    sync_start=sync_start,
                )
        except OccupancyGapError as gap:
            Deferral._wms_defer(
                owner_id, contract_id, period_first_date, period_last_date, gap.missing
            )
            return 0, self.browse()
        return result

    @api.model
    def _wms_period_bounds(self, contract_id, period_first_date, period_last_date):
        """Bornes datetime (UTC naïf) de la période, en jours métier de la
        société du contrat, celles de la facture qui la porte
        (``wms.billing.stock.basis._wms_period_bounds``) : un épisode qualifié
        le 1er à 00:00 heure locale est du mois qui commence, même si l'heure
        UTC est encore du mois d'avant."""
        company = (
            self.env["contract.contract"].browse(contract_id).company_id
            or self.env.company
        )
        return self.env["wms.billing.stock.basis"]._wms_period_bounds(
            period_first_date, period_last_date, company
        )

    @api.model
    def _billable_overrun_of_period(
        self, owner_id, contract_id, period_first_date, period_last_date, sync_start=None
    ):
        period_start_dt, period_end_dt = self._wms_period_bounds(
            contract_id, period_first_date, period_last_date
        )
        synced = self._sync_episodes(
            owner_id, contract_id, sync_start or period_start_dt, period_end_dt
        )

        known_unbilled_billable = self.search(
            [
                ("owner_id", "=", owner_id),
                ("contract_id", "=", contract_id),
                ("state", "=", BILLABLE),
                ("billed", "=", False),
                ("start_datetime", "<=", period_end_dt),
            ]
        )
        candidates = (synced | known_unbilled_billable).filtered(
            lambda e: (
                e.state == BILLABLE
                and not e.billed
                and period_start_dt
                <= e.start_datetime + timedelta(hours=BILLABLE_HOURS)
                <= period_end_dt
            )
        )
        if not candidates:
            return 0, self.browse()
        volume = max(candidates.mapped("sustained_overrun"))
        return volume, candidates

    # ── Mois ouverts : recalcul en lecture seule (11 octobre 2026) ───────

    @api.model
    def _wms_resume_start(self, owner_id, contract_id, period_first_date):
        """Début de l'épisode en cours à la première heure de la période, tel
        que la série seule le désigne, comme si chaque mois avait été facturé.

        Seul le dépassement en cours au changement de période relie deux
        périodes : un épisode facturé dans la période précédente y est figé,
        sa suite forme un nouvel épisode au début de celle-ci. Un dépassement
        qui finit la période précédente depuis au moins 49 relevés y a donc
        été facturé (48 heures atteintes avant sa fin) ; plus court, son
        épisode commence à son premier relevé et continue ici — même s'il se
        clôt dès la première heure de cette période : le relevé de clôture
        compte dans sa durée (:meth:`_compute_episode_metrics`).

        Tout ce qui relie donc la période à la précédente est la longueur L
        du dépassement qui finit celle-ci, lue en remontant heure par heure
        depuis sa dernière heure jusqu'au premier relevé sous le seuil (ou une
        heure hors du contrat) : 0 ou au moins 49, rien n'est en cours ; de 1 à
        48, l'épisode commence L heures avant — utile si la période s'ouvre en
        dépassement, ou si L vaut 48 (clos à la première heure, 48 heures).

        Une heure manquante peut être au-dessus ou au-dessous du seuil : L
        devient un ensemble de valeurs possibles. Le trou n'est levé
        (``OccupancyGapError``) que si ces valeurs donnent des départs
        différents ; sinon il ne change rien à la période. Des heures dues
        sans aucun relevé de la société avant la période ne sont pas
        attendues : l'enregistrement horaire n'existait pas encore. Lecture
        seule.
        """
        Occupancy = self.env["wms.occupancy.record"]
        start_dt, _end_dt = self._wms_period_bounds(
            contract_id, period_first_date, period_first_date
        )
        contract = self.env["contract.contract"].browse(contract_id)
        if not Occupancy.search_count(
            [
                ("company_id", "=", contract.company_id.id),
                ("record_datetime", "<", start_dt),
            ],
            limit=1,
        ):
            return start_dt
        readings = {
            reading.record_datetime: reading
            for reading in Occupancy._get_occupancy_series(
                owner_id,
                start_dt - timedelta(hours=BILLABLE_HOURS + 1),
                start_dt,
                contract_id=contract_id,
            )
        }
        lengths, missing = set(), []
        hour, running = start_dt - timedelta(hours=1), 0
        while True:
            if running > BILLABLE_HOURS:
                lengths.add(running)
                break
            reading = readings.get(hour)
            if not reading:
                if not Occupancy._check_series_continuity(
                    owner_id, hour, hour, contract_id=contract_id
                ):
                    lengths.add(running)  # hors du contrat : arrêt
                    break
                missing.append(hour)
                lengths.add(running)  # l'heure manquante sous le seuil
            elif not reading.is_over_threshold:
                lengths.add(running)
                break
            running += 1
            hour -= timedelta(hours=1)
        opening = readings.get(start_dt)
        opens_over = {opening.is_over_threshold} if opening else {True, False}

        def resume(length, over):
            if 0 < length <= BILLABLE_HOURS and (over or length == BILLABLE_HOURS):
                return start_dt - timedelta(hours=length)
            return start_dt

        starts = {resume(length, over) for length in lengths for over in opens_over}
        if len(starts) > 1:
            # Les heures manquantes (et la première de la période, si elle
            # manque) décident du départ : la période attend leur rattrapage.
            self._check_complete_series(
                Occupancy,
                owner_id,
                contract_id,
                missing[-1] if missing else start_dt,
                start_dt,
            )
            return start_dt
        return starts.pop()

    @api.model
    def _wms_freeze_stale_episodes(self, owner_id, contract_id, sync_start):
        """Figer les épisodes ouverts non facturés commencés avant la reprise.

        Mutation volontaire, sans effet sur l'argent : un tel épisode a été
        laissé ouvert par un mois dont la série était incomplète. La série
        désigne la reprise (:meth:`_wms_resume_start`) ; l'épisode réellement
        en cours y commence, jamais avant. Laissé ouvert, il ferait relire la
        série depuis lui, à travers le trou, et bloquerait un mois complet.
        Son dépassement, s'il en a un, est facturé par le recalcul du mois
        ouvert, qui ne lit pas les épisodes. Si la série, complète depuis son
        début, montre son relevé de clôture au plus tard à la reprise, il est
        clos à ce relevé avec les métriques de la facturation ordinaire
        (:meth:`_compute_episode_metrics`) : 24 relevés suivis d'un relevé
        sous le seuil font un épisode surveillé de 24 heures. Sinon il est
        figé à son dernier relevé connu, comme une facture le ferait (une
        heure au moins : la fin suit le début)."""
        stale = self.search(
            [
                ("owner_id", "=", owner_id),
                ("contract_id", "=", contract_id),
                ("end_datetime", "=", False),
                ("billed", "=", False),
                ("start_datetime", "<", sync_start),
            ]
        )
        for episode in stale:
            closed = self._wms_closed_run_metrics(
                owner_id, contract_id, episode.start_datetime, sync_start
            )
            if closed:
                closed.pop("start_datetime")
                episode.write(closed)
                continue
            episode.write(
                {
                    "end_datetime": episode.start_datetime
                    + timedelta(hours=max(episode.duration_hours, 1.0))
                }
            )

    @api.model
    def _wms_closed_run_metrics(self, owner_id, contract_id, start, until):
        """Métriques du dépassement commencé à ``start`` s'il se clôt, sans
        heure manquante, par un relevé sous le seuil au plus tard à
        ``until`` ; sinon ``None``. Lecture seule."""
        Occupancy = self.env["wms.occupancy.record"]
        run = Occupancy.browse()
        expected = start
        for reading in Occupancy._get_occupancy_series(
            owner_id, start, until, contract_id=contract_id
        ):
            if reading.record_datetime != expected:
                return None
            if not reading.is_over_threshold:
                if not run:
                    return None
                return self._compute_episode_metrics(
                    run, closing_datetime=reading.record_datetime
                )
            run |= reading
            expected += timedelta(hours=1)
        return None

    @api.model
    def _wms_ideal_overrun(self, owner_id, contract_id, period_first_date, period_last_date):
        """Ce que la période aurait dû facturer si la série avait toujours été
        complète : (volume, [(dépassement soutenu, valeur du surplus)] des
        épisodes facturables du mois). Même règle que la facturation
        ordinaire — un épisode se facture au mois de ses 48 heures, figé à
        la fin de ce mois — calculée sur les relevés seuls, sans lire ni
        écrire aucun épisode : rejouable, le résultat ne dépend que de la
        série. Lève ``OccupancyGapError`` tant que la série manque."""
        Occupancy = self.env["wms.occupancy.record"]
        start = self._wms_resume_start(owner_id, contract_id, period_first_date)
        period_start_dt, end_dt = self._wms_period_bounds(
            contract_id, period_first_date, period_last_date
        )
        self._check_complete_series(Occupancy, owner_id, contract_id, start, end_dt)
        series = Occupancy._get_occupancy_series(
            owner_id, start, end_dt, contract_id=contract_id
        )
        billed = []
        run = Occupancy.browse()

        def settle(closing):
            if not run:
                return
            metrics = self._compute_episode_metrics(run, closing_datetime=closing)
            qualified = run[0].record_datetime + timedelta(hours=BILLABLE_HOURS)
            if metrics["state"] == BILLABLE and period_start_dt <= qualified <= end_dt:
                billed.append(
                    (metrics["sustained_overrun"], metrics["surplus_declared_value"])
                )

        for reading in series:
            if reading.is_over_threshold:
                run |= reading
                continue
            settle(reading.record_datetime)
            run = Occupancy.browse()
        settle(None)
        volume = max((sustained for sustained, _value in billed), default=0)
        return volume, billed

    @api.model
    def _wms_regularise_deferrals(self, owner_id, contract_id, period_first_date):
        """Recalculer chaque mois ouvert dont la série est désormais complète.

        Chaque mois se résout seul : un trou plus ancien ne le bloque pas.
        Le résultat n'est que mémorisé pour la facture en cours ; le mois ne
        se clôt qu'avec la facture de fin de mois qui porte sa différence
        (:meth:`_wms_close_regularised_deferrals`). Le bouton OCA, qui calcule
        les quantités sans lignes reportées, le laisse donc ouvert."""
        month = period_first_date.replace(day=1)
        pending = self.env.cr.precommit.data.setdefault(_REGULARISED_KEY, {})
        computed = pending[(contract_id, month)] = {}
        # Les mois ouverts antérieurs, et le report du mois facturé lui-même,
        # quel que soit son état : refacturé, il ne paie que ce qui manque.
        deferrals = self.env["wms.overrun.deferral"].search(
            [
                ("contract_id", "=", contract_id),
                "|",
                "&",
                ("state", "=", "open"),
                ("date_end", "<", month),
                ("date_start", "=", period_first_date),
            ],
            order="date_start",
        )
        for deferral in deferrals:
            try:
                computed[deferral.id] = self._wms_ideal_overrun(
                    owner_id, contract_id, deferral.date_start, deferral.date_end
                )
            except OccupancyGapError as gap:
                deferral._wms_flag(gap.missing)

    @api.model
    def _get_regularised_overrun(self, owner_id, contract_id, period_first_date):
        """Les mois ouverts que la facture de cette période régularise :
        [(mois, volume dû, épisodes en mémoire, taux RISK-OVR du mois,
        dépassement et RISK-OVR déjà facturés par des factures non annulées,
        RISK-OVR due au mois)].
        Les épisodes sont des enregistrements en
        mémoire (jamais écrits) portant le dépassement soutenu et la valeur du
        surplus, ce que lit la couverture du risque.

        Calculé par la quantité du forfait ; un contrat terminé, qui n'a plus
        de quantité du mois, le calcule ici."""
        month = period_first_date.replace(day=1)
        pending = self.env.cr.precommit.data.get(_REGULARISED_KEY, {})
        if (contract_id, month) not in pending:
            self._wms_regularise_deferrals(owner_id, contract_id, period_first_date)
            pending = self.env.cr.precommit.data[_REGULARISED_KEY]
        result = []
        for deferral_id, (volume, billed) in pending[(contract_id, month)].items():
            deferral = self.env["wms.overrun.deferral"].browse(deferral_id)
            episodes = self.browse()
            for sustained, value in billed:
                episodes |= self.new(
                    {
                        "sustained_overrun": sustained,
                        "surplus_declared_value": value,
                        "currency_id": deferral.contract_id.currency_id.id,
                    }
                )
            result.append(
                (
                    deferral.date_start.replace(day=1),
                    volume,
                    episodes,
                    deferral.risk_coverage_rate,
                    deferral.billed_overrun,
                    deferral.billed_insurance,
                    deferral.risk_billable,
                )
            )
        return result

    @api.model
    def _wms_close_regularised_deferrals(self, contract_id, period_first_date, move):
        """Relier aux mois ouverts les lignes de la facture qui vient d'être
        créée qui les facturent, puis clore ceux qui n'ont plus rien à
        facturer. Les lignes reliées sont des preuves financières : la facture
        ne s'annule plus, et son annulation privilégiée rouvre le mois."""
        month = period_first_date.replace(day=1)
        data = self.env.cr.precommit.data
        Deferral = self.env["wms.overrun.deferral"]

        def overrun_lines(origin):
            return move.invoice_line_ids.filtered(
                lambda line: line.wms_origin_month == origin
                and (
                    line.wms_forfait_portion == "overrun"
                    or line.wms_billing_code == "RISK-OVR"
                )
            )

        for deferral_id, (volume, _billed) in data.get(_REGULARISED_KEY, {}).pop(
            (contract_id, month), {}
        ).items():
            deferral = Deferral.browse(deferral_id)
            origin = deferral.date_start.replace(day=1)
            deferral.invoice_line_ids |= overrun_lines(origin)
            tariff = self.env["wms.tariff.config"]._wms_in_force(
                [("contract_id", "=", contract_id), ("tariff_model", "=", "forfait")],
                origin,
            )
            insurance_due = data.get(_INSURANCE_DUE_KEY, {}).pop(
                (contract_id, origin), None
            )
            overrun_paid = volume * tariff.rate_overflow <= deferral.billed_overrun + 0.005
            # Le dépassement et sa couverture se règlent tous deux. Une
            # couverture due que rien n'a calculée (ligne RISK-OVR annulée
            # depuis) laisse le mois ouvert, signalé au responsable.
            insurance_paid = not deferral.risk_billable or (
                insurance_due is not None
                and insurance_due <= deferral.billed_insurance + 0.005
            )
            if overrun_paid and insurance_paid:
                deferral._wms_settle(volume, month)

    def _wms_mark_billed(self, invoice_line):
        """Geler et marquer facturés ces épisodes — INV-040.

        À appeler UNIQUEMENT après le succès réel de
        ``account.move.create()`` (voir contract_contract.py,
        ``_wms_link_overrun_episode_invoice_lines``, TASK-055's
        transaction-safety warning appliquée ici).

        Un épisode encore ouvert (``end_datetime`` vide) est figé à la
        datetime déduite de sa ``duration_hours`` déjà connue — c'est
        exactement le dernier relevé en dépassement pris en compte par le
        dernier ``_sync_episodes`` — sans nouvelle requête. Un dépassement
        qui se poursuit au-delà forme, à la prochaine synchro, un nouvel
        épisode (Assumptions : « sa poursuite le mois suivant constitue un
        nouvel épisode facturable »).
        """
        for episode in self:
            vals = {"billed": True, "invoice_line_id": invoice_line.id}
            if not episode.end_datetime:
                vals["end_datetime"] = episode.start_datetime + timedelta(
                    hours=episode.duration_hours
                )
            episode.with_context(_wms_mark_billed_token=_MARK_BILLED_TOKEN).write(vals)
