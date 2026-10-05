# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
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


class WmsOverrunEpisode(models.Model):
    _name = "wms.overrun.episode"
    _description = "Épisode de dépassement forfaitaire"
    _order = "start_datetime desc"

    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client",
        required=True,
        index=True,
        readonly=True,
    )
    contract_id = fields.Many2one(
        comodel_name="contract.contract",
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
    peak_overrun = fields.Integer(
        string="Pic de dépassement",
        readonly=True,
        help="Nombre maximal de palettes en dépassement observé pendant "
        "l'épisode. Ce pic ne sert jamais de base à la facturation : "
        "c'est le dépassement soutenu qui la porte.",
    )
    sustained_overrun = fields.Integer(
        string="Dépassement soutenu",
        readonly=True,
        help="Volume de dépassement réellement facturable : le minimum observé "
        "une fois les 48 heures atteintes, ou sur tout l'épisode s'il n'a "
        "pas encore duré 48 heures.",
    )
    state = fields.Selection(
        selection=OVERRUN_STATES,
        string="Statut",
        required=True,
        readonly=True,
        index=True,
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
        "wms_3pl_billing).",
    )
    invoice_line_id = fields.Many2one(
        comodel_name="account.move.line",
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
        help="Moyenne, sur les relevés de l'épisode, de "
        "record.surplus_declared_value / record.overrun_count.",
    )
    surplus_declared_value = fields.Monetary(
        string="Valeur déclarée du surplus",
        currency_field="currency_id",
        readonly=True,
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

    def _check_billing_transition_write(self, vals):
        transition_fields = {"billed", "invoice_line_id"} & vals.keys()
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
    def _sustained_overrun(self, records, start_datetime):
        candidates = records.filtered(
            lambda reading: (
                (reading.record_datetime - start_datetime).total_seconds() / 3600.0
                >= BILLABLE_HOURS
            )
        )
        return min((candidates or records).mapped("overrun_count"))

    @api.model
    def _surplus_metrics(self, records):
        pallets = self.env["wms.pallet"]
        ratios = []
        for reading in records:
            pallets |= reading.overrun_pallet_ids
            if reading.overrun_count > 0:
                ratios.append(reading.surplus_declared_value / reading.overrun_count)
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
        sustained_overrun = self._sustained_overrun(records, start_dt)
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
            raise UserError(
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
                )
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
        """Return maximum monthly sustained volume and unbilled episodes."""
        period_start_dt = fields.Datetime.from_string(
            fields.Date.to_string(period_first_date) + " 00:00:00"
        )
        period_end_dt = fields.Datetime.from_string(
            fields.Date.to_string(period_last_date) + " 23:59:59"
        )
        synced = self._sync_episodes(
            owner_id, contract_id, period_start_dt, period_end_dt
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
