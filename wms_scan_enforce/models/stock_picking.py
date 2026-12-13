# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le contrôle au chargement et les deux points de scan.

Ce module garantissait le scan ; il ne comparait rien. Un `LOT-001` pouvait
partir à la place du `LOT-002` demandé, dûment scanné, et l'écart ne se
découvrait que chez le client. TASK-083 ajoute la comparaison des six
dimensions entre la demande de sortie (TASK-082) et le chargement.

────────────────────────────────────────────────────────────────────────
La référence, et le périmètre de la comparaison
────────────────────────────────────────────────────────────────────────
La référence est la ``wms.outbound.request``, jamais le picking : le picking
*est* la préparation, se comparer à soi-même ne détecte rien. Ses lignes
sont serveur-managées (TASK-082) précisément pour rester opposables.

La comparaison ne porte que sur le picking que la demande a engendré
(``request.picking_id``). Un reliquat porte le même lien — c'est voulu,
INV-129 — mais ne contient qu'une partie des lignes : le comparer à la
demande entière signalerait comme manquant tout ce que le premier
chargement a déjà emporté, et immobiliserait un camion pour une préparation
conforme. Un picking sans demande garde exactement son comportement d'avant
(scan obligatoire, aucune comparaison) : il n'y a rien à quoi se comparer.

────────────────────────────────────────────────────────────────────────
Les six dimensions et leurs sources
────────────────────────────────────────────────────────────────────────
Le contrôle aligne « Article / Quantité / Lot / DLC / Cartons /
Palettes ». Dans ce dépôt la quantité demandée *est* un nombre de cartons,
si bien que « Quantité » et « Cartons » ne peuvent pas être deux fois
la même soustraction. Les deux lectures retenues sont donc :

* ``quantity`` — demandé contre chargé : ``line.quantity`` contre la
  quantité que le mouvement a réellement faite.
* ``carton``  — chargé contre tracé : tout carton chargé doit sortir d'une
  palette identifiée. Une sortie de 10 cartons dont aucun colis-palette
  n'est cité est une sortie sans traçabilité, invisible à la lecture
  « quantité », et c'est le défaut que la traçabilité palette interdit.

* ``product`` — ``line.product_id`` contre ``move.product_id``, plus tout
  mouvement du picking qu'aucune ligne de la demande ne réclame.
* ``lot``     — ``line.lot_id`` (le lot nommé par le client) contre les lots
  des lignes de mouvement.
* ``expiry``  — ``line.expiry_date`` contre la DLC lue sur ``wms.pallet.lot``
  via ``wms_reports._wms_lot_expiry`` — jamais
  ``stock.lot.expiration_date``, qui peut être vide ou divergent de la
  palette réellement stockée.
* ``pallet``  — la palette nommée par le client (``line.pallet_ref``)
  lorsqu'il en nomme une, sinon le *nombre* de palettes proposées contre le
  nombre de palettes chargées. Le nombre et non l'identité : la réservation
  orientée par TASK-081 rechoisit légitimement une autre palette du même
  client, et bloquer là-dessus serait le blocage mal calibré que le
  planner_rationale redoute.

La propriété se lit sur ``wms.pallet.owner_id`` et jamais sur la
consignation native ``stock.quant.owner_id``, que ce dépôt ne renseigne pas.
"""

import logging

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tools.misc import format_date, format_datetime

from odoo.addons.wms_outbound_request.models.security import (
    with_code_defaults,
    without_defaults,
)

from .wms_loading_discrepancy import _DECISION_FIELDS, ACCEPT_GROUP, DIMENSIONS
from .wms_alternative_pallet_proposal import (
    alternative_reservation_purpose,
    with_alternative_reservation_guard,
)

_logger = logging.getLogger(__name__)

_BARCODE_FINISH_KEY = "_wms_alternative_barcode_finish"
_BARCODE_FINISH_CAPABILITY = object()
_OWNER_FINISH_KEY = "_wms_alternative_owner_finish"
_OWNER_FINISH_CAPABILITY = object()
_MANUAL_SPLIT_KEEP_KEY = "_wms_alternative_manual_split_keep"
_MANUAL_SPLIT_KEEP_CAPABILITY = object()
_MANUAL_SPLIT_LINE_IDS_KEY = "_wms_alternative_manual_split_line_ids"


def has_alternative_barcode_finish_guard(records):
    return records.env.context.get(_BARCODE_FINISH_KEY) is _BARCODE_FINISH_CAPABILITY


def with_alternative_barcode_finish_guard(records):
    return records.with_context(**{_BARCODE_FINISH_KEY: _BARCODE_FINISH_CAPABILITY})


def has_alternative_owner_finish_guard(records):
    return records.env.context.get(_OWNER_FINISH_KEY) is _OWNER_FINISH_CAPABILITY


def with_alternative_owner_finish_guard(records):
    return records.with_context(**{_OWNER_FINISH_KEY: _OWNER_FINISH_CAPABILITY})


_DIMENSION_LABELS = dict(DIMENSIONS)

# Capacité privée, non sérialisable : un contexte RPC ne peut pas forger
# l'identité de cet objet, et donc pas effacer la trace du premier scan.
_FIRST_SCAN_GUARD = object()
_FIRST_SCAN_GUARD_KEY = "_wms_scan_enforce_first_scan_guard"


def has_first_scan_guard(records):
    return records.env.context.get(_FIRST_SCAN_GUARD_KEY) is _FIRST_SCAN_GUARD


def with_first_scan_guard(records):
    return records.with_context(**{_FIRST_SCAN_GUARD_KEY: _FIRST_SCAN_GUARD})


# A backorder moves the lines of its moves, under approval too: same capacity.
_SWAP_LOCK_BYPASS = object()
_SWAP_LOCK_BYPASS_KEY = "_wms_scan_enforce_swap_lock_bypass"


def with_swap_lock_bypass(records):
    return records.with_context(**{_SWAP_LOCK_BYPASS_KEY: _SWAP_LOCK_BYPASS})


# La déclaration « Scanner indisponible » : même capacité privée, posée par
# ``_wms_declare_scanner_unavailable`` seul.
_SCANNER_UNAVAILABLE_GUARD = object()
_SCANNER_UNAVAILABLE_GUARD_KEY = "_wms_scan_enforce_scanner_unavailable_guard"
_SCANNER_UNAVAILABLE_FIELDS = frozenset(
    (
        "wms_scanner_unavailable_reason",
        "wms_scanner_unavailable_user_id",
        "wms_scanner_unavailable_datetime",
    )
)


# Le message du fil qui la trace : créé sous ce jeton seul, jamais modifié.
SCANNER_UNAVAILABLE_MESSAGE_TOKEN = object()
SCANNER_UNAVAILABLE_MESSAGE_KEY = "_wms_scan_enforce_scanner_unavailable_message"


# The exit control (its "Controlled" button) and its scanners (the scan): same private capacity.
_EXIT_CONTROL_GUARD = object()
_EXIT_CONTROL_GUARD_KEY = "_wms_scan_enforce_exit_control_guard"
_EXIT_CONTROL_FIELDS = frozenset(
    ("wms_exit_controller_id", "wms_exit_control_datetime", "wms_exit_scanner_ids")
)
# Exits being validated, their control judged before core writes their lines.
_EXIT_CONTROL_CHECKED_KEY = object()


def has_exit_control_guard(records):
    return records.env.context.get(_EXIT_CONTROL_GUARD_KEY) is _EXIT_CONTROL_GUARD


def has_scanner_unavailable_guard(records):
    return (
        records.env.context.get(_SCANNER_UNAVAILABLE_GUARD_KEY)
        is _SCANNER_UNAVAILABLE_GUARD
    )


# Par bon en cours de validation, le dernier colis qui existait quand elle a
# commencé. Gardé dans le cache du curseur, sous une clé privée : ni un
# contexte, que l'appelant RPC écrit, ni l'action rendue au client (un contexte
# y est recopié, et sérialisé), ne le portent.
_PACKAGE_SNAPSHOT_KEY = object()
_ISSUE_BACKORDER_SNAPSHOT_KEY = object()
_ISSUE_BACKORDER_REASSIGN_KEY = "_wms_issue_backorder_reassign"
_ISSUE_BACKORDER_REASSIGN = object()


def with_issue_backorder_reassign(records):
    return records.with_context(**{
        _ISSUE_BACKORDER_REASSIGN_KEY: _ISSUE_BACKORDER_REASSIGN,
    })


class StockPicking(models.Model):
    _inherit = "stock.picking"

    wms_resume_available = fields.Boolean(
        string="Delivery has a pallet action to resume",
        compute="_compute_wms_resume_available",
        search="_search_wms_resume_available",
    )
    wms_resume_actions = fields.Json(
        string="Pallet issue actions", compute="_compute_wms_resume_actions"
    )

    def _compute_wms_resume_available(self):
        for picking in self:
            picking.wms_resume_available = bool(picking._wms_resume_actions())

    def _search_wms_resume_available(self, operator, value):
        if operator != "in" or set(value) != {True}:
            return NotImplemented
        candidates = self.search([
            ("user_id", "=", self.env.user.id),
            ("company_id", "in", self.env.companies.ids),
            ("picking_type_code", "=", "outgoing"),
            ("state", "in", ("confirmed", "assigned", "waiting")),
        ])
        return [("id", "in", candidates.filtered(
            lambda picking: picking._wms_resume_actions()
        ).ids)]

    def _wms_resume_actions(self):
        """Find each physical action from the live report chain."""
        self.ensure_one()
        if (
            self.state in ("done", "cancel")
            or self.picking_type_code != "outgoing"
            or self.user_id != self.env.user
            or self.company_id not in self.env.companies
        ):
            return []
        reports_model = self.env["wms.pallet.issue.report"]
        reports = reports_model.search([
            ("picking_id", "in", (self | self._wms_backorder_parents()).ids),
        ])
        current = reports.filtered(
            lambda report: any(
                report._wms_move_is_current(self, move) for move in self.move_ids
            )
        )
        actions = []
        for report in current.sorted("reported_at", reverse=True):
            if (
                report.physical_move_declaration == "needs_return"
                and not report.return_proved_at
                and report.picking_id.state not in ("done", "cancel")
                and report.picking_id.user_id == self.env.user
                and report.original_location_id.barcode
            ):
                actions.append(("return", report, report.planned_package_id))
        for root in current.root_package_id:
            active, approval, pending = reports_model._wms_active_chain(self, root)
            if pending or reports_model._wms_outstanding_chain_returns(self, root):
                continue
            root_reports = current.filtered(lambda report: report.root_package_id == root)
            for report in root_reports.sorted("reported_at", reverse=True):
                move = self.move_ids.filtered(
                    lambda candidate: report._wms_move_is_current(self, candidate)
                )[:1]
                if not move or report._wms_remaining_root_qty(self, move) <= 0:
                    continue
                approved, decision, allowed = reports_model._wms_approved_for_scan(
                    self, move, active
                )
                if (
                    allowed
                    and approved
                    and decision
                    and approved == approval
                    and approved.root_package_id == root
                    and decision.decision == "replacement_approved"
                    and not reports_model._wms_blocks_package(self, active)
                ):
                    try:
                        approved._wms_validate_candidate(
                            active, picking=self, move=move
                        )
                    except UserError:
                        continue
                    if approved._wms_candidate_physical_matches(self, decision):
                        actions.append(("pick", report, active))
                        break
                if (
                    active == root
                    and not approval
                    and not allowed
                    and not reports_model._wms_blocks_package(self, active)
                ):
                    actions.append(("pick", report, active))
                    break
        return actions

    def _compute_wms_resume_actions(self):
        for picking in self:
            picking.wms_resume_actions = [{
                "kind": kind,
                "report_id": report.id,
                "label": (
                    self.env._(
                        "Return %(pallet)s to %(location)s",
                        pallet=package.name,
                        location=report.original_location_id.display_name,
                    ) if kind == "return" else self.env._(
                        "Pick %(pallet)s", pallet=package.name
                    )
                ),
            } for kind, report, package in picking._wms_resume_actions()]

    def action_wms_resume(self):
        self.ensure_one()
        self.check_access("read")
        report_id = self.env.context.get("wms_resume_report_id")
        kind = self.env.context.get("wms_resume_kind")
        action = next((candidate for candidate in self._wms_resume_actions()
                       if candidate[0] == kind and candidate[1].id == report_id), None)
        if not action:
            raise UserError(self.env._("This delivery has no pallet action to resume."))
        if action[0] == "return":
            return action[1].action_wms_open_return_proof()
        return self.action_barcode_scan()

    def action_wms_resume_card(self):
        """The card itself never skips a due return or guesses among actions."""
        self.ensure_one()
        self.check_access("read")
        actions = self._wms_resume_actions()
        if not actions:
            raise UserError(self.env._("This delivery has no pallet action to resume."))
        if len(actions) > 1:
            raise UserError(self.env._("Choose one of the pallet actions on this delivery."))
        kind, report, _package = actions[0]
        return self.with_context(
            wms_resume_kind=kind, wms_resume_report_id=report.id
        ).action_wms_resume()

    wms_pallet_issue_report_ids = fields.One2many(
        "wms.pallet.issue.report", "picking_id",
        string="Pallet issue reports", readonly=True,
    )

    wms_alternative_proposal_ids = fields.One2many(
        "wms.alternative.pallet.proposal", "picking_id",
        string="Alternative Pallet Proposals", readonly=True,
    )
    # Non-stored flag mirroring action_wms_alternative_proposals' domain: a
    # backorder keeps the approved alternative through move_id.picking_id, not
    # through the proposal's original picking_id (the One2many inverse above).
    wms_alternative_proposals_available = fields.Boolean(
        string="Alternative Pallet Proposals Available",
        compute="_compute_wms_alternative_proposals_available",
    )
    wms_alternative_plan_bound = fields.Boolean(
        string="Pallet Plan Sealed", readonly=True, copy=False,
    )
    wms_alternative_return_proof_snapshot = fields.Json(
        string="Completed Delivery Return Evidence", readonly=True, copy=False,
    )

    def _compute_wms_alternative_proposals_available(self):
        # Same relationship criterion as action_wms_alternative_proposals:
        # proposals on this picking OR on a move now attached to it. sudo()
        # reads only existence (a count), never exposes proposal data, and
        # keeps the flag independent of the reader's own record rules.
        proposals = self.env["wms.alternative.pallet.proposal"].sudo()
        for picking in self:
            picking.wms_alternative_proposals_available = bool(
                proposals.search_count([
                    "|", ("picking_id", "=", picking.id),
                    ("move_id.picking_id", "=", picking.id),
                ]) or picking.sudo()._wms_alternative_return_proposals()
            )

    def _wms_alternative_plan_sealed(self):
        self.ensure_one()
        # A sealed plan keeps its proof obligations after the 3PL policy is off.
        return bool(
            self.wms_alternative_plan_bound
            or any(
                move.wms_alternative_plan_snapshot
                or move.wms_alternative_return_origin_move_id
                for move in self.move_ids
            )
        )

    def _wms_has_alternative_plan(self):
        self.ensure_one()
        return bool(
            self._wms_alternative_plan_sealed()
            or self.picking_type_code == "outgoing"
            and self.company_id.wms_3pl
            and self.picking_type_id.wms_alternative_approval
            and any(
                move._wms_current_alternative_plan() for move in self.move_ids
            )
        )

    def _wms_active_alternative_proposals(self):
        model = self.env["wms.alternative.pallet.proposal"].sudo()
        direct = model.search([
            "|",
            ("picking_id", "in", self.ids),
            ("move_id.picking_id", "in", self.ids),
            ("state", "in", ("pending", "approved")),
        ])
        inherited = model
        for picking in self:
            inherited |= picking.sudo()._wms_alternative_return_proposals().filtered(
                lambda proposal: proposal.state in ("pending", "approved")
            )
        return direct | inherited

    @api.constrains("batch_id")
    def _check_alternative_proposal_without_batch(self):
        if self.filtered("batch_id")._wms_active_alternative_proposals():
            raise AccessError(_(
                "A transfer with a pending or approved alternative cannot join a batch."
            ))

    def action_wms_pallet_issue_reports(self):
        self.ensure_one()
        self.check_access("read")
        return {
            "type": "ir.actions.act_window",
            "name": _("Pallet issue reports"),
            "res_model": "wms.pallet.issue.report",
            "view_mode": "list,form",
            "domain": [("picking_id", "=", self.id)],
            "context": {"create": False},
        }

    def action_wms_alternative_proposals(self):
        self.ensure_one()
        self.check_access("read")
        inherited = self._wms_alternative_return_proposals()
        return {
            "type": "ir.actions.act_window",
            "name": _("Alternative Pallet Proposals"),
            "res_model": "wms.alternative.pallet.proposal",
            "view_mode": "list,form",
            "domain": ["|", "|", ("picking_id", "=", self.id),
                       ("move_id.picking_id", "=", self.id),
                       ("id", "in", inherited.ids)],
            "context": {"wms_alternative_return_picking_id": self.id},
        }

    wms_loading_discrepancy_ids = fields.One2many(
        comodel_name="wms.loading.discrepancy",
        inverse_name="picking_id",
        string="Écarts de chargement",
        readonly=True,
    )
    wms_open_discrepancy_count = fields.Integer(
        string="Écarts à traiter",
        compute="_compute_wms_discrepancy_counts",
    )
    wms_accepted_discrepancy_count = fields.Integer(
        string="Écarts acceptés",
        compute="_compute_wms_discrepancy_counts",
    )
    # Le premier scan d'une ligne, gardé même si la ligne disparaît ensuite :
    # c'est lui qui ferme la modification urgente de la demande.
    wms_first_scan_datetime = fields.Datetime(
        string="Premier scan", readonly=True, copy=False
    )
    # Les palettes prises au scan à la place de la palette réservée.
    wms_pallet_swap_line_ids = fields.Many2many(
        comodel_name="stock.move.line",
        string="Pallet Changes",
        compute="_compute_wms_pallet_swap_line_ids",
    )
    # « Scanner indisponible » (décision de Rachid du 6 novembre 2026) : posé
    # par l'assistant seul, jamais effacé ni remplacé, jamais recopié.
    wms_type_scan_required = fields.Boolean(
        related="picking_type_id.wms_scan_required", string="Scan Required"
    )
    wms_scanner_unavailable_reason = fields.Text(
        string="Scanner Unavailable Reason", readonly=True, copy=False
    )
    wms_scanner_unavailable_user_id = fields.Many2one(
        comodel_name="res.users",
        string="Scanner Unavailable Declared By",
        readonly=True,
        copy=False,
        # Supprimer le déclarant effacerait la déclaration sans la garde.
        ondelete="restrict",
    )
    wms_scanner_unavailable_datetime = fields.Datetime(
        string="Scanner Unavailable Declared On", readonly=True, copy=False
    )
    # Exit control (step 4). Every scanner of an option-on exit, never removed.
    wms_exit_scanner_ids = fields.Many2many(
        comodel_name="res.users", relation="stock_picking_wms_exit_scanner_rel",
        string="Scanned By", readonly=True, copy=False,
    )
    wms_exit_controller_id = fields.Many2one(
        comodel_name="res.users", string="Controlled By", readonly=True, copy=False,
        ondelete="restrict",
    )
    wms_exit_control_datetime = fields.Datetime(string="Controlled On", readonly=True, copy=False)
    wms_exit_control_state = fields.Selection(
        selection=[
            ("preparing", "In Preparation"),
            ("prepared", "Prepared"),
            ("controlled", "Controlled"),
        ],
        string="Exit Control",
        compute="_compute_wms_exit_control_state",
        search="_search_wms_exit_control_state",
    )

    # ------------------------------------------------------------------
    # La trace du premier scan : posée par le scan seul
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        if not has_first_scan_guard(self) and any(
            "wms_first_scan_datetime" in vals for vals in vals_list
        ):
            raise AccessError(_("The first scan of a delivery is set by the scan."))
        # Before the insert: a caller catching the refusal keeps no row.
        if not has_exit_control_guard(self) and any(
            name in vals or "default_" + name in self.env.context
            for vals in vals_list for name in _EXIT_CONTROL_FIELDS
        ):
            raise AccessError(self._wms_exit_control_forged_error())
        for vals in vals_list:
            if vals.get("wms_alternative_plan_bound"):
                raise AccessError(_("The planned pallet audit is server-managed."))
            vals["wms_alternative_plan_bound"] = False
            if (
                "wms_alternative_return_proof_snapshot" in vals
                or "default_wms_alternative_return_proof_snapshot" in self.env.context
            ):
                raise AccessError(_("Completed delivery return evidence is server-managed."))
            vals["wms_alternative_return_proof_snapshot"] = False
        # Jugé sur les bons créés, pas sur les valeurs passées : une valeur par
        # défaut (contexte ``default_*``, ``ir.default``) s'ajoute plus bas.
        pickings = super().create(vals_list)
        if not has_scanner_unavailable_guard(self) and any(
            picking[name] for picking in pickings for name in _SCANNER_UNAVAILABLE_FIELDS
        ):
            raise AccessError(
                self.env._("Scanner unavailability is declared by its wizard only.")
            )
        return pickings

    def _wms_exit_control_forged_error(self):
        return self.env._("An exit is controlled by its \"Controlled\" button only.")

    def write(self, vals):
        if "wms_alternative_return_proof_snapshot" in vals and (
            alternative_reservation_purpose(self) != "finish"
            or any(picking.wms_alternative_return_proof_snapshot for picking in self)
        ):
            raise AccessError(_("Completed delivery return evidence is server-managed."))
        if "wms_alternative_plan_bound" in vals and not (
            vals["wms_alternative_plan_bound"] is True
            and alternative_reservation_purpose(self) == "assign"
        ):
            raise AccessError(_("The planned pallet audit is server-managed."))
        if "batch_id" in vals and vals["batch_id"] and any(
            picking.batch_id.id != vals["batch_id"]
            for picking in self
        ) and self._wms_active_alternative_proposals():
            raise AccessError(_(
                "A transfer with a pending or approved alternative cannot join a batch."
            ))
        strategy_fields = {"wms_picking_strategy", "wms_picking_strategy_pallet_id"}
        if strategy_fields & vals.keys() and self.sudo().wms_alternative_proposal_ids:
            raise AccessError(_(
                "The pallet strategy cannot change after an alternative proposal."
            ))
        if {"picking_type_id", "company_id"} & vals.keys() and any(
            picking._wms_has_alternative_plan()
            for picking in self
        ):
            raise AccessError(_(
                "A transfer with a planned pallet cannot change operation type or company."
            ))
        if "wms_first_scan_datetime" in vals and not has_first_scan_guard(self):
            raise AccessError(_("The first scan of a delivery is set by the scan."))
        if _SCANNER_UNAVAILABLE_FIELDS & vals.keys() and not (
            has_scanner_unavailable_guard(self)
        ):
            raise AccessError(
                self.env._("Scanner unavailability is declared by its wizard only.")
            )
        if _EXIT_CONTROL_FIELDS & vals.keys() and not has_exit_control_guard(self):
            raise AccessError(self._wms_exit_control_forged_error())
        if not vals.get("picking_type_id"):
            return super().write(vals)
        self._wms_check_type_keeps_scan(vals["picking_type_id"])
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_sealed_alternative_plan(self):
        if any(picking._wms_has_alternative_plan() for picking in self):
            raise AccessError(_("A transfer with a planned pallet cannot be deleted."))

    # Le refus de scan ne paraît qu'à « Valider », après les approbations
    # (constat du 7 novembre 2026) : la déclaration reste possible pendant et
    # après la validation à étages. Ses trois champs seuls, posés par
    # l'assistant seul (``write`` ci-dessus).
    @api.model
    def _get_under_validation_exceptions(self):
        return list(
            set(super()._get_under_validation_exceptions())
            | _SCANNER_UNAVAILABLE_FIELDS
            | _EXIT_CONTROL_FIELDS
        )

    @api.model
    def _get_after_validation_exceptions(self):
        return list(
            set(super()._get_after_validation_exceptions())
            | _SCANNER_UNAVAILABLE_FIELDS
            | _EXIT_CONTROL_FIELDS
        )

    def _wms_check_type_keeps_scan(self, picking_type_id):
        """Un bon dont le type exige le scan ne passe pas sur un type qui ne
        l'exige pas, sauf par un responsable du stock ou sous sudo.

        Odoo laisse changer le type d'un bon jusqu'à sa validation : passé sur
        un type non armé, un rangement ou une sortie se validerait sans scan.
        Le responsable, qui peut déjà décocher « Scan bloquant » sur le type,
        garde ce geste (décision du 18 octobre 2026).

        Dans l'autre sens, armer une sortie reste libre : une marque prise hors
        de la règle armée n'y vaut pas un scan à la validation
        (``mark_counts_on``, tâche 462).
        """
        if self.env.su or self.env.user.has_group("stock.group_stock_manager"):
            return
        new_type = self.env["stock.picking.type"].browse(picking_type_id)
        if new_type.wms_scan_required:
            return
        # Hors société logistique 3PL, le scan ne bloque pas : rien à garder.
        armed = self.filtered(
            lambda picking: picking.picking_type_id.wms_scan_required
            and picking.company_id.wms_3pl
        )
        if armed:
            raise AccessError(
                self.env._(
                    "Only a stock manager can move %(pickings)s to an operation type "
                    "that does not require the scan.",
                    pickings=", ".join(armed.mapped("name")),
                )
            )

    # ------------------------------------------------------------------
    # « Scanner indisponible »
    # ------------------------------------------------------------------
    def action_wms_scanner_unavailable(self):
        """Ouvrir l'assistant de déclaration sur ce bon."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Scanner Unavailable"),
            "res_model": "wms.scanner.unavailable.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_picking_id": self.id},
        }

    def _wms_declare_scanner_unavailable(self, reason):
        """Poser la déclaration : motif, auteur, heure, et le message du fil.

        Seulement sur un bon armé d'une société 3PL, ni fait ni annulé, et une
        seule fois : la déclaration ne se remplace pas. Jamais sur une sortie :
        son scan reste exigé (``_wms_check_scan_points`` ne lit pas la
        déclaration), et seul un responsable du stock force une ligne non
        scannée (décision du 4 novembre 2026)."""
        self.ensure_one()
        reason = (reason or "").strip()
        if not reason:
            raise UserError(
                self.env._("Give the reason why the scanner is unavailable.")
            )
        if (
            self.state in ("done", "cancel")
            or not self.picking_type_id.wms_scan_required
            or not self.company_id.wms_3pl
        ):
            raise UserError(
                self.env._(
                    "%(picking)s does not require the scan: there is nothing to "
                    "declare.",
                    picking=self.name,
                )
            )
        if self.picking_type_code == "outgoing":
            raise UserError(
                self.env._(
                    "%(picking)s is an outgoing transfer: the exit scan stays "
                    "required, so the scanner cannot be declared unavailable "
                    "here. A stock manager can force the unscanned lines.",
                    picking=self.name,
                )
            )
        if self.wms_scanner_unavailable_datetime:
            raise UserError(
                self.env._(
                    "The scanner was already declared unavailable on %(picking)s "
                    "by %(user)s.",
                    picking=self.name,
                    user=self.wms_scanner_unavailable_user_id.name,
                )
            )
        now = fields.Datetime.now()
        self.with_context(
            **{_SCANNER_UNAVAILABLE_GUARD_KEY: _SCANNER_UNAVAILABLE_GUARD}
        ).write(
            {
                "wms_scanner_unavailable_reason": reason,
                "wms_scanner_unavailable_user_id": self.env.user.id,
                "wms_scanner_unavailable_datetime": now,
            }
        )
        # Un corps en texte est échappé par ``message_post``. Le sous-type rend
        # le message intouchable (``mail_message.py``), posé ici seulement.
        self.with_context(
            **{SCANNER_UNAVAILABLE_MESSAGE_KEY: SCANNER_UNAVAILABLE_MESSAGE_TOKEN}
        ).message_post(
            subtype_xmlid="wms_scan_enforce.mt_scanner_unavailable",
            body=self.env._(
                "Scanner unavailable, declared by %(user)s on %(when)s. Lines typed "
                "by hand count as scanned. Reason: %(reason)s",
                user=self.env.user.name,
                when=format_datetime(self.env, now),
                reason=reason,
            )
        )

    @api.depends("move_line_ids.wms_swap_reason")
    def _compute_wms_pallet_swap_line_ids(self):
        for picking in self:
            picking.wms_pallet_swap_line_ids = picking.move_line_ids.filtered(
                "wms_swap_reason"
            )

    def _compute_wms_discrepancy_counts(self):
        for picking in self:
            gaps = picking.wms_loading_discrepancy_ids
            picking.wms_open_discrepancy_count = len(
                gaps.filtered(lambda gap: gap.state == "open")
            )
            picking.wms_accepted_discrepancy_count = len(
                gaps.filtered(lambda gap: gap.state == "accepted")
            )

    # ------------------------------------------------------------------
    # L'écran de scan s'ouvre sur un bon
    # ------------------------------------------------------------------
    def action_barcode_scan(self, option_group=False):
        """L'icône du bandeau de la liste des opérations (stock_barcodes,
        kanban_renderer.esm.js, ``openBarcodeScanner``) appelle cette méthode
        sans bon : OCA ouvre alors un écran rattaché à rien, où aucun mouvement
        ne se trouve. Dans une société 3PL, l'opérateur est renvoyé à une
        opération de la liste (recette MKZ du 29 octobre 2026)."""
        if not self and self.env.company.wms_3pl:
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "message": self.env._("Open an operation from the list to scan it."),
                    "type": "warning",
                    "sticky": False,
                },
            }
        return super().action_barcode_scan(option_group=option_group)

    # ------------------------------------------------------------------
    # Garde de validation
    # ------------------------------------------------------------------
    # Called only from Python (stock_barcodes' validation, its batch wizard):
    # never over RPC, where it would rewrite every line's quantity outside
    # the validation, after reading the approved proposals in sudo.
    @api.private
    def set_quantity_from_picked(self):
        # Barcode validation aligns each line's quantity to what was picked.
        # For an approved but wholly uncounted pallet, writing quantity=0 would
        # release its frozen reservation: the native backorder would then
        # re-reserve the freed original pallet (or lose the approved one with
        # manual reservation), and _action_assign would refuse that change.
        # Keep those lines untouched, exactly as the ordinary button_validate
        # path (which never zeroes them) already does.
        if not has_alternative_barcode_finish_guard(self):
            return super().set_quantity_from_picked()
        pickings = self.filtered(lambda p: p.state not in ("done", "cancel"))
        approved = self.env["wms.alternative.pallet.proposal"].sudo().search([
            ("move_id", "in", pickings.move_ids.ids),
            ("state", "=", "approved"),
        ]).mapped("proposed_package_id")
        retained = self.env["stock.move.line"]
        for picking in pickings:
            for proposal in picking._wms_retained_original_proposals(
                cancel_backorder=picking._wms_validation_cancels_backorder()
            ):
                retained |= proposal._wms_current_original_move(
                    picking=picking
                ).move_line_ids
        for sml in pickings.move_line_ids:
            if not sml.qty_picked and (sml.package_id in approved or sml in retained):
                continue
            sml.write({"quantity": sml.qty_picked, "picked": bool(sml.qty_picked)})

    def _wms_validation_cancels_backorder(self):
        self.ensure_one()
        return self.picking_type_id.create_backorder == "never" or (
            self.picking_type_id.create_backorder != "always"
            and self.id in self.env.context.get("picking_ids_not_to_backorder", [])
        )

    def _wms_retained_original_proposals(self, cancel_backorder=False,
                                         completing_moves=None):
        self.ensure_one()
        proposals = self.env["wms.alternative.pallet.proposal"]
        if cancel_backorder or self.state in ("done", "cancel"):
            return proposals
        completing = (
            self.move_ids if completing_moves is None
            else completing_moves & self.move_ids
        )
        if not completing.filtered(
            lambda move: move.picked and move.quantity > 0
            and move.state not in ("done", "cancel")
        ):
            return proposals
        for proposal in self._wms_alternative_return_proposals():
            move = proposal._wms_current_original_move(picking=self)
            lines = move.move_line_ids
            if (
                proposal.state not in ("pending", "refused")
                or move.picked
                or move.product_uom_qty <= 0
                or not lines
                or any(
                    line.state in ("done", "cancel")
                    or line.package_id != proposal.original_package_id
                    or line.barcode_scanned or line.picked or line.qty_picked
                    or line.quantity_product_uom <= 0
                    for line in lines
                )
                or move.product_id.uom_id.compare(
                    sum(lines.mapped("quantity_product_uom")),
                    min(
                        proposal.quantity,
                        move.uom_id._compute_quantity(
                            move.product_uom_qty, move.product_id.uom_id, round=False
                        ),
                    ),
                )
            ):
                continue
            proposal._wms_validate_original_return_stock(move=move)
            proposals |= proposal
        return proposals

    def _wms_alternative_return_proposals(self):
        self.ensure_one()
        model = self.env["wms.alternative.pallet.proposal"]
        if (
            self.picking_type_code != "outgoing"
            or not self._wms_has_alternative_plan()
            or not (self.company_id.wms_3pl or self._wms_alternative_plan_sealed())
        ):
            return model
        self.check_access("read")
        origins = self | self._wms_backorder_parents()
        origins.check_access("read")
        candidates = model.sudo().search([
            ("company_id", "=", self.company_id.id),
            "|", ("picking_id", "in", origins.ids),
            ("move_id", "in", self.move_ids.ids),
        ])
        return candidates.filtered(
            lambda proposal: proposal.picking_id == self or any(
                proposal._wms_move_is_current(self, move, require_reservation=False)
                for move in self.move_ids
            )
        )

    def _wms_check_alternative_return_proof(self, cancel_backorder=None,
                                            completing_moves=None):
        for picking in self:
            cancels = (
                picking._wms_validation_cancels_backorder()
                if cancel_backorder is None else cancel_backorder
            )
            retained = picking._wms_retained_original_proposals(
                cancel_backorder=cancels, completing_moves=completing_moves
            )
            for proposal in picking._wms_alternative_return_proposals():
                if proposal.state == "approved" or (
                    proposal.state == "superseded" and proposal.decided_datetime
                ):
                    # Completion consumes the recorded proof. A count archiving
                    # it writes this same row: lock it first so a stale
                    # repeatable-read validation retries instead of releasing
                    # the original pallet on invalidated evidence.
                    proposal._wms_lock_return_proof()
                    proposal._wms_require_return_proof()
                    continue
                move = proposal._wms_current_original_move(picking=picking)
                if (
                    proposal.state not in ("pending", "refused")
                    or picking.state in ("done", "cancel")
                    or move not in picking.move_ids
                    or proposal in retained
                ):
                    continue
                original_lines = move.move_line_ids.filtered(
                    lambda line: line.package_id == proposal.original_package_id
                    and line.state not in ("done", "cancel")
                )
                if not original_lines:
                    continue
                picked = sum(
                    line.uom_id._compute_quantity(
                        line.qty_picked, proposal.product_id.uom_id, round=False
                    ) for line in original_lines
                )
                reserved_original = sum(
                    line.quantity_product_uom for line in original_lines
                )
                if proposal.product_id.uom_id.compare(
                    picked, reserved_original
                ) < 0:
                    # The narrowest conflict point: only a partial pick that
                    # relies on recorded proof takes this lock. A concurrent
                    # '+ N' count archives proof by updating this row, which
                    # forces the stale validation to retry with 40001.
                    proposal._wms_lock_return_proof()
                    proposal._wms_require_return_proof()
                    proposal._wms_validate_original_return_stock(move=move)

    def _wms_alternative_return_evidence(self):
        self.ensure_one()
        proofs = []
        for proposal in self._wms_alternative_return_proposals():
            history = proposal.return_proof_history or []
            current_generation = sum(
                not row.get("released_on_picking_id") for row in history
            )
            released_current = False
            for row in history:
                if row.get("released_on_picking_id") != self.id:
                    continue
                if not all(row.get(name) for name in (
                    "package_barcode", "location_barcode", "by_name", "proved_at"
                )):
                    continue
                proofs.append({
                    "pallet": row["package_barcode"],
                    "location": row["location_barcode"],
                    "returned": True,
                    "user": row["by_name"],
                    "when_utc": row["proved_at"],
                })
                released_current |= row.get("generation") == current_generation
            returned = bool(proposal.return_proved_datetime)
            if returned and released_current:
                continue
            if returned and not (
                proposal.return_proof_package_id == proposal.original_package_id
                and proposal.return_proof_location_id == proposal.original_location_id
                and proposal.return_proof_package_barcode
                and proposal.return_proof_location_barcode
                and proposal.return_proved_by_id
                and proposal.return_proved_datetime
            ):
                continue
            if not returned and not (
                proposal.physical_move_declaration == "never_moved"
                and not proposal._wms_return_scan_needed()
                and proposal.return_declared_by_id
                and proposal.return_declared_datetime
            ):
                continue
            when = (proposal.return_proved_datetime if returned
                    else proposal.return_declared_datetime)
            proofs.append({
                "pallet": (proposal.return_proof_package_barcode if returned
                           else proposal.original_package_id.name),
                "location": (proposal.return_proof_location_barcode if returned
                             else proposal.original_location_id.complete_name),
                "returned": returned,
                "user": (proposal.return_proved_by_id
                         or proposal.return_declared_by_id).name,
                "when_utc": fields.Datetime.to_string(when),
            })
        return proofs

    def _wms_freeze_alternative_return_proofs(self, evidence=None):
        for picking in self:
            if (
                picking.state == "done"
                and (picking._wms_has_alternative_plan() or evidence and evidence[picking.id])
                and not picking.wms_alternative_return_proof_snapshot
            ):
                rows = (
                    evidence[picking.id] if evidence is not None
                    else picking._wms_alternative_return_evidence()
                )
                with_alternative_reservation_guard(picking, "finish").write({
                    "wms_alternative_return_proof_snapshot": {"rows": rows},
                })

    def _wms_alternative_return_proofs(self):
        self.ensure_one()
        snapshot = self.wms_alternative_return_proof_snapshot
        rows = (
            snapshot["rows"] if self.state == "done" and isinstance(snapshot, dict)
            else self._wms_alternative_return_evidence()
        )
        proofs = []
        for row in rows:
            local_when = fields.Datetime.context_timestamp(
                self, fields.Datetime.from_string(row["when_utc"])
            )
            proofs.append({
                **row, "when": local_when.strftime("%Y-%m-%d %H:%M"),
            })
        return proofs

    def button_validate(self):
        self._wms_check_alternative_return_proof()
        self.move_ids._wms_check_approved_reservations_before_finish()
        for picking in self:
            picking._wms_check_issue_returns_before_done()
            picking._wms_check_scan_points()
            picking._wms_check_loading_discrepancies()
        self._wms_check_swap_approval()
        self._wms_check_exit_control()
        for picking in self:
            picking._wms_check_issue_partial_authorization()
        issue_snapshots = self.env.cr.cache.setdefault(
            _ISSUE_BACKORDER_SNAPSHOT_KEY, {}
        )
        issue_snapshots.update({
            picking.id: picking._wms_issue_reservation_snapshot()
            for picking in self
        })
        # Core then writes lines (``picked``) before ``_action_done``: judged here.
        checked = self.env.cr.cache.setdefault(_EXIT_CONTROL_CHECKED_KEY, set())
        judged = set(self.ids) - checked
        checked |= judged
        # Le rangement d'une réception exempte la palette dont le colis naît
        # pendant la validation (``_wms_putaway_exempt_lines``) : le dernier
        # colis existant est noté avant toute surcharge plus profonde. ``sudo``
        # : seul l'id le plus haut est lu, sans règle de société.
        last_package = (
            self.env["stock.package"]
            .sudo()
            .with_context(active_test=False)
            .search([], order="id desc", limit=1)
        )
        snapshots = self.env.cr.cache.setdefault(_PACKAGE_SNAPSHOT_KEY, {})
        # Un appel imbriqué garde la note de l'appel qui l'englobe.
        noted = [picking_id for picking_id in self.ids if picking_id not in snapshots]
        snapshots.update(dict.fromkeys(noted, last_package.id))
        try:
            barcodes = self.env.context.get("stock_barcodes_validate_picking")
            guarded = self.filtered(
                lambda picking: picking._wms_has_alternative_plan()
            ) if barcodes else self.browse()
            if guarded:
                return super(
                    StockPicking, with_alternative_barcode_finish_guard(self)
                ).button_validate()
            return super().button_validate()
        finally:
            for picking_id in noted:
                snapshots.pop(picking_id, None)
            for picking in self:
                issue_snapshots.pop(picking.id, None)
            checked -= judged

    def _action_done(self):
        # Server callers (batch included) skip ``button_validate``.
        self._wms_check_alternative_return_proof(
            cancel_backorder=self.env.context.get("cancel_backorder", False)
        )
        for picking in self:
            picking._wms_check_issue_returns_before_done()
        self.move_ids._wms_check_approved_reservations_before_finish()
        self._wms_check_swap_approval()
        checked = self.env.cr.cache.setdefault(_EXIT_CONTROL_CHECKED_KEY, set())
        self.filtered(lambda picking: picking.id not in checked)._wms_check_exit_control()
        for picking in self:
            picking._wms_check_issue_partial_authorization()
        saved = self.env.cr.cache.setdefault(_ISSUE_BACKORDER_SNAPSHOT_KEY, {})
        newly_noted = [picking.id for picking in self if picking.id not in saved]
        issue_snapshots = {
            picking.id: (
                saved[picking.id] if picking.id in saved
                else picking._wms_issue_reservation_snapshot()
            )
            for picking in self
        }
        saved.update({
            picking_id: issue_snapshots[picking_id] for picking_id in newly_noted
        })
        judged = set(self.ids) - checked
        checked |= judged
        return_evidence = {
            picking.id: picking._wms_alternative_return_evidence()
            for picking in self
        }
        try:
            if any(picking._wms_has_alternative_plan() for picking in self):
                result = super(
                    StockPicking, with_alternative_owner_finish_guard(self)
                )._action_done()
            else:
                result = super()._action_done()
            for picking in self:
                picking._wms_restore_issue_backorder_reservation(
                    issue_snapshots[picking.id]
                )
            self._wms_freeze_alternative_return_proofs(return_evidence)
            return result
        finally:
            for picking_id in newly_noted:
                saved.pop(picking_id, None)
            checked -= judged

    def _wms_check_issue_partial_authorization(self):
        self.ensure_one()
        if (
            self.picking_type_id.code != "outgoing"
            or not self.company_id.wms_3pl
            or not self.wms_outbound_request_id
            or self.state in ("done", "cancel")
        ):
            return
        self.env["wms.pallet.issue.report"]._wms_serialize_packages(
            self.move_line_ids.package_id
        )
        moves = self.move_ids.filtered(lambda move: move.state != "cancel")
        if not moves or not any(move._wms_covered_qty() > 0 for move in moves):
            return
        partial = any(
            move.product_id.uom_id.compare(
                move._wms_covered_qty(),
                move.uom_id._compute_quantity(
                    move.product_uom_qty, move.product_id.uom_id, round=False
                ),
            ) < 0
            for move in moves
        )
        if not partial:
            return
        reports = self.env["wms.pallet.issue.report"].sudo().search([
            ("picking_id", "in", (self | self._wms_backorder_parents()).ids),
            ("request_line_id", "!=", False),
        ])
        request_lines = self._wms_request_lines(self.wms_outbound_request_id)
        line_moves = self._wms_line_moves(request_lines)
        for report in reports:
            if not report._wms_issue_short_on(self):
                continue
            if not report.decision_ids:
                raise UserError(_(
                    "Decide the pallet photo report before a partial shipment."
                ))
            if (
                self.picking_type_id.create_backorder == "never"
                or self.env.context.get("cancel_backorder")
                or any(move.barcode_backorder_action == "skip_backorder"
                       for move in moves)
            ):
                raise UserError(_(
                    "Keep a native backorder for the reported pallet shortage."
                ))
            affected = line_moves.get(report.request_line_id, self.env["stock.move"])
            affected = affected or (report.move_id & moves)
            if not any(
                move.product_id.uom_id.compare(
                    move._wms_covered_qty(),
                    move.uom_id._compute_quantity(
                        move.product_uom_qty,
                        move.product_id.uom_id,
                        round=False,
                    ),
                ) < 0
                for move in affected
            ):
                continue
            if not report.authorization_ids.filtered(
                lambda auth: auth.picking_id == self
            ):
                raise UserError(_(
                    "Partial shipment after pallet issue %(pallet)s requires "
                    "the customer's authorization on this delivery.",
                    pallet=report.planned_package_id.name,
                ))

    def _wms_check_issue_returns_before_done(self):
        """Native validation still owes proof for an active reported move."""
        self.ensure_one()
        if (
            self.picking_type_id.code != "outgoing"
            or not self.company_id.wms_3pl
            or self.state in ("done", "cancel")
        ):
            return
        reports = self.env["wms.pallet.issue.report"].sudo()
        reports._wms_serialize_packages(self.move_line_ids.package_id)
        outstanding = reports.search([
            ("picking_id", "in", (
                self | self._wms_backorder_parents()
            ).ids),
            ("physical_move_declaration", "=", "needs_return"),
            ("return_proved_at", "=", False),
        ])
        active_moves = self.move_ids.filtered(
            lambda move: move.state not in ("done", "cancel")
        )
        for report in outstanding:
            if any(
                report._wms_move_is_current(self, move)
                for move in active_moves
            ):
                report._wms_require_return_before_release()

    def _wms_issue_reservation_snapshot(self):
        """Keep the exact reported reservation across core's native unlink."""
        self.ensure_one()
        reports = self.env["wms.pallet.issue.report"].sudo()
        credited = {}
        for taken in self.move_line_ids.filtered("wms_issue_report_id"):
            prior = taken.wms_issue_report_id
            if (
                not taken.qty_picked
                or taken.package_id == prior.root_package_id
                or not prior._wms_move_is_current(self, taken.move_id)
            ):
                continue
            key = (taken.move_id.id, prior.root_package_id.id)
            credited[key] = credited.get(key, 0) + taken.uom_id._compute_quantity(
                taken.qty_picked, taken.product_id.uom_id, round=False
            )
        snapshot = []
        direct_report_by_move = {}
        for line in self.move_line_ids.sorted("id"):
            if not line.package_id:
                continue
            report = reports._wms_latest_for_package(self, line.package_id)
            if (
                report
                and report.root_package_id == line.package_id
                and report.decision_ids
                and report._wms_move_is_current(self, line.move_id)
                and not self.wms_outbound_request_id
                and self.picking_type_id.code == "outgoing"
                and self.company_id.wms_3pl
                and line.move_id._wms_reserve_scope() is not None
            ):
                direct_report_by_move[line.move_id.id] = report.id
            if line.quantity <= line.qty_picked:
                continue
            if not report or not report._wms_move_is_current(
                self, line.move_id
            ) or not (
                report.decision_ids
                and (
                    not self.wms_outbound_request_id
                    or report.authorization_ids.filtered(
                        lambda auth: auth.picking_id == self
                    )
                )
                and report._wms_issue_short_on(self)
            ):
                continue
            # Intermediate replacement reservations are released by native
            # validation after their return proof; only the root is retained.
            if report.root_package_id != line.package_id:
                continue
            qty = line.uom_id._compute_quantity(
                line.quantity - line.qty_picked,
                line.product_id.uom_id,
                round=False,
            )
            key = (line.move_id.id, report.root_package_id.id)
            used = min(qty, credited.get(key, 0))
            credited[key] = credited.get(key, 0) - used
            qty -= used
            if line.product_id.uom_id.is_zero(qty):
                continue
            snapshot.append((
                report.id, line.package_id.id,
                line.location_id.id, line.lot_id.id,
                line.owner_id.id, qty, True,
            ))
        # Core unreserves the child before assigning it again. Keep the other
        # still-planned pallets on a direct move ahead of the FIFO top-up.
        for line in self.move_line_ids.sorted("id"):
            report_id = direct_report_by_move.get(line.move_id.id)
            if (
                not report_id
                or not line.package_id
                or line.quantity <= line.qty_picked
                or line.wms_issue_report_id
                or reports._wms_latest_for_package(self, line.package_id)
            ):
                continue
            qty = line.uom_id._compute_quantity(
                line.quantity - line.qty_picked,
                line.product_id.uom_id, round=False,
            )
            snapshot.append((
                report_id, line.package_id.id,
                line.location_id.id, line.lot_id.id,
                line.owner_id.id, qty, False,
            ))
        return snapshot

    def _wms_restore_issue_backorder_reservation(self, snapshot):
        """Fail the shipment if native backorder cannot retain the pallet."""
        self.ensure_one()
        if not snapshot:
            return
        backorder = self.backorder_ids.filtered(
            lambda picking: picking.state not in ("done", "cancel")
        )
        if not backorder and all(not entry[-1] for entry in snapshot):
            return
        if len(backorder) != 1:
            raise UserError(_(
                "The reported pallet needs a native backorder before shipment."
            ))
        grouped = {}
        reports = self.env["wms.pallet.issue.report"].sudo()
        for report_id, package_id, location_id, lot_id, owner_id, qty, required in snapshot:
            report = reports.browse(report_id)
            candidate = backorder.move_ids.filtered(
                lambda move: report._wms_move_is_current(backorder, move)
            )
            if not candidate and not required:
                continue
            if len(candidate) != 1:
                raise UserError(_(
                    "The reported pallet has no unique native backorder move."
                ))
            grouped.setdefault(candidate.id, []).append(
                (package_id, location_id, lot_id, owner_id, qty, required)
            )
        for move_id, entries in grouped.items():
            move = with_issue_backorder_reassign(
                self.env["stock.move"].browse(move_id)
            )
            residual = move.uom_id._compute_quantity(
                move.product_uom_qty, move.product_id.uom_id, round=False
            )
            required_entries = [entry for entry in entries if entry[-1]]
            planned_entries = [entry for entry in entries if not entry[-1]]
            required_qty = sum(entry[-2] for entry in required_entries)
            if move.product_id.uom_id.compare(required_qty, residual) > 0:
                raise UserError(_(
                    "The reported pallet reservation exceeds the native "
                    "backorder demand."
                ))
            move._do_unreserve()
            for package_id, location_id, lot_id, owner_id, qty, _required in required_entries:
                taken = move._update_reserved_quantity(
                    qty,
                    self.env["stock.location"].browse(location_id),
                    lot_id=self.env["stock.lot"].browse(lot_id),
                    package_id=self.env["stock.package"].browse(package_id),
                    owner_id=self.env["res.partner"].browse(owner_id),
                )
                if move.product_id.uom_id.compare(taken, qty):
                    raise UserError(_(
                        "The reported pallet is no longer fully reservable "
                        "on the native backorder."
                    ))
            remaining = residual - required_qty
            for package_id, location_id, lot_id, owner_id, qty, _required in planned_entries:
                if move.product_id.uom_id.compare(remaining, 0) <= 0:
                    break
                location = self.env["stock.location"].browse(location_id)
                lot = self.env["stock.lot"].browse(lot_id)
                package = self.env["stock.package"].browse(package_id)
                owner = self.env["res.partner"].browse(owner_id)
                available = move._wms_scoped(
                    move._wms_reserve_scope()
                )._get_available_quantity(
                    location, lot_id=lot, package_id=package,
                    owner_id=owner, strict=False,
                )
                requested = min(qty, remaining, available)
                if move.product_id.uom_id.compare(requested, 0) <= 0:
                    continue
                taken = move._update_reserved_quantity(
                    requested, location, lot_id=lot, package_id=package,
                    owner_id=owner,
                )
                remaining -= taken
            move._action_assign()

    # ------------------------------------------------------------------
    # Exit control (step 4)
    # ------------------------------------------------------------------
    def _wms_exit_control_enforced(self):
        self.ensure_one()
        return bool(self.picking_type_id) and self.picking_type_id._wms_exit_control_enforced()

    def _wms_exit_prepared(self):
        """Every leaving line is scanned: the notion of ``_wms_check_scan_points``."""
        self.ensure_one()
        lines = self._wms_leaving_lines()
        return bool(lines) and not lines.filtered(lambda line: line._wms_scan_pending(self))

    def _wms_exit_control_valid(self):
        """Any line change since clears the control (``_wms_clear_exit_control``)."""
        self.ensure_one()
        return bool(self.wms_exit_controller_id and self.wms_exit_control_datetime)

    @api.depends(
        "state", "wms_exit_controller_id", "wms_exit_control_datetime", "move_line_ids.write_date",
        "picking_type_id.wms_exit_control_required",
    )
    def _compute_wms_exit_control_state(self):
        for picking in self:
            if picking.state == "done":
                state = picking.wms_exit_control_datetime and "controlled"
            elif picking.state == "cancel" or not picking._wms_exit_control_enforced():
                state = False
            elif picking._wms_exit_control_valid():
                state = "controlled"
            else:
                state = "prepared" if picking._wms_exit_prepared() else "preparing"
            picking.wms_exit_control_state = state or False

    def _search_wms_exit_control_state(self, operator, value):
        if operator != "in":
            return NotImplemented
        candidates = self.search([
            ("picking_type_id.wms_exit_control_required", "=", True),
            ("picking_type_code", "=", "outgoing"),
            ("state", "not in", ("done", "cancel")),
        ])
        return [("id", "in", candidates.filtered(
            lambda picking: picking.wms_exit_control_state in value
        ).ids)]

    def action_wms_exit_control(self):
        """Control a prepared exit; the shipment administrator may also be its scanner."""
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group(ACCEPT_GROUP):
            raise AccessError(self.env._(
                "Only a holder of \"Loading discrepancy: accept\" controls an exit."
            ))
        if self.state in ("done", "cancel") or not self._wms_exit_control_enforced():
            raise UserError(self.env._(
                "%(picking)s does not require an exit control.", picking=self.name
            ))
        if self._wms_exit_control_valid():
            raise UserError(self.env._(
                "%(picking)s is already controlled.", picking=self.name
            ))
        if not self._wms_exit_prepared():
            raise UserError(self.env._(
                "%(picking)s is not prepared: every line must be scanned before its control.",
                picking=self.name,
            ))
        # A backorder keeps its parents' scanned lines, not their scanners (copy=False).
        chain = self
        while chain[-1].backorder_id and chain[-1].backorder_id not in chain:
            chain |= chain[-1].backorder_id
        own_preparation = self.env.user in chain.wms_exit_scanner_ids
        if own_preparation and not self.env.user.has_group(
            "wms_security.group_shipment_administrator"
        ):
            raise AccessError(self.env._(
                "You scanned a line of %(picking)s: its control falls to a coordinator who "
                "did not prepare it.", picking=self.name,
            ))
        self.with_context(**{_EXIT_CONTROL_GUARD_KEY: _EXIT_CONTROL_GUARD}).write({
            "wms_exit_controller_id": self.env.user.id,
            "wms_exit_control_datetime": self.env.cr.now(),
        })
        message = (
            self.env._("Exit controlled by %(user)s after own preparation.",
                       user=self.env.user.name)
            if own_preparation else
            self.env._("Exit controlled by %(user)s.", user=self.env.user.name)
        )
        self.message_post(
            body=message,
            subtype_xmlid="mail.mt_note",
        )
        return True

    def _wms_exit_control_write(self, vals):
        # ``sudo``: whoever scans or changes a line may set this; the guard keeps it the only way.
        return self.sudo().with_context(
            **{_EXIT_CONTROL_GUARD_KEY: _EXIT_CONTROL_GUARD}, skip_validation_check=True
        ).write(vals)

    def _wms_clear_exit_control(self):
        """A line created, written or removed after the control voids it."""
        checked = self.env.cr.cache.get(_EXIT_CONTROL_CHECKED_KEY, ())
        # Not while validated: core writes and removes lines then.
        self.filtered(
            lambda picking: (picking.wms_exit_controller_id or picking.wms_exit_control_datetime)
            and picking.id not in checked and picking.state not in ("done", "cancel")
        )._wms_exit_control_write(
            {"wms_exit_controller_id": False, "wms_exit_control_datetime": False}
        )

    def _wms_note_exit_scanner(self):
        """The scanning user joins the scanners of the option-on exits, for good."""
        user = self.env.user
        self.filtered(
            lambda picking: picking._wms_exit_control_enforced()
            and user not in picking.wms_exit_scanner_ids
        )._wms_exit_control_write({"wms_exit_scanner_ids": [Command.link(user.id)]})

    def _wms_check_exit_control(self):
        """Refuse an option-on exit not validly controlled; a cancelled exit blocks nothing."""
        for picking in self.filtered(
            lambda picking: picking.state not in ("done", "cancel")
            and picking._wms_exit_control_enforced()
        ):
            if not picking._wms_exit_control_valid():
                raise UserError(self.env._(
                    "Exit %(picking)s cannot be validated: it must be controlled "
                    "(\"Controlled\") before validation.",
                    picking=picking.name,
                ))

    def do_unreserve(self):
        # Native Split can call this after moving its new backorder, for a
        # manual or future-date reservation. Keep sealed source lines intact;
        # stock.move._do_unreserve still handles all other lines itself.
        if (
            alternative_reservation_purpose(self) == "finish"
            and self.env.context.get(_MANUAL_SPLIT_KEEP_KEY)
            is _MANUAL_SPLIT_KEEP_CAPABILITY
        ):
            kept = self.env["stock.move.line"]
            for move in self.move_ids:
                if move.state in ("done", "cancel") or move.picked:
                    continue
                plan = dict(move.wms_alternative_plan_snapshot or [])
                if not plan:
                    continue
                if move._wms_current_alternative_plan() != move.wms_alternative_plan_snapshot:
                    raise UserError(_(
                        "The planned pallet reservation changed without approval."
                    ))
                kept |= move.move_line_ids.filtered(
                    lambda line: line.package_id.id in plan
                    and line.state not in ("done", "cancel")
                    and not line.picked and line.quantity_product_uom > 0
                )
            guarded = self.with_context(**{
                _MANUAL_SPLIT_LINE_IDS_KEY: tuple(kept.ids),
            })
            return super(StockPicking, guarded).do_unreserve()
        releases = []
        if alternative_reservation_purpose(self) == "finish":
            for picking in self:
                for proposal in picking._wms_alternative_return_proposals():
                    move = proposal._wms_current_original_move(picking=picking)
                    if (
                        proposal.state not in ("pending", "refused")
                        or move not in picking.move_ids
                        or move.state in ("done", "cancel")
                        or move.picked
                    ):
                        continue
                    unreserved = move.move_line_ids.filtered(
                        lambda line: line.package_id == proposal.original_package_id
                        and line.state not in ("done", "cancel")
                        and not line.picked
                        and line.quantity_product_uom > 0
                    )
                    if unreserved:
                        proposal._wms_require_return_proof()
                        proposal._wms_validate_original_return_stock(move=move)
                        releases.append((proposal, picking, move))
        result = super().do_unreserve()
        for proposal, picking, move in releases:
            proposal._wms_note_original_release(picking, move)
        return result

    def action_split_transfer(self):
        # Native Split changes demand before creating its backorder move.
        if any(picking._wms_has_alternative_plan() for picking in self):
            guarded = with_alternative_reservation_guard(self, "finish").with_context(
                **{_MANUAL_SPLIT_KEEP_KEY: _MANUAL_SPLIT_KEEP_CAPABILITY}
            )
            # A failed unreserve must also roll back the split and the
            # backorder created before core reaches do_unreserve.
            with self.env.cr.savepoint():
                return super(StockPicking, guarded).action_split_transfer()
        return super().action_split_transfer()

    def _create_backorder(self, backorder_moves=None, from_manual_backorder=False):
        # Core moves the lines of the backordered moves: the swap lock lets it.
        if backorder_moves:
            backorder_moves = with_swap_lock_bypass(backorder_moves)
        return super(StockPicking, with_swap_lock_bypass(self))._create_backorder(
            backorder_moves, from_manual_backorder
        ).with_env(self.env)

    def _wms_check_swap_approval(self):
        """Refuse an exit with a pending or refused pallet change, unless cancelled.
        The state decides, whatever the operation type's option says since."""
        for picking in self.filtered(lambda picking: picking.state != "cancel"):
            lines = picking.move_line_ids.filtered(
                lambda line: line.wms_swap_approval_state in ("pending", "refused")
            )
            if lines:
                raise UserError(self.env._(
                    "Exit %(picking)s cannot be validated: pallet change not approved "
                    "(%(pallets)s). A refused change is deleted from the detailed "
                    "operations and the reserved pallet scanned again.",
                    picking=picking.name,
                    pallets=", ".join(self.env._(
                        "%(pallet)s instead of %(replaced)s", pallet=line.package_id.name,
                        replaced=line.wms_swap_replaced_package_id.name,
                    ) for line in lines),
                ))

    def _wms_leaving_lines(self):
        """Les lignes que la validation fait sortir, celles d'Odoo 20 et elles
        seules. Ce sont les lignes des mouvements du bon, même passées sur un
        autre bon : ``stock.move._action_done`` les expédie avec leur
        mouvement (relecture 14) ; une ligne du bon dont le mouvement est
        ailleurs part avec ce mouvement, pas avec ce bon. Sans mouvement
        prélevé (hors inventaire), ``_pre_action_done_hook`` les prélève tous
        dès qu'un mouvement a une quantité : toutes leurs lignes sortent
        (relecture codex de la tâche 462) ; sans quantité, rien ne sort. Sinon,
        seules les lignes prélevées des mouvements prélevés sortent :
        ``_action_done`` supprime les autres lignes d'un mouvement prélevé, et
        laisse en reliquat un mouvement non prélevé ; une ligne restée réservée
        sans être prise par le scan ne bloque rien."""
        self.ensure_one()
        moves = self.move_ids
        if not any(
            move.picked for move in moves if move.location_dest_usage != "inventory"
        ):
            if any(move.quantity for move in moves):
                return moves.move_line_ids
            return moves.move_line_ids.browse()
        return moves.filtered("picked").move_line_ids.filtered("picked")

    def _wms_exit_scan_required(self):
        """Le bon sort sous le scan bloquant : sortie d'un type armé dans une
        société 3PL. Vide, il n'y est pas. La garde de validation
        (``_wms_check_scan_points``) et l'écran de scan (sa carte, sa palette
        choisie à la main) lisent cette seule condition."""
        return (
            self.picking_type_code == "outgoing"
            and (
                self.wms_alternative_plan_bound
                or any(self.move_ids.mapped("wms_alternative_plan_snapshot"))
                or self.company_id.wms_3pl
                and self.picking_type_id.wms_scan_required
            )
        )

    def _wms_check_scan_points(self):
        """Le scan bloquant de la sortie : chaque ligne qui part est scannée,
        sans autre confirmation (le point de contrôle manutentionnaire ou
        réceptionniste est retiré, décision de Rachid du 12 novembre 2026).
        """
        self.ensure_one()
        # Le rangement (interne, ou réception en une étape) est jugé plus
        # tard, sur les lignes finales : ``_pre_action_done_hook``. Hors
        # société logistique 3PL, une sortie se valide comme dans Odoo, même
        # sur un type armé.
        if not self._wms_exit_scan_required():
            return
        unscanned = self._wms_leaving_lines().filtered(
            lambda line: line._wms_scan_pending(self)
        )
        if unscanned:
            raise UserError(
                _(
                    "Impossible de valider le bon de sortie '%(picking)s' : "
                    "les lignes suivantes n'ont pas été scannées : %(products)s. "
                    "Veuillez scanner tous les articles avant de valider la sortie.",
                    picking=self.name,
                    products=", ".join(
                        unscanned.mapped("product_id.display_name")
                    ),
                )
            )

    def _pre_action_done_hook(self):
        # Le rangement se juge sur les lignes que la validation va rendre
        # définitives : ce crochet n'est appelé que par ``button_validate`` du
        # cœur, donc après le code de toutes ses surcharges, dont celle de la
        # fiche de contrôle (``wms_reception_control``), qui réécrit
        # l'emplacement des lignes d'une réception. L'emplacement saisi qui
        # fait foi est alors le sien : la palette doit y avoir été scannée.
        for picking in self:
            if picking.picking_type_code in ("incoming", "internal"):
                picking._wms_check_putaway_scan()
        return super()._pre_action_done_hook()

    def _wms_putaway_exempt_lines(self):
        """Les lignes de réception dont la palette n'a pas à être scannée.

        Une palette contrôlée reçoit son colis, donc son étiquette, dès sa
        ligne de contrôle (``wms_reception_control``, décision du 12 novembre
        2026). Sur une réception sans listing, son scan reste facultatif
        (décision du 17 octobre 2026) : exemptée si le colis est celui d'une
        palette que la fiche de contrôle compte, quel que soit le moment où il
        est né ; un « Valider » arrêté sur l'assistant de reliquat l'a déjà
        enregistré (7 novembre 2026). Sur une réception d'un listing, une
        palette en plus se scanne comme une palette annoncée ; seule l'est
        encore celle qui n'avait pas de colis quand ``button_validate`` de ce
        module a commencé (ligne saisie avant le 12 novembre 2026, colis
        retiré) : il naît pendant la validation (``_wms_pack_pallets``), elle
        n'a pas pu être scannée. Un colis créé au scan, ou par une mise en
        colis automatique, n'en est pas une. La note vient du cache du
        curseur, jamais du contexte.

        Une palette annoncée par un listing ne l'est jamais : elle a son colis
        dès la confirmation du listing, et un colis vidé à la main puis recréé
        à la validation n'y change rien. L'annonce se lit sur la ligne de
        listing, dont le lien à la palette n'est écrit que par le serveur.
        """
        lines = self.env["stock.move.line"]
        last_package_id = self.env.cr.cache.get(_PACKAGE_SNAPSHOT_KEY, {}).get(
            self.id
        )
        if self.picking_type_code != "incoming" or last_package_id is None:
            return lines
        packages = self.move_line_ids.result_package_id
        if self.wms_reception_listing_id:
            born = packages.filtered(
                lambda package: package.id > (last_package_id or 0)
            )
        else:
            # Sans listing, toute palette comptée sur la fiche, quel que soit le
            # moment où son colis est né : un « Valider » arrêté sur l'assistant
            # de reliquat a déjà enregistré le colis, et le bouton de
            # l'assistant relance la validation (MKZ/IN/00010, 7 novembre 2026).
            born = packages & (
                self.sudo().wms_reception_control_ids.line_ids.pallet_id.package_id
            )
        if not born:
            return lines
        # ``sudo`` : seuls les liens palette → colis et listing → palette sont lus.
        pallets = (
            self.env["wms.pallet"]
            .sudo()
            .with_context(active_test=False)
            .search([("package_id", "in", born.ids)])
        )
        announced = (
            self.env["wms.reception.listing.line"]
            .sudo()
            .with_context(active_test=False)
            .search([("pallet_id", "in", pallets.ids)])
            .pallet_id
        )
        pallet_packages = (pallets - announced).package_id
        return self.move_line_ids.filtered(
            lambda line: line.result_package_id
            and line.result_package_id.id in pallet_packages.ids
        )

    def _wms_short_announced_pallets(self, products):
        """Les palettes annoncées de ``products`` comptées en deçà du listing.

        Décision du 18 octobre 2026 (« Dispense limitée ») : sur une réception
        avec listing, une palette en plus encore dispensée (sans colis à
        « Valider », ``_wms_putaway_exempt_lines``) perd sa dispense quand une
        palette annoncée du même article est comptée en deçà de son annonce,
        à zéro compris ; ses marchandises ont pu passer sur la palette en plus.
        Seul un responsable de stock valide alors sans la scanner : pour lui,
        comme sans listing ou sans ``wms_reception_control``, rien n'est relevé.

        Annonce et comptage se lisent comme l'écart de la fiche de contrôle
        (``_get_listing_gap_metrics``) : cartons du listing (``quantity``)
        contre cartons comptés (``carton_qty``), sur les lignes de listing que
        cette réception attend (``_wms_expected_listing_lines``). Une palette
        annoncée sans ligne de contrôle est comptée à zéro.

        Renvoie ``{article: palettes annoncées comptées en deçà}``.
        """
        self.ensure_one()
        if (
            not products
            or self.env.su
            or self.env.user.has_group("stock.group_stock_manager")
        ):
            return {}
        shortages = {}
        # ``sudo`` : seuls les cartons annoncés et comptés sont lus.
        for control in self.sudo().wms_reception_control_ids.filtered("listing_id"):
            listed = control._wms_expected_listing_lines(
                control.listing_id.line_ids.filtered(
                    lambda line: line.state in ("valid", "imported")
                    and line.pallet_id
                    and line.product_id.id in products.ids
                )
            )
            announced = listed.grouped(
                lambda line: (line.pallet_id, line.product_id)
            )
            for (pallet, product), lines in announced.items():
                counted = sum(
                    control.line_ids.filtered(
                        lambda line, p=pallet, a=product: line.pallet_id == p
                        and line.product_id == a
                    ).mapped("carton_qty")
                )
                if counted < sum(lines.mapped("quantity")):
                    known = shortages.get(product, pallet.browse())
                    shortages[product] = known | pallet
        return shortages

    def _wms_declared_pallet_lines(self, package):
        """Sous « Scanner indisponible », les lignes qui portent la palette :
        toutes, quantités nulles comprises. L'alignement et le refus « deux
        emplacements » lisent ce seul ensemble : une palette déclarée n'a
        qu'une destination, toutes lignes comprises."""
        return self.move_line_ids.filtered(
            lambda line: line.result_package_id == package
        )

    def _wms_scanned_destination(self, pallet):
        """L'emplacement où l'écran de scan a posé la palette, s'il est unique
        et interne à l'entrepôt de la réception : l'emplacement proposé par
        l'écran et scanné suffit, sans emplacement choisi au contrôle. Le
        moteur peut proposer hors de la destination (réception en quai, case
        du stock), pas hors de l'entrepôt : l'écran lit tout code
        d'emplacement, celui d'un autre entrepôt ou d'un client ne devient
        pas la destination du stock. Deux emplacements scannés pour une
        palette n'en donnent aucun : la garde refuse alors la validation."""
        self.ensure_one()
        package = pallet.package_id
        if not package:
            return super()._wms_scanned_destination(pallet)
        if self.wms_scanner_unavailable_datetime:
            # « Scanner indisponible » déclaré : l'emplacement saisi sur la
            # ligne de la palette compte comme scanné, sous les mêmes bornes.
            scanned = self._wms_declared_pallet_lines(package).location_dest_id
        else:
            scanned = self.move_line_ids.filtered(
                lambda line: line.wms_scan_package_id == package
            ).wms_scan_location_dest_id
        if (
            len(scanned) != 1
            or scanned.usage != "internal"
            or scanned.warehouse_id != self.location_dest_id.warehouse_id
        ):
            return super()._wms_scanned_destination(pallet)
        return scanned

    def _wms_align_expected_moves_on_control(self):
        """Un scan ne se perd pas dans l'alignement sur la fiche de contrôle.

        La fiche garde une ligne par palette (``wms_reception_control``) : les
        autres lignes d'une palette rangée en plusieurs fois sont supprimées
        avant que la garde du rangement ne juge les lignes finales. Chaque scan
        doit donc avoir posé sa palette à l'emplacement que la fiche lui donne,
        vérifié ici, avant que l'alignement n'en efface la trace.
        """
        # « Scanner indisponible » déclaré : l'emplacement saisi compte, un scan
        # antérieur ailleurs ne le contredit plus (la fiche fait foi). Saisi,
        # il garde les bornes d'un scan : interne, dans l'entrepôt du bon.
        if (
            self.picking_type_id.wms_scan_required
            and self.wms_scanner_unavailable_datetime
        ):
            warehouse = self.location_dest_id.warehouse_id
            outside = self.move_line_ids.filtered(
                lambda line: line.quantity_product_uom > 0
                and (
                    line.location_dest_id.usage != "internal"
                    or line.location_dest_id.warehouse_id != warehouse
                )
            )
            if outside:
                raise UserError(
                    self.env._(
                        "Cannot validate the putaway %(picking)s: the scanner is "
                        "declared unavailable, and these lines go outside the "
                        "warehouse of the transfer: %(lines)s.",
                        picking=self.name,
                        lines=", ".join(
                            "%s → %s"
                            % (
                                line.result_package_id.name
                                or line.product_id.display_name,
                                line.location_dest_id.display_name,
                            )
                            for line in outside
                        ),
                    )
                )
            # Comme deux scans : une palette saisie à deux emplacements est
            # refusée, l'alignement garderait l'un et effacerait l'autre.
            # Mêmes lignes que l'alignement (``_wms_declared_pallet_lines``),
            # quantités nulles comprises.
            split = self.move_line_ids.result_package_id.filtered(
                lambda package: len(
                    self._wms_declared_pallet_lines(package).location_dest_id
                )
                > 1
            )
            if split:
                raise UserError(
                    self.env._(
                        "Cannot validate the putaway %(picking)s: the scanner is "
                        "declared unavailable, and these pallets are typed at more "
                        "than one location: %(pallets)s.",
                        picking=self.name,
                        pallets=", ".join(split.mapped("name")),
                    )
                )
        if (
            self.picking_type_id.wms_scan_required
            and not self.wms_scanner_unavailable_datetime
        ):
            destinations = {
                line.pallet_id.package_id: self._wms_control_destination(line)
                for line in self.wms_reception_control_ids.line_ids
                if line.pallet_id.package_id
            }
            astray = self.move_line_ids.filtered(
                lambda line: line.wms_scan_location_dest_id
                and line.wms_scan_package_id in destinations
                and line.wms_scan_location_dest_id
                != destinations[line.wms_scan_package_id]
            )
            if astray:
                # A plan position has no barcode: its level label, or the
                # proposal taken, proves it.
                raise UserError(
                    self.env._(
                        "Cannot validate the putaway %(picking)s: these pallets are "
                        "not proven at the location their control sheet retains: "
                        "%(lines)s. On the scan screen, scan the pallet, then that "
                        "location or the label of its level, or tap « Utiliser la "
                        "proposition ».",
                        picking=self.name,
                        lines=", ".join(
                            "%s → %s"
                            % (
                                line.wms_scan_package_id.name,
                                destinations[line.wms_scan_package_id].display_name,
                            )
                            for line in astray
                        ),
                    )
                )
        return super()._wms_align_expected_moves_on_control()

    def _wms_check_putaway_scan(self):
        """Au rangement, la palette posée est celle scannée à l'emplacement scanné.

        Sur un type interne ou de réception armé, chaque ligne qui déplace une
        quantité doit porter une palette, et la palette et l'emplacement que
        l'écran de scan y a notés doivent être encore les siens ; son colis de
        destination est cette même palette, qui se range entière. Au rangement
        interne, la palette est le colis pris ; à la réception, qui n'en prend
        aucun, c'est le colis de destination. Au rangement interne, un
        mouvement encore ouvert sans ligne qui porte une quantité est refusé.
        À la réception, il ne reçoit rien (Odoo le reporte ou l'annule) : la
        fiche de contrôle retire ainsi la ligne d'une palette annoncée absente.

        À la réception, une ligne dont la palette non annoncée n'a pas à être
        scannée est exemptée (``_wms_putaway_exempt_lines`` : sans listing, ou
        sur un listing quand son colis n'est né qu'à la validation),
        sauf, pour qui n'est pas responsable de stock, quand une palette annoncée
        du même article est comptée en deçà du listing
        (``_wms_short_announced_pallets``) : la validation sans son scan est
        alors refusée en nommant l'article et la palette annoncée. Hors
        société logistique 3PL, rien n'est exigé.
        """
        if not self.picking_type_id.wms_scan_required or not self.company_id.wms_3pl:
            return
        unreserved = self.move_ids.filtered(
            lambda move: self.picking_type_code == "internal"
            and move.state not in ("done", "cancel")
            and not move.move_line_ids.filtered(
                lambda line: line.quantity_product_uom > 0
            )
        )
        if unreserved:
            raise UserError(
                self.env._(
                    "Cannot validate the putaway %(picking)s: reserve, then scan "
                    "the pallets of these products first: %(products)s.",
                    picking=self.name,
                    products=", ".join(unreserved.product_id.mapped("display_name")),
                )
            )
        exempt = self._wms_putaway_exempt_lines()
        shortages = self._wms_short_announced_pallets(exempt.product_id)
        withheld = exempt.filtered(lambda line: line.product_id in shortages)
        exempt -= withheld
        # « Scanner indisponible » déclaré : la palette et l'emplacement saisis
        # sur la ligne comptent comme lus. La palette reste exigée, et le colis
        # de destination doit toujours être elle.
        declared = bool(self.wms_scanner_unavailable_datetime)
        unscanned = self.move_line_ids.filtered(
            lambda line: line.quantity_product_uom > 0
            and line not in exempt
            and not (
                line._wms_putaway_pallet()
                # Le stock part dans le colis de destination : ce doit être la
                # palette scannée elle-même. Vide, la palette serait dépaquetée
                # à l'arrivée.
                and line.result_package_id == line._wms_putaway_pallet()
                and (
                    declared
                    or (
                        line.wms_scan_package_id == line._wms_putaway_pallet()
                        and line.wms_scan_location_dest_id == line.location_dest_id
                    )
                )
            )
        )
        # La déclaration ne lève pas le refus d'une palette en plus quand une
        # palette annoncée du même article est comptée en deçà du listing.
        held = (
            withheld.filtered(lambda line: line.quantity_product_uom > 0)
            if declared
            else unscanned & withheld
        )
        if held:
            raise AccessError(
                self.env._(
                    "Cannot validate the putaway %(picking)s: an announced pallet of "
                    "the same product as its extra pallets is counted short of the "
                    "listing (%(shortages)s). The extra pallets have no package to "
                    "scan before validation: have a stock manager validate.",
                    picking=self.name,
                    shortages="; ".join(
                        "%s: %s"
                        % (
                            product.display_name,
                            ", ".join(shortages[product].mapped("name")),
                        )
                        for product in held.product_id
                    ),
                )
            )
        if unscanned:
            raise UserError(
                self.env._(
                    "Cannot validate the putaway %(picking)s: scan the pallet, then "
                    "its destination location, on the scan screen for these "
                    "lines: %(lines)s.",
                    picking=self.name,
                    lines=", ".join(
                        "%s → %s"
                        % (
                            line._wms_putaway_pallet().name
                            or line.product_id.display_name,
                            line.location_dest_id.display_name,
                        )
                        for line in unscanned
                    ),
                )
            )

    def _wms_check_loading_discrepancies(self):
        """INV-130 : zéro écart non traité, sinon pas de BL définitif.

        La garde ne fait que *lire*, et c'est délibéré. Une validation qui
        lève annule tout ce qu'elle a écrit : la transaction est défaite,
        donc des écarts créés dans cette branche n'existeraient nulle part
        après le refus, et le coordinateur ne trouverait rien à traiter. La
        comparaison est donc recalculée en mémoire à chaque tentative et
        confrontée aux seules acceptations déjà enregistrées ; la
        matérialisation des écarts appartient à
        ``action_wms_loading_control`` — l'écran de contrôle — et à la
        validation qui aboutit.
        """
        self.ensure_one()
        if not self._wms_loading_reference():
            return
        expected = self._wms_compare_loading()
        accepted_keys = {
            gap._wms_match_key()
            for gap in self.wms_loading_discrepancy_ids.filtered(
                lambda gap: gap.state == "accepted"
            )
        }
        blocking = [
            vals
            for vals in expected
            if self.env["wms.loading.discrepancy"]._wms_key_of(vals)
            not in accepted_keys
        ]
        if not blocking:
            # Plus rien ne bloque : on peut écrire sans perdre la trace —
            # les acceptations restent, les écarts corrigés sont clos.
            self._wms_refresh_loading_discrepancies()
            return
        line = " • %(dimension)s — demandé : %(requested)s / chargé : %(loaded)s"
        detail = "\n".join(
            line
            % {
                "dimension": _DIMENSION_LABELS.get(
                    vals["dimension"], vals["dimension"]
                ),
                "requested": self._wms_gap_display_value(
                    vals["dimension"], vals.get("requested_value")
                ),
                "loaded": self._wms_gap_display_value(
                    vals["dimension"], vals.get("loaded_value")
                ),
            }
            for vals in blocking
        )
        raise UserError(
            _(
                "Contrôle au chargement du bon de sortie '%(picking)s' : "
                "%(count)s écart(s) entre la demande %(request)s et le "
                "chargement.\n\n%(detail)s\n\n"
                "Un bon de livraison définitif ne peut pas être validé sans "
                "traitement de l'anomalie : corrigez le chargement, ou ouvrez "
                "« Contrôle au chargement » pour faire accepter chaque écart, "
                "avec un motif, "
                "par le coordinateur logistique.",
                picking=self.name,
                count=len(blocking),
                request=self.wms_outbound_request_id.name or "—",
                detail=detail,
            )
        )

    # ------------------------------------------------------------------
    # Le moteur de comparaison
    # ------------------------------------------------------------------
    def _wms_loading_reference(self):
        """La demande contre laquelle ce chargement se compare, ou rien."""
        self.ensure_one()
        request = self.wms_outbound_request_id
        if not request or request.state == "cancel":
            return self.env["wms.outbound.request"]
        if request.picking_id == self:
            return request
        if (
            self._wms_backorders_without_asking()
            and request.picking_id in self._wms_backorder_parents()
        ):
            # Le reliquat d'une sortie 3PL se compare au reste de la demande
            # (CDC v3 §7.2, décision du 17/11). Une copie du bon, ou le
            # reliquat hors 3PL, reste hors contrôle.
            return request
        return self.env["wms.outbound.request"]

    def _wms_preparation_started(self):
        """Une palette scannée, même depuis retirée : le chargement a commencé.
        La modification urgente de la demande est alors refusée, l'écart se
        traite au contrôle au chargement (décision du 9 octobre 2026)."""
        self.ensure_one()
        return (
            super()._wms_preparation_started()
            or bool(self.wms_first_scan_datetime)
            or any(
                line.barcode_scanned or line.barcode_scan_state == "done_forced"
                for line in self.move_line_ids
            )
        )

    def _wms_refresh_loading_discrepancies(self):
        """Recalculer les écarts et renvoyer ceux qui restent à traiter.

        Réconciliation plutôt que remise à zéro : un écart déjà accepté doit
        garder son motif et son auteur, et un écart qui a disparu doit rester
        visible comme corrigé. C'est ici que « traité » prend ses deux sens —
        accepté, ou corrigé.
        """
        open_gaps = self.env["wms.loading.discrepancy"]
        for picking in self:
            open_gaps |= picking._wms_refresh_one()
        return open_gaps

    def _wms_refresh_one(self):
        self.ensure_one()
        model = self.env["wms.loading.discrepancy"]
        live = self.wms_loading_discrepancy_ids.filtered(
            lambda gap: gap.state in ("open", "accepted")
        )
        expected = self._wms_compare_loading()
        expected_by_key = {model._wms_key_of(vals): vals for vals in expected}
        stale = live.filtered(
            lambda gap: gap._wms_match_key() not in expected_by_key
        )
        if stale:
            # `sudo` : constater un écart est un acte du système, pas de
            # l'utilisateur — le cariste qui valide n'a pas, et ne doit pas
            # avoir, le droit de créer ou de clore un écart à la main
            # (ir.access.csv : aucune permission de création, pour personne).
            stale.sudo()._wms_mark_resolved()
        known = {gap._wms_match_key() for gap in (live - stale)}
        new_vals = [
            vals for key, vals in expected_by_key.items() if key not in known
        ]
        if new_vals:
            # Le contexte reste celui de l'appelant : ni une décision ni son
            # motif ne viennent d'un ``default_<champ>`` ou d'un
            # ``ir.default``, l'écart naît à décider.
            decision_fields = _DECISION_FIELDS | {"acceptance_reason"}
            created = without_defaults(
                model.sudo()._wms_internal(), decision_fields
            ).create(with_code_defaults(model, new_vals, decision_fields))
            for gap in created:
                _logger.info(
                    "loading discrepancy detected on %s: %s | requested=%s "
                    "loaded=%s",
                    self.name,
                    gap.dimension,
                    gap.requested_value,
                    gap.loaded_value,
                )
        return self.wms_loading_discrepancy_ids.filtered(
            lambda gap: gap.state == "open"
        )

    def _wms_compare_loading(self):
        """Les écarts que ce chargement présente, sous forme de vals."""
        self.ensure_one()
        request = self._wms_loading_reference()
        if not request:
            return []
        found = []
        matched = self.env["stock.move"]
        lines = self._wms_request_lines(request)
        owed = None if request.picking_id == self else self._wms_lines_owed(lines)
        for line, moves in self._wms_line_moves(lines, owed=owed).items():
            matched |= moves
            if (
                owed is not None
                and not moves
                and line.product_id.uom_id.is_zero(owed[line])
            ):
                # Un reliquat ne doit rien d'une ligne livrée ou dont le reste
                # a été abandonné ; une ligne qui lui doit encore et qu'aucun
                # mouvement ne sert manque au chargement.
                continue
            found.extend(self._wms_compare_line(line, moves))
        # Un mouvement qu'aucune ligne de la demande ne réclame : de la
        # marchandise que le client n'a pas demandée s'apprête à sortir.
        for move in self.move_ids - matched:
            if move.state == "cancel" or move.product_id.uom_id.is_zero(
                move.product_uom_qty
            ):
                continue
            found.append(
                self._wms_gap_vals(
                    "product",
                    requested=_("aucune ligne de la demande"),
                    loaded=move.product_id.display_name,
                    move=move,
                    product=move.product_id,
                )
            )
        return found

    def _wms_compare_line(self, line, moves):
        """Les six dimensions du contrôle, pour une ligne de la demande et ses
        mouvements sur ce bon. Sur un reliquat, la ligne ne demande que ce que
        les bons précédents n'ont pas livré (``_wms_line_owed``)."""
        self.ensure_one()
        requested_qty = self._wms_line_owed(line)
        live = moves.filtered(lambda move: move.state != "cancel")
        if not live:
            # Sortie validée : le mouvement entier attend au reliquat.
            if self.state == "done" and (
                line.product_id.uom_id.compare(
                    self._wms_backordered_qty(line, moves, 0.0), requested_qty
                )
                >= 0
            ):
                return []
            # La ligne demandée n'est pas chargée du tout.
            return [
                self._wms_gap_vals(
                    "quantity",
                    requested=self._wms_fmt_qty(requested_qty),
                    loaded="0",
                    line=line,
                    product=line.product_id,
                )
            ]
        move = live[:1]
        found = []
        # Seules les lignes que la validation fait sortir sont chargées : une
        # ligne réservée que personne n'a prise disparaît à la validation
        # (``_wms_leaving_lines``).
        move_lines = live.move_line_ids & self._wms_leaving_lines()
        uom = move.product_id.uom_id
        loaded_qty = sum(move_line._wms_loaded_qty() for move_line in move_lines)
        pallet_by_package = self._wms_pallet_by_package(move_lines)
        # CDC v3 §7.2 : le manque que le reliquat reprend n'est pas un écart.
        backordered = uom.compare(loaded_qty, requested_qty) < 0 and (
            uom.compare(
                self._wms_backordered_qty(line, live, loaded_qty),
                requested_qty - loaded_qty,
            )
            >= 0
        )

        # 1. Article.
        if move.product_id != line.product_id:
            found.append(
                self._wms_gap_vals(
                    "product",
                    requested=line.product_id.display_name,
                    loaded=move.product_id.display_name,
                    line=line,
                    move=move,
                    product=line.product_id,
                )
            )
        # Rien de chargé : la ligne entière attend au reliquat.
        if backordered and uom.is_zero(loaded_qty):
            return found

        # 2. Quantité — demandé contre chargé, hors manque reporté.
        if uom.compare(loaded_qty, requested_qty) and not backordered:
            found.append(
                self._wms_gap_vals(
                    "quantity",
                    requested=self._wms_fmt_qty(requested_qty),
                    loaded=self._wms_fmt_qty(loaded_qty),
                    line=line,
                    move=move,
                    product=line.product_id,
                )
            )

        # 3. Lot — la dimension que le scan seul laissait passer (FLOW-091).
        requested_lot = line.lot_id.name or line.lot_name
        if requested_lot:
            loaded_lots = sorted(
                {name for name in move_lines.mapped("lot_id.name") if name}
            )
            if loaded_lots != [requested_lot]:
                found.append(
                    self._wms_gap_vals(
                        "lot",
                        requested=requested_lot,
                        loaded=", ".join(loaded_lots) or _("aucun lot"),
                        line=line,
                        move=move,
                        product=line.product_id,
                    )
                )

        # 4. DLC — absente des deux côtés, ce n'est pas un écart.
        if line.expiry_date:
            loaded_dates = sorted(
                {
                    fields.Date.to_string(value)
                    for value in (
                        self._wms_move_line_expiry(move_line, pallet_by_package)
                        for move_line in move_lines
                    )
                    if value
                }
            )
            requested_date = fields.Date.to_string(line.expiry_date)
            if loaded_dates != [requested_date]:
                found.append(
                    self._wms_gap_vals(
                        "expiry",
                        requested=requested_date,
                        loaded=", ".join(loaded_dates) or _("aucune DLC"),
                        line=line,
                        move=move,
                        product=line.product_id,
                    )
                )

        # 5. Cartons — chargé contre tracé sur palette.
        traced_qty = sum(
            move_line._wms_loaded_qty()
            for move_line in move_lines
            if pallet_by_package.get(move_line.package_id.id)
        )
        if uom.compare(traced_qty, loaded_qty):
            found.append(
                self._wms_gap_vals(
                    "carton",
                    requested=self._wms_fmt_qty(loaded_qty),
                    loaded=self._wms_fmt_qty(traced_qty),
                    line=line,
                    move=move,
                    product=line.product_id,
                )
            )

        # 6. Palettes. La proposition vaut pour la ligne entière : moins de
        # palettes que proposé n'est pas un écart quand un reliquat reprend le
        # manque, ni sur un reliquat qui charge tout le reste dû. Un reliquat
        # court dont le manque n'est pas reporté garde l'écart de palettes.
        fewer_allowed = backordered or (
            line.request_id.picking_id != self
            and uom.compare(loaded_qty, requested_qty) >= 0
        )
        found.extend(
            self._wms_compare_pallets(
                line, move, move_lines, pallet_by_package, fewer_allowed=fewer_allowed
            )
        )
        return found

    def _wms_compare_pallets(
        self, line, move, move_lines, pallet_by_package, fewer_allowed=False
    ):
        """La palette nommée par le client, sinon le compte de palettes : moins
        de palettes que proposé n'en est pas un écart quand ``fewer_allowed``."""
        self.ensure_one()
        # Dédoublonné : deux lignes de mouvement peuvent sortir du même colis
        # (deux lots d'une même palette). Les compter deux fois ferait
        # apparaître un écart de palettes là où il n'y en a pas.
        loaded_pallets = self.env["wms.pallet"].browse(
            sorted(
                {
                    pallet.id
                    for pallet in (
                        pallet_by_package.get(move_line.package_id.id)
                        for move_line in move_lines
                    )
                    if pallet
                }
            )
        )
        if line.pallet_id:
            # Palette résolue à l'import, par son nom ou la référence du
            # client : on compare la palette elle-même, pas le texte du fichier.
            # Toute autre palette chargée sur la ligne est un écart : le scan
            # de sortie accepte une palette libre de l'article.
            if loaded_pallets != line.pallet_id:
                return [
                    self._wms_gap_vals(
                        "pallet",
                        requested=line.pallet_id.name,
                        loaded=", ".join(sorted(loaded_pallets.mapped("name")))
                        or _("aucune palette"),
                        line=line,
                        move=move,
                        product=line.product_id,
                    )
                ]
            return []
        named = (line.pallet_ref or "").strip()
        if named:
            references = set(loaded_pallets.mapped("name")) | set(
                reference
                for reference in loaded_pallets.mapped("barcode")
                if reference
            )
            if named not in references:
                return [
                    self._wms_gap_vals(
                        "pallet",
                        requested=named,
                        loaded=", ".join(sorted(loaded_pallets.mapped("name")))
                        or _("aucune palette"),
                        line=line,
                        move=move,
                        product=line.product_id,
                    )
                ]
            return []
        requested_count = len(line.proposed_pallet_ids)
        loaded_count = len(loaded_pallets)
        if (
            requested_count
            and requested_count != loaded_count
            and not (fewer_allowed and loaded_count < requested_count)
        ):
            return [
                self._wms_gap_vals(
                    "pallet",
                    requested=str(requested_count),
                    loaded=str(loaded_count),
                    line=line,
                    move=move,
                    product=line.product_id,
                )
            ]
        return []

    # ------------------------------------------------------------------
    # Lectures élémentaires
    # ------------------------------------------------------------------
    def _wms_backordered_qty(self, line, moves, loaded_qty):
        """Ce que le reliquat de cette sortie 3PL reprend de la ligne de la
        demande, dans l'unité de l'article : le reste de ses mouvements que la
        validation reportera, ou, la sortie validée, le reste de la ligne
        parti au reliquat. Zéro quand le reste est abandonné : type
        « Jamais », « Pas de reliquat » d'Odoo ou de l'écran de scan."""
        self.ensure_one()
        if not self._wms_backorders_without_asking():
            return 0.0
        if self.state == "done":
            return self._wms_line_rest(line) if self._wms_rest_backordered(line) else 0.0
        backorder_mode = self.picking_type_id.create_backorder
        not_to_backorder = self.env.context.get("picking_ids_not_to_backorder") or []
        if (
            backorder_mode == "never"
            or self.env.context.get("cancel_backorder")
            or (self.id in not_to_backorder and backorder_mode != "always")
            or "skip_backorder" in moves.mapped("barcode_backorder_action")
        ):
            return 0.0
        return sum(moves.mapped("product_qty")) - loaded_qty

    def _wms_backorder_chain(self):
        """Les reliquats de cette sortie, et ceux de ses reliquats."""
        self.ensure_one()
        chain = self.env["stock.picking"]
        todo = self.backorder_ids
        while todo:
            chain |= todo
            todo = todo.backorder_ids - chain
        return chain

    def _wms_backorder_parents(self):
        """Les bons dont celui-ci est le reliquat, de proche en proche."""
        self.ensure_one()
        ancestors = self.env["stock.picking"]
        parent = self.backorder_id
        while parent and parent != self and parent not in ancestors:
            ancestors |= parent
            parent = parent.backorder_id
        return ancestors

    def _wms_request_lines(self, request):
        """Les lignes de la demande que le chargement doit servir."""
        return request.line_ids.filtered(
            lambda line: line.state == "accepted" and line.quantity > 0
        )

    def _wms_line_moves(self, lines, owed=None):
        """Ligne de la demande → ses mouvements sur ce bon, tous états.

        Sur le bon d'origine, le mouvement que la demande a généré, seul.
        Sur un reliquat, Odoo a reporté le reste sur un mouvement neuf sans
        lien vers l'ancien (``stock.move._split``) : il garde l'article, le
        lot et la palette imposés de la ligne, qui le rattachent à elle.
        Seule une ligne qui doit encore à ce bon (``owed``, sinon
        ``_wms_lines_owed``) reçoit un tel mouvement : celle dont le reste a
        été abandonné ne doit plus rien. Chaque mouvement ne revient qu'à une
        ligne.
        """
        self.ensure_one()
        result = {line: self.env["stock.move"] for line in lines}
        if lines[:1].request_id.picking_id == self:
            for line in lines:
                result[line] = line.move_id & self.move_ids
            return result
        if owed is None:
            owed = self._wms_lines_owed(lines)
        free = self.move_ids
        for line in lines:
            result[line] = line.move_id & free
            free -= result[line]
        for move in free:
            owing = [
                line
                for line in lines
                if line.product_id == move.product_id
                and not line.product_id.uom_id.is_zero(owed[line])
            ]
            # Le lot ou la palette imposés levés sur le mouvement, l'article
            # seul le rattache : l'écart de lot reste à la comparaison.
            owner_line = next(
                (
                    line
                    for line in owing
                    if line.lot_id == move.restrict_lot_id
                    and line.pallet_id == move.wms_restrict_pallet_id
                ),
                owing[0] if owing else None,
            )
            if owner_line:
                result[owner_line] |= move
        return result

    def _wms_lines_owed(self, lines):
        """Ligne de la demande → ce que ce bon en doit, dans l'unité de
        l'article : la demande, moins ce que les bons précédents de la chaîne
        des reliquats en ont livré ; rien quand l'un d'eux a abandonné le
        reste de la ligne (« Pas de reliquat » de l'écran de scan), ni quand
        la ligne n'y avait plus de mouvement et qu'aucun n'en est parti au
        reliquat (``_wms_line_reaches``). La chaîne se parcourt une fois, de la
        sortie d'origine à ce bon."""
        self.ensure_one()
        owed = {line: line.quantity for line in lines}
        origin = lines[:1].request_id.picking_id
        if origin == self:
            return owed
        chain = list(reversed(self._wms_backorder_parents()))
        if origin in chain:
            chain = chain[chain.index(origin) :]
        for picking in chain:
            moves = picking._wms_line_moves(lines, owed=dict(owed))
            later_moves = picking._wms_backorder_chain().move_ids
            for line in lines:
                if "skip_backorder" in moves[line].mapped("barcode_backorder_action"):
                    owed[line] = 0.0
                    continue
                if not moves[line].filtered(
                    lambda move: move.state != "cancel"
                ) and not self._wms_line_reaches(line, later_moves):
                    # Le mouvement de la ligne retiré de ce bon : rien n'en
                    # est parti au reliquat.
                    owed[line] = 0.0
                    continue
                uom = line.product_id.uom_id
                delivered = sum(
                    move.uom_id._compute_quantity(move.quantity, uom)
                    for move in moves[line]
                    if move.state == "done"
                )
                owed[line] = max(owed[line] - delivered, 0.0)
        return owed

    @api.model
    def _wms_line_reaches(self, line, moves):
        """Un bon validé sans mouvement de la ligne : son mouvement entier est
        parti au reliquat (Odoo y déplace le mouvement que personne n'a pris)
        quand ``moves``, ceux des reliquats, le portent encore, ou un
        mouvement du même article, lot et palette imposés."""
        return bool(line.move_id & moves) or any(
            move.product_id == line.product_id
            and move.restrict_lot_id == line.lot_id
            and move.wms_restrict_pallet_id == line.pallet_id
            for move in moves
        )

    def _wms_line_owed(self, line):
        """Ce que ce bon doit de la ligne (``_wms_lines_owed``)."""
        self.ensure_one()
        if line.request_id.picking_id == self:
            return line.quantity
        return self._wms_lines_owed(self._wms_request_lines(line.request_id))[line]

    def _wms_line_rest(self, line):
        """Sortie validée : ce que la validation a retiré de la ligne. Odoo
        réduit la demande du mouvement à ce qui est sorti et reporte le reste
        sur un mouvement neuf (``stock.move._split``) ; un mouvement que
        personne n'a pris part entier."""
        self.ensure_one()
        lines = self._wms_request_lines(line.request_id)
        kept = self._wms_line_moves(lines)[line].filtered(
            lambda move: move.state != "cancel"
        )
        return max(self._wms_line_owed(line) - sum(kept.mapped("product_qty")), 0.0)

    def _wms_rest_backordered(self, line):
        """Sortie validée : le reste de la ligne attend sur un reliquat.

        Le mouvement reporté n'a aucun lien vers celui d'origine : la preuve
        est la conservation, ligne par ligne. Les mouvements que la chaîne des
        reliquats rattache à la ligne (``_wms_line_moves``), quel que soit leur
        état depuis, totalisent ce qui en est parti au reliquat ; ils doivent
        couvrir son reste. Le reliquat d'une autre ligne du même article ne la
        couvre jamais.
        """
        self.ensure_one()
        lines = self._wms_request_lines(line.request_id)
        if "skip_backorder" in self._wms_line_moves(lines)[line].mapped(
            "barcode_backorder_action"
        ):
            return False
        backordered = sum(
            sum(backorder._wms_line_moves(lines)[line].mapped("product_qty"))
            for backorder in self._wms_backorder_chain()
        )
        if not backordered:
            return False
        return (
            line.product_id.uom_id.compare(backordered, self._wms_line_rest(line))
            >= 0
        )

    def _wms_pallet_by_package(self, move_lines):
        """Colis source → palette. Le colis source est la palette d'origine.

        Une palette tient exactement un colis (INV-002) : ``package_id``
        isole donc déjà ses quants, et il n'y a pas d'ambiguïté à remonter du
        colis vers la palette.
        """
        self.ensure_one()
        packages = move_lines.mapped("package_id")
        if not packages:
            return {}
        pallets = self.env["wms.pallet"].search(
            [("package_id", "in", packages.ids)]
        )
        return {pallet.package_id.id: pallet for pallet in pallets}

    def _wms_move_line_expiry(self, move_line, pallet_by_package):
        """La DLC d'une ligne chargée — depuis la palette, jamais le lot Odoo.

        ``_wms_lot_expiry`` (wms_reports, bon de livraison) est la lecture déjà
        opposable, bornée à la palette d'où sortent les cartons. On la
        réutilise plutôt que d'en écrire une seconde : deux lectures de la
        même DLC finiraient par imprimer une date et bloquer sur une autre.
        """
        self.ensure_one()
        if move_line.lot_id:
            expiry = self._wms_lot_expiry(move_line.lot_id, move_line.package_id)
            if expiry:
                return expiry
        pallet = pallet_by_package.get(move_line.package_id.id)
        return pallet.expiry_date if pallet else False

    def _wms_gap_vals(
        self, dimension, requested, loaded, line=None, move=None, product=None
    ):
        self.ensure_one()
        return {
            "picking_id": self.id,
            "request_id": self.wms_outbound_request_id.id,
            "request_line_id": line.id if line else False,
            "move_id": move.id if move else False,
            "product_id": product.id if product else False,
            "dimension": dimension,
            "requested_value": requested,
            "loaded_value": loaded,
        }

    @api.model
    def _wms_gap_display_value(self, dimension, value):
        """Une valeur d'écart telle qu'on la montre : une DLC au format de la langue.

        L'écart enregistré garde la date ISO, car elle entre dans son identité
        (``_wms_match_key``) : formatée à l'enregistrement, une acceptation
        ne couvrirait plus le même écart relu dans une autre langue. Seul
        l'affichage la formate ; un texte qui n'est pas une date (« aucune
        DLC ») passe tel quel.
        """
        if not value:
            return "—"
        if dimension != "expiry":
            return value
        shown = []
        for part in value.split(", "):
            try:
                shown.append(format_date(self.env, fields.Date.to_date(part)))
            except ValueError:
                shown.append(part)
        return ", ".join(shown)

    def _wms_fmt_qty(self, quantity):
        """Un nombre de cartons se lit en entier quand il en est un."""
        value = float(quantity or 0.0)
        if value.is_integer():
            return str(int(value))
        return ("%.2f" % value).rstrip("0").rstrip(".")

    # ------------------------------------------------------------------
    # Écran de contrôle et répercussion sur le BL
    # ------------------------------------------------------------------
    def action_wms_loading_control(self):
        """Lancer la comparaison et ouvrir la liste des écarts.

        Sans écart à traiter (aucun, ou tous corrigés ou acceptés), le bon
        reste affiché : une notification, puis la fermeture d'action, que le
        client web suit en rechargeant la fiche (recette MKZ du 29 octobre
        2026 : la liste vide faisait quitter le bon).
        """
        self.ensure_one()
        request = self._wms_loading_reference()
        if not request:
            raise UserError(
                _(
                    "Le bon de sortie %s n'est rattaché à aucune demande de "
                    "sortie client : il n'y a rien à quoi comparer le "
                    "chargement.",
                    self.name,
                )
            )
        if not self._wms_refresh_loading_discrepancies():
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": _("Loading control"),
                    "message": _(
                        "No loading discrepancy left to handle on %(picking)s "
                        "against request %(request)s.",
                        picking=self.name,
                        request=request.name,
                    ),
                    "type": "success",
                    "sticky": False,
                    "next": {"type": "ir.actions.act_window_close"},
                },
            }
        return {
            "type": "ir.actions.act_window",
            "name": _("Contrôle au chargement"),
            "res_model": "wms.loading.discrepancy",
            "view_mode": "list,form",
            "domain": [("picking_id", "=", self.id)],
            "context": {"default_picking_id": self.id},
        }

    def _wms_accepted_loading_discrepancies(self):
        """Les écarts acceptés, pour le BL (INV-131).

        Le document porte le chargé — c'est déjà le cas, la colonne « Qté
        faite » du bon de livraison étant la quantité réellement sortie. Ce qu'il lui
        manquait, c'est de dire *qu'un écart a été accepté* : masquer la
        décision rendrait le document exact et pourtant trompeur.
        """
        self.ensure_one()
        return self.wms_loading_discrepancy_ids.filtered(
            lambda gap: gap.state == "accepted"
        )

    def _wms_discrepancy_dimension_label(self, dimension):
        return _DIMENSION_LABELS.get(dimension, dimension)

    # ── Relevé quotidien des sorties bloquées faute de scan ──────
    # Le scan bloquant n'informe que l'opérateur qui tente de valider : le
    # relevé informe le coordinateur logistique, seul habilité à accepter un
    # écart. Il porte sur l'état des sorties, pas sur les tentatives, qu'aucune
    # trace ne survit à leur annulation.
    _WMS_UNSCANNED_DIGEST_GROUP = "wms_security.group_coordinateur_logistique"
    # Destinataires réglés dans les paramètres d'Inventaire (ids res.partner
    # séparés par des virgules) ; vide, le groupe ci-dessus reçoit le relevé.
    _WMS_UNSCANNED_RECIPIENTS_PARAM = "wms_scan_enforce.unscanned_recipient_ids"

    @api.model
    def _wms_unscanned_pickings(self):
        """Sorties prêtes, attendues avant ce jour, dont des lignes restent à
        scanner, des sociétés logistiques 3PL."""
        pickings = self.search(
            [
                ("picking_type_code", "=", "outgoing"),
                ("company_id.wms_3pl", "=", True),
                ("picking_type_id.wms_scan_required", "=", True),
                ("state", "=", "assigned"),
                ("scheduled_date", "<", fields.Datetime.now()),
                # Pas de préfiltre sur la marque : une ligne « terminée » hors
                # de la règle armée reste à scanner (tâche 462).
            ],
            order="scheduled_date, id",
        )
        # Même critère que la garde de validation (_wms_check_scan_points).
        return pickings.filtered(
            lambda picking: picking.move_line_ids.filtered(
                lambda line: line._wms_scan_pending(picking)
            )
        )

    @api.model
    def _wms_unscanned_internal_partners(self, partners):
        """Les contacts d'utilisateurs internes actifs, et d'eux seuls.

        Le relevé nomme les sorties de tous les clients : il ne part ni à un
        contact sans utilisateur, ni à un contact du portail, ni à un contact
        qu'un utilisateur du portail partage avec un utilisateur interne.
        """
        # Lus en superutilisateur, et sur les seuls utilisateurs actifs quel que
        # soit le contexte : un utilisateur du portail que l'appelant ne peut
        # pas lire ne doit pas faire passer son contact pour interne.
        internal = partners.sudo().with_context(active_test=True).filtered(
            lambda partner: partner.user_ids
            and not any(user.share for user in partner.user_ids)
        )
        return partners.browse(internal.ids)

    @api.model
    def _wms_unscanned_configured_recipients(self):
        """Les destinataires réglés du relevé, réduits aux contacts internes.

        Un contact externe trouvé dans la valeur enregistrée (posée à la main,
        ou dont l'utilisateur a changé depuis) est écarté et journalisé.
        """
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(self._WMS_UNSCANNED_RECIPIENTS_PARAM, "")
            or ""
        )
        ids = [
            int(tok)
            for tok in raw.replace(";", ",").split(",")
            if tok.strip().isdigit()
        ]
        partners = self.env["res.partner"].browse(ids).exists()
        internal = self._wms_unscanned_internal_partners(partners)
        skipped = partners - internal
        if skipped:
            # En superutilisateur : le nom d'un contact d'une autre société
            # reste lisible au journal.
            _logger.warning(
                "wms_scan_enforce: digest of unscanned outbound transfers not "
                "sent to %s, who are not contacts of internal users only",
                ", ".join(skipped.sudo().mapped("display_name")),
            )
        return internal

    @api.model
    def _wms_unscanned_company_partners(self, partners):
        """Ceux des contacts dont tous les utilisateurs actifs sont autorisés
        sur la société courante (``env.company``) : seuls à lire son relevé ;
        un contact partagé avec un utilisateur d'une autre société en est
        exclu."""
        company = self.env.company
        allowed = partners.sudo().with_context(active_test=True).filtered(
            lambda partner: partner.user_ids
            and all(company in user.company_ids for user in partner.user_ids)
        )
        return partners.browse(allowed.ids)

    @api.model
    def _wms_unscanned_recipients(self):
        """Les destinataires réglés ; sans réglage valable, les membres du
        groupe dotés d'une adresse ; à défaut, la société. Les uns et les
        autres autorisés sur la société courante."""
        configured = self._wms_unscanned_configured_recipients()
        allowed = self._wms_unscanned_company_partners(configured)
        if configured - allowed:
            _logger.info(
                "wms_scan_enforce: digest of %s not sent to %s, who are not "
                "allowed on this company",
                self.env.company.name,
                ", ".join((configured - allowed).sudo().mapped("display_name")),
            )
        if allowed:
            return allowed
        group = self.env.ref(
            self._WMS_UNSCANNED_DIGEST_GROUP, raise_if_not_found=False
        )
        company = self.env.company
        partners = self.env["res.partner"]
        if group:
            partners = group.sudo().user_ids.filtered(
                lambda user: user.active and company in user.company_ids
            ).partner_id.filtered("email")
            # Un contact partagé avec un utilisateur d'une autre société, non.
            partners = self._wms_unscanned_company_partners(partners)
        return partners or company.partner_id

    @api.model
    def _cron_wms_unscanned_digest(self):
        """Un relevé par société : une tâche planifiée voit les sorties de
        toutes, et chacune ne s'adresse qu'aux siens."""
        mails = self.env["mail.mail"]
        pickings_by_company = self._wms_unscanned_pickings().grouped("company_id")
        for company, pickings in pickings_by_company.items():
            mails |= self.with_company(company)._wms_unscanned_digest(pickings)
        return mails

    @api.model
    def _wms_unscanned_digest(self, pickings):
        """Le relevé des sorties ``pickings``, d'une seule société."""
        rows = Markup("").join(
            Markup("<li>%s — %s — %s</li>")
            % (
                picking.name,
                picking.partner_id.display_name or "",
                fields.Datetime.to_string(picking.scheduled_date),
            )
            for picking in pickings
        )
        return self.env["mail.mail"].sudo().create(
            {
                "subject": _("Sorties bloquées faute de scan : %s", len(pickings)),
                "body_html": Markup("<p>%s</p><ul>%s</ul>")
                % (
                    _(
                        "Ces sorties prêtes et attendues ne peuvent pas être "
                        "validées : des lignes n'ont pas été scannées."
                    ),
                    rows,
                ),
                "recipient_ids": [(6, 0, self._wms_unscanned_recipients().ids)],
                "auto_delete": False,
            }
        )
