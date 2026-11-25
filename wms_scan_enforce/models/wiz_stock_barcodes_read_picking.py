# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from collections import defaultdict

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.misc import formatLang
from odoo.tools.translate import get_translation

from odoo.addons.wms_outbound_request.models.security import (
    with_code_defaults,
    without_defaults,
)

from .stock_move_line import (
    PalletOverCountError,
    check_forced,
    line_note_values,
    mark_counts_on,
    post_forced_notes,
    issue_root_scan_report,
    with_issue_root_scan,
    with_scan_mark_guard,
    wms_scan_armed,
)


def _exit_lines(pickings):
    """Les lignes des bons et de leurs mouvements."""
    return pickings.move_line_ids | pickings.move_ids.move_line_ids


# La palette et l'emplacement lus par l'écran au rangement ne s'écrivent que
# par le scan : capacité privée, non sérialisable, qu'un appel RPC ne peut pas
# forger.
_SCAN_EVIDENCE_GUARD = object()
_SCAN_EVIDENCE_GUARD_KEY = "_wms_scan_enforce_scan_evidence_guard"
_SCAN_EVIDENCE_FIELDS = ("wms_scanned_package_id", "wms_scanned_location_dest_id")
# Le rappel de rangement suit un enregistrement réussi : OCA y jouerait la
# cloche du succès. Même capacité privée que la garde ci-dessus.
_REMINDER_SOUND = object()
_REMINDER_SOUND_KEY = "_wms_scan_enforce_putaway_reminder_sound"
# Un scan qui complète l'écran l'enregistre dans le même appel (confirmation
# automatique) : la lecture et l'enregistrement sonneraient chacun. Les sons
# du scan sont retenus ici ; un seul part si une confirmation a eu lieu,
# sinon ils repartent tels quels, dans leur ordre.
_SOUND_BUFFER_KEY = "_wms_scan_enforce_sound_buffer"


class _SoundBuffer:
    """Les sons retenus pendant un scan, si le scan a confirmé l'écran, et
    s'il a posé la preuve de la destination (``destination_scanned``) ; une
    instance ne se forge pas par RPC."""

    __slots__ = ("confirmed", "destination_scanned", "sounds")

    def __init__(self):
        self.confirmed = False
        self.destination_scanned = False
        self.sounds = []


# Ce que le scan d'une palette pose sur l'écran (``set_info_from_quants``).
_QUANT_SCAN_FIELDS = (
    "product_id",
    "product_uom_id",
    "lot_id",
    "package_id",
    "result_package_id",
    "owner_id",
    "location_id",
    "product_qty",
)

# The guided card that ``determine_todo_action`` (OCA) sets; a lot read during
# a package scan can switch it (``action_lot_scaned_post``).
_GUIDED_CARD_FIELDS = (
    "todo_line_id",
    "guided_location_id",
    "guided_location_dest_id",
    "guided_product_id",
    "guided_lot_id",
    "location_dest_id",
    "picking_product_qty",
    "picking_batch_product_qty",
    "visible_force_done",
)


def _many2one_id(value):
    if isinstance(value, models.BaseModel):
        return value.id or False
    return value or False


class WizStockBarcodesReadPicking(models.TransientModel):
    """À la sortie, une palette ne part en colis que si elle part entière.

    Le scan d'une palette (``set_info_from_quants`` de ``stock_barcodes``)
    pose son colis comme source et comme destination, avant que le magasinier
    n'ait saisi le nombre de cartons pris. Sortie en partie, la palette se
    retrouvait à deux endroits — une part chez le client, le reste dans
    l'allée — et Odoo 20 refusait la validation (tâche 105, décision du
    9 octobre 2026).

    À la sortie, un colis de destination qui contient du stock n'est donc
    jamais gardé tel quel : c'est la palette que le scan vient de poser, ou une
    palette d'une confirmation précédente. Le scan n'en pose plus, et l'écran
    n'en garde aucune d'une confirmation à l'autre, même verrouillée (cadenas
    de l'écran) : des cartons pris en partie n'entrent jamais dans une autre
    palette stockée. Un colis vide, créé pour l'expédition (« Créer un colis »)
    ou choisi à la main, reste sa destination, et le cadenas le garde d'une
    confirmation à l'autre.

    À chaque confirmation, la palette devient la destination de ses lignes si
    les lignes scannées de la sortie prennent tout son contenu, tous lots et
    articles confondus ; sinon aucune de ses lignes ne la garde : les cartons
    la quittent et le reste y demeure, à son emplacement, avec son lot et son
    propriétaire. Réceptions et transferts internes ne changent pas.

    À la sortie encore, une palette de l'article autre que celles réservées sur
    le bon avertit dès le scan et nomme les palettes réservées ; le scan ne
    s'applique qu'avec un motif, gardé sur la ligne qui prend la palette avec la
    palette remplacée, l'utilisateur et la date (décision du 11 octobre 2026).
    Le motif donné, la sortie suit son cours, sauf pour la palette d'un autre
    client que celui du bon : elle est refusée dès le scan, quel que soit le
    motif (ségrégation 3PL, règle dure).

    Sous le scan bloquant d'une sortie 3PL, la palette ne sort que lue d'un
    code : choisie à la main en saisie manuelle, la confirmation la refuse
    (décision de Rachid du 30 octobre 2026), comme le rangement.

    Au rangement armé, interne ou sur la réception, l'écran retient la palette
    et l'emplacement lus d'un code — jamais saisis — et la confirmation les
    note sur les lignes qu'elle prend, tant que ce sont encore la palette et la
    destination de l'écran. Un geste qui vaut le scan de la destination (un
    niveau résolu en position, une proposition prise) la note par
    ``_wms_note_scanned_destination``.
    """

    _inherit = "wiz.stock.barcodes.read.picking"

    wms_admissible_picks_html = fields.Html(
        string="Pallets to pick", compute="_compute_wms_admissible_picks_html"
    )

    @api.depends(
        "picking_id", "picking_id.move_line_ids.package_id",
        "picking_id.move_line_ids.location_id",
        "picking_id.move_line_ids.quantity",
        "picking_id.move_line_ids.qty_picked",
        "picking_id.move_line_ids.state",
        "picking_id.move_line_ids.wms_swap_approval_state",
        "picking_id.move_line_ids.wms_swap_replaced_package_id",
        "picking_id.move_line_ids.wms_issue_report_id",
        "picking_id.move_ids.qty_picked",
        "picking_id.wms_pallet_issue_report_ids.decision_ids",
        "picking_id.wms_pallet_issue_report_ids.return_proved_at",
    )
    def _compute_wms_admissible_picks_html(self):
        for wizard in self:
            wizard.wms_admissible_picks_html = False
            picking = wizard.picking_id
            if not picking or not picking._wms_exit_scan_required():
                continue
            lines = picking.move_line_ids.filtered(
                lambda line: line.package_id
                and line.state not in ("done", "cancel")
                and line.wms_swap_approval_state not in ("pending", "refused")
                and not line.wms_issue_report_id
                and line.uom_id.compare(line.quantity, line.qty_picked) > 0
            )
            photo_blocked, photo_picks, photo_statuses = (
                wizard._wms_photo_pick_projection(picking)
            )
            # A counted replacement consumes the named reserved pallet first.
            # Keep each credited carton on one original line when a package has
            # several lines (for example, several lots).
            substituted = defaultdict(float)
            blocked_origins = set()
            status_cards = list(photo_statuses)
            shown_statuses = set()
            for swap in picking.move_line_ids.filtered(
                lambda line: line.wms_swap_replaced_package_id
                and (
                    line.uom_id.compare(line.qty_picked, 0) > 0
                    or line.wms_swap_approval_state in ("pending", "refused")
                )
            ):
                if swap.wms_swap_approval_state in ("pending", "refused"):
                    key = (swap.move_id.id, swap.wms_swap_replaced_package_id.id)
                    blocked_origins.add(key)
                    status_key = (
                        *key, swap.package_id.id, swap.wms_swap_approval_state
                    )
                    if status_key not in shown_statuses:
                        shown_statuses.add(status_key)
                        message = (
                            _(
                                "Replacement awaiting approval. "
                                "Continue with another listed pallet."
                            )
                            if swap.wms_swap_approval_state == "pending"
                            else _(
                                "Replacement refused. "
                                "Correct its line before rescanning."
                            )
                        )
                        status_cards.append(Markup(
                            '<div class="wms_admissible_pick '
                            'wms_admissible_pick_{state}">'
                            '<strong>{original} → {replacement}</strong>'
                            '<div>{message}</div>'
                            '</div>'
                        ).format(
                            state=swap.wms_swap_approval_state,
                            original=swap.wms_swap_replaced_package_id.name,
                            replacement=swap.package_id.name,
                            message=message,
                        ))
                    continue
                candidates = lines.filtered(
                    lambda line: line.move_id == swap.move_id
                    and line.package_id == swap.wms_swap_replaced_package_id
                ).sorted(lambda line: line.lot_id != swap.lot_id)
                uncredited = swap.uom_id._compute_quantity(
                    swap.qty_picked, swap.move_id.uom_id, round=False
                )
                for original in candidates:
                    available = max(
                        original.quantity - original.qty_picked
                        - substituted[original.id], 0,
                    )
                    credited = min(
                        original.uom_id._compute_quantity(
                            available, swap.move_id.uom_id, round=False
                        ),
                        uncredited,
                    )
                    substituted[original.id] += swap.move_id.uom_id._compute_quantity(
                        credited, original.uom_id, round=False
                    )
                    uncredited -= credited
                    if swap.move_id.uom_id.is_zero(uncredited):
                        break
            cards = []
            move_budget = {}
            package_budget = {}
            native_picks = [
                (
                    line.location_id, line.package_id, line.product_id,
                    line.lot_id, line.uom_id,
                    line.quantity - line.qty_picked - substituted[line.id],
                    line.move_id, False, False,
                )
                for line in lines
                if (line.move_id.id, line.package_id.id)
                not in blocked_origins | photo_blocked
            ]
            for pick in sorted(
                native_picks + photo_picks,
                key=lambda item: (item[0].display_name, item[1].name),
            ):
                location, package, product, lot, unit, qty, move, approved, root = pick
                if unit.compare(qty, 0) <= 0:
                    continue
                if move.id not in move_budget:
                    move_budget[move.id] = max(
                        move.product_uom_qty - move.qty_picked, 0
                    )
                move_remaining = move.uom_id._compute_quantity(
                    move_budget[move.id], unit, round=False
                )
                remaining = min(qty, move_remaining)
                if approved:
                    if package.id not in package_budget:
                        package_budget[package.id] = (
                            wizard._wms_photo_package_available(picking, package)
                        )
                    physical_remaining = product.uom_id._compute_quantity(
                        package_budget[package.id], unit, round=False
                    )
                    remaining = min(remaining, physical_remaining)
                if unit.compare(remaining, 0) <= 0:
                    continue
                move_budget[move.id] -= unit._compute_quantity(
                    remaining, move.uom_id, round=False
                )
                if approved:
                    package_budget[package.id] -= unit._compute_quantity(
                        remaining, product.uom_id, round=False
                    )
                cards.append(Markup(
                    '<div class="wms_admissible_pick">'
                    '<strong>{location}</strong> · <strong>{package}</strong>'
                    '<div>{product}{lot} · {quantity:g} {unit}{approved}{root}</div>'
                    '</div>'
                ).format(
                    location=location.display_name or _("Location unavailable"),
                    package=package.name,
                    product=product.display_name,
                    lot=(" · " + lot.name) if lot else "",
                    quantity=remaining,
                    unit=unit.display_name,
                    approved=(" · " + _("Approved replacement")) if approved else "",
                    root=(" · " + _("Reserved: %(pallet)s", pallet=root.name))
                    if root else "",
                ))
            wizard.wms_admissible_picks_html = Markup().join(status_cards + cards)

    def _wms_photo_pick_projection(self, picking):
        """Project task 70's live report chain without changing reservations."""
        reports = self.env["wms.pallet.issue.report"].sudo()
        blocked = set()
        picks = []
        statuses = []
        for move in picking.move_ids:
            roots = (
                move.move_line_ids.filtered(
                    lambda line: not line.wms_issue_report_id
                ).package_id
                | move.move_line_ids.wms_issue_report_id.root_package_id
            )
            for root in roots:
                latest = reports._wms_latest_for_package(picking, root)
                if not latest or not latest._wms_move_is_current(picking, move):
                    continue
                active, approval, pending = reports._wms_active_chain(picking, root)
                key = (move.id, root.id)
                blocked.add(key)
                source = approval if active != root else latest
                remaining = max(source._wms_remaining_root_qty(picking, move), 0)
                if move.product_id.uom_id.compare(remaining, 0) <= 0:
                    continue
                if pending:
                    statuses.append(self._wms_photo_pick_status(
                        approval.planned_package_id,
                        _("Photo report awaiting a decision. Prepare another pallet."),
                    ))
                    continue
                outstanding = reports._wms_outstanding_chain_returns(picking, root)
                if outstanding or reports._wms_blocks_package(picking, active):
                    statuses.append(self._wms_photo_pick_status(
                        active,
                        _("Return scan required before this pallet can be picked."),
                    ))
                    continue
                if active != root:
                    limitation = self._wms_photo_successor_limitation(
                        picking, move, approval, active
                    )
                    if limitation:
                        statuses.append(self._wms_photo_pick_status(
                            active, limitation
                        ))
                        continue
                    selected, _decision, _has_issue = (
                        reports._wms_approved_for_scan(picking, move, active)
                    )
                    if selected and selected.root_package_id != root:
                        statuses.append(self._wms_photo_pick_status(
                            root,
                            _(
                                "This approved pallet waits for the preceding "
                                "allocation to finish."
                            ),
                        ))
                        continue
                    decision = approval.decision_ids.sorted("id")[-1:]
                    if (
                        not selected
                        or not approval
                        or not decision
                        or decision.decision != "replacement_approved"
                        or not approval._wms_candidate_physical_matches(
                            picking, decision
                        )
                    ):
                        statuses.append(self._wms_photo_pick_status(
                            active,
                            _("Approved replacement changed. Ask for a new decision."),
                        ))
                        continue
                    try:
                        approval._wms_validate_candidate(active, picking, move)
                    except UserError:
                        statuses.append(self._wms_photo_pick_status(
                            active,
                            _(
                                "Approved replacement unavailable. "
                                "Ask for a new decision."
                            ),
                        ))
                        continue
                quants = active.quant_ids.filtered(
                    lambda quant: quant.quantity > 0
                    and quant.location_id.usage == "internal"
                )
                locations = quants.location_id
                if len(locations) != 1:
                    statuses.append(self._wms_photo_pick_status(
                        active,
                        _("Approved replacement changed. Ask for a new decision."),
                    ))
                    continue
                reserved = move.move_line_ids.filtered(
                    lambda line: line.package_id == root
                    and not line.wms_issue_report_id
                    and line.state not in ("done", "cancel")
                )
                if active == root and reserved:
                    line_remaining = sum(
                        line.uom_id._compute_quantity(
                            max(line.quantity - line.qty_picked, 0),
                            move.product_id.uom_id, round=False,
                        )
                        for line in reserved
                    )
                    if not move.product_id.uom_id.compare(
                        line_remaining, remaining
                    ):
                        for line in reserved:
                            picks.append((
                                locations, root, move.product_id, line.lot_id,
                                line.uom_id,
                                max(line.quantity - line.qty_picked, 0),
                                move, False, root,
                            ))
                        continue
                allocated_lots = reserved.lot_id
                lots = quants.lot_id
                lot = (
                    allocated_lots
                    if active == root and len(allocated_lots) == 1
                    and not reserved.filtered(lambda line: not line.lot_id)
                    else lots if len(lots) == 1 else self.env["stock.lot"]
                )
                picks.append((
                    locations, active, move.product_id,
                    lot, move.product_id.uom_id, remaining, move,
                    active != root, root,
                ))
        return blocked, picks, statuses

    def _wms_photo_package_available(self, picking, package):
        """Free physical cartons plus this delivery's unpicked reservations."""
        available = 0.0
        for quant in package.quant_ids.filtered(
            lambda item: item.quantity > 0 and item.location_id.usage == "internal"
        ):
            lines = picking.move_line_ids.filtered(
                lambda line: line.package_id == package
                and line.wms_issue_report_id
                and line.state not in ("done", "cancel")
                and line.product_id == quant.product_id
                and line.lot_id == quant.lot_id
                and line.owner_id == quant.owner_id
                and line.location_id == quant.location_id
            )
            own_reserved = sum(
                max(
                    line.quantity_product_uom
                    - line.uom_id._compute_quantity(
                        line.qty_picked, quant.product_id.uom_id, round=False
                    ),
                    0,
                )
                for line in lines
            )
            available += max(quant.quantity - quant.reserved_quantity, 0)
            available += min(quant.reserved_quantity, own_reserved)
        return available

    def _wms_photo_pick_status(self, package, message):
        return Markup(
            '<div class="wms_admissible_pick wms_admissible_pick_pending">'
            '<strong>{package}</strong><div>{message}</div></div>'
        ).format(package=package.name, message=message)

    def _wms_photo_successor_limitation(self, picking, move, report, package):
        """This guided release supports a successor with one matching lot."""
        if not report or not report._wms_move_is_current(picking, move):
            return False
        quants = package.quant_ids.filtered(
            lambda quant: quant.quantity > 0
            and quant.location_id.usage == "internal"
            and quant.product_id == move.product_id
        )
        physical_lots = {quant.lot_id.id or False for quant in quants}
        if len(physical_lots) > 1:
            return _(
                "Approved pallet %(pallet)s contains several lots. "
                "Ask the coordinator for instructions.",
                pallet=package.name,
            )
        allocated_lots = {
            line.lot_id.id
            for line in move.move_line_ids
            if line.package_id == report.root_package_id
            and not line.wms_issue_report_id
            and line.state not in ("done", "cancel")
            and line.lot_id
        }
        if allocated_lots and physical_lots != allocated_lots:
            return _(
                "Approved pallet %(pallet)s has a different lot than "
                "reservation %(reserved)s. Ask the coordinator for instructions.",
                pallet=package.name,
                reserved=report.root_package_id.name,
            )
        return False

    def _wms_unsupported_guided_photo_scan(self, package=None):
        products = package.quant_ids.product_id if package else self.product_id
        package = package or self.package_id
        if (
            self.option_group_id.barcode_guided_mode != "guided"
            or not self.picking_id
            or not self.picking_id._wms_exit_scan_required()
            or not package
            or not products
        ):
            return False
        reports = self.env["wms.pallet.issue.report"].sudo()
        for move in self.picking_id.move_ids.filtered(
            lambda candidate: candidate.product_id in products
        ):
            report, _decision, _has_issue = reports._wms_approved_for_scan(
                self.picking_id, move, package
            )
            if report:
                return self._wms_photo_successor_limitation(
                    self.picking_id, move, report, package
                )
        return False

    wms_swap_reserved_package_ids = fields.Many2many(
        comodel_name="stock.package",
        string="Reserved Pallets",
        compute="_compute_wms_swap",
    )
    wms_swap_required = fields.Boolean(
        string="Pallet Change Reason Required", compute="_compute_wms_swap"
    )
    wms_swap_reason = fields.Char(
        string="Pallet Change Reason",
        help="Why another pallet than the reserved one is taken.",
    )
    wms_issue_report_enabled = fields.Boolean(
        compute="_compute_wms_issue_report_enabled"
    )

    @api.depends_context("uid")
    @api.depends(
        "picking_id",
        "picking_id.user_id",
        "picking_id.state",
        "picking_id.picking_type_id.wms_swap_approval_required",
    )
    def _compute_wms_issue_report_enabled(self):
        manager = self.env.user.has_group("stock.group_stock_manager")
        for wizard in self:
            picking = wizard.picking_id
            wizard.wms_issue_report_enabled = bool(
                picking
                and picking.state in ("assigned", "confirmed", "waiting")
                and picking.picking_type_id._wms_swap_approval_enforced()
                and (picking.user_id == self.env.user or manager)
            )

    def action_wms_open_pallet_issue_report(self):
        self.ensure_one()
        picking = self.picking_id
        picking.check_access("read")
        if not self.wms_issue_report_enabled:
            raise AccessError(
                _("Pallet issue reporting is unavailable to this operator.")
            )
        return {
            "type": "ir.actions.act_window",
            "name": _("Report a pallet issue"),
            "res_model": "wms.pallet.issue.wizard",
            "view_mode": "form",
            "view_id": self.env.ref(
                "wms_scan_enforce.wms_pallet_issue_wizard_form"
            ).id,
            "target": "new",
            "context": {"default_picking_id": picking.id},
        }

    def _wms_unresolved_pallet_issue(self):
        """A report blocks its planned pallet until a replacement is approved."""
        self.ensure_one()
        picking = self._wms_pallet_picking()
        package = self.package_id
        if (
            not picking or not package or len(picking) != 1
            or not picking.company_id.wms_3pl
        ):
            return False
        return self.env["wms.pallet.issue.report"].sudo()._wms_blocks_package(
            picking, package
        )

    def _wms_lock_scan_packages(self):
        """Lock the scanned and replaced pallets in one stable order."""
        self.ensure_one()
        picking = self._wms_pallet_picking()
        if not picking or len(picking) != 1 or not (
            picking.picking_type_id._wms_swap_approval_enforced()
        ):
            return
        packages = picking.move_line_ids.package_id | self.package_id
        if packages:
            self.env["wms.pallet.issue.report"]._wms_serialize_packages(packages)

    def _wms_issue_scan_decision(self):
        """Require the exact prior approval before counting an alternative."""
        empty_report = self.env["wms.pallet.issue.report"]
        empty_decision = self.env["wms.pallet.issue.decision"]
        picking = self._wms_pallet_picking()
        reserved = self._wms_swap_reserved_packages()
        if not picking or len(picking) != 1:
            return True, empty_report, empty_decision
        if reserved:
            replaced = self._wms_swap_replaced_package(reserved)
            source = picking.move_line_ids.filtered(
                lambda line: line.package_id == replaced
            )[:1]
        else:
            # A previously counted replacement is already on a move line.
            # A fresh photo of its root still governs any further count.
            source = picking.move_line_ids.filtered(
                lambda line: line.package_id == self.package_id
                and line.wms_issue_report_id
            )[:1]
        source_move = source.move_id
        if picking.backorder_id:
            direct_reports = self.env["wms.pallet.issue.report"].sudo().search([
                ("picking_id", "in", picking._wms_backorder_parents().ids),
                ("request_line_id", "=", False),
                ("move_id.product_id", "=", self.product_id.id),
            ])
            if direct_reports:
                matches = picking.move_ids.filtered(
                    lambda move: move.product_id == self.product_id
                    and any(report._wms_move_is_current(picking, move)
                            for report in direct_reports)
                )
                if len(matches) != 1 or (source_move and source_move != matches):
                    self._set_messagge_info(
                        "more_match",
                        _(
                            "Choose and approve this replacement from the "
                            "photo report before scan."
                        ),
                    )
                    return False, empty_report, empty_decision
                source_move = matches
        if not source_move:
            return True, empty_report, empty_decision
        report, decision, has_issue = self.env[
            "wms.pallet.issue.report"
        ].sudo()._wms_approved_for_scan(
            picking, source_move, self.package_id
        )
        # A photo on A does not turn another, independently reserved pallet C
        # into an alternative. Keep C on its ordinary scan path, while a
        # report on C or an approval of C still goes through the photo guard.
        ordinary = source_move.move_line_ids.filtered(
            lambda line: line.package_id == self.package_id
            and line.state not in ("done", "cancel")
            and not line.wms_issue_report_id
            and source_move.product_id.uom_id.compare(
                line.quantity_product_uom, 0
            ) > 0
        )
        if ordinary and not report and not self.env[
            "wms.pallet.issue.report"
        ].sudo()._wms_latest_for_package(picking, self.package_id):
            return True, empty_report, empty_decision
        if has_issue and not report:
            self._set_messagge_info(
                "more_match",
                _("Choose and approve this replacement from the photo report before scan."),
            )
            return False, empty_report, empty_decision
        if report:
            report._wms_outstanding_chain_returns(
                picking, report.root_package_id
            )._wms_require_return_before_release()
            report._wms_validate_candidate(
                self.package_id, picking=picking, move=source_move
            )
            if not report._wms_candidate_physical_matches(picking, decision):
                self._set_messagge_info(
                    "more_match",
                    _("The approved replacement pallet changed; decide again."),
                )
                return False, empty_report, empty_decision
            product_uom = source_move.product_id.uom_id
            screen_uom = self.product_uom_id or product_uom
            requested = screen_uom._compute_quantity(
                self.product_qty, product_uom, round=False
            )
            remaining = report._wms_remaining_root_qty(picking, source_move)
            if product_uom.compare(requested, remaining) > 0:
                limit = screen_uom.round(product_uom._compute_quantity(
                    remaining, screen_uom, round=False
                ))
                self._set_messagge_info(
                    "more_match",
                    _(
                        "This photo approval covers at most %(quantity)s "
                        "%(unit)s on this scan. Enter that quantity, then "
                        "scan the pallet again for the next approved allocation.",
                        quantity=limit, unit=screen_uom.name,
                    ),
                )
                return False, empty_report, empty_decision
        return True, report.with_env(self.env), decision.with_env(self.env)

    wms_alternative_photo = fields.Image(
        string="Photo of Alternative Pallet", max_width=2048, max_height=2048,
    )
    wms_alternative_original_package_id = fields.Many2one(
        "stock.package", string="Planned Pallet to Replace",
    )
    wms_alternative_approval = fields.Boolean(
        compute="_compute_wms_alternative_approval",
        string="Alternative Approval Required",
    )

    @api.depends(
        "picking_id.picking_type_id.wms_alternative_approval",
        "picking_id.move_ids.wms_alternative_plan_snapshot",
    )
    def _compute_wms_alternative_approval(self):
        for screen in self:
            picking = screen.picking_id
            screen.wms_alternative_approval = bool(
                picking and (
                    picking.picking_type_id.wms_alternative_approval
                    or any(picking.move_ids.mapped("wms_alternative_plan_snapshot"))
                )
            )
    # Au rangement, ce que l'écran a lu d'un code, jamais ce qui a été saisi :
    # la confirmation le note sur les lignes qu'elle prend.
    wms_scanned_package_id = fields.Many2one(
        comodel_name="stock.package", readonly=True
    )
    wms_scanned_location_dest_id = fields.Many2one(
        comodel_name="stock.location", readonly=True
    )
    # La quantité que l'écran a proposée, telle qu'il l'a montrée : une fiche
    # ou un stock changés depuis ne la rendent pas méconnaissable (relecture
    # du 30 octobre 2026). Dans la vue, pour que la saisie manuelle la renvoie.
    wms_proposed_qty = fields.Float(digits="Product Unit of Measure")
    # Only the last screen action's visual result; stock guards never read it.
    wms_scan_count_success = fields.Boolean(readonly=True, copy=False)
    wms_scan_count_receipt = fields.Char(readonly=True, copy=False)
    wms_scan_count_guard_enabled = fields.Boolean(
        compute="_compute_wms_scan_count_guard_enabled"
    )
    # A delayed button call carries the generation shown when it was pressed.
    # Reconciliation advances it under the same wizard row lock as counting.
    wms_scan_generation = fields.Integer(default=1, copy=False)
    # Written with each physical read; the button must count that same read.
    wms_scan_intent = fields.Char(copy=False)

    @api.depends(
        "picking_id",
        "picking_batch_id",
        "picking_type_code",
        "picking_id.picking_type_id.wms_scan_required",
        "picking_id.picking_type_id.company_id.wms_3pl",
    )
    def _compute_wms_scan_count_guard_enabled(self):
        for wizard in self:
            wizard.wms_scan_count_guard_enabled = bool(
                wizard.picking_id
                and not wizard.picking_batch_id
                and wizard.picking_type_code == "outgoing"
                and wizard._wms_scan_screen_armed()
            )

    def _wms_check_scan_generation(self):
        self.ensure_one()
        expected = self.env.context.get("wms_scan_enforce_generation")
        expected_intent = self.env.context.get("wms_scan_enforce_intent")
        expected_quantity = self.env.context.get("wms_scan_enforce_quantity")
        if expected is None or not self.wms_scan_count_guard_enabled:
            return
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset(
            ["wms_scan_generation", "wms_scan_intent", "product_qty"]
        )
        if expected != self.wms_scan_generation:
            raise UserError(
                _("The scan result is out of date. Refresh the counted state before trying again.")
            )
        if expected_intent and expected_intent != self.wms_scan_intent:
            raise UserError(
                _("The pallet changed before this scan was counted. Scan it again.")
            )
        if expected_quantity is not None:
            uom = self.product_uom_id or self.product_id.uom_id
            different = (
                uom.compare(self.product_qty, expected_quantity)
                if uom
                else self.product_qty != expected_quantity
            )
            if different:
                raise UserError(
                    _(
                        "The quantity changed before this scan was counted. "
                        "Check it and confirm again."
                    )
                )

    def wms_reconcile_count(self):
        """Invalidate any older button request before rereading the count."""
        self.ensure_one()
        if not self.wms_scan_count_guard_enabled:
            raise UserError(
                _("Counted state can only be reconciled on an enforced outbound picking.")
            )
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset(["wms_scan_generation"])
        self.wms_scan_generation += 1
        return {"generation": self.wms_scan_generation}

    @api.model_create_multi
    def create(self, vals_list):
        if not self._wms_has_scan_evidence_guard() and any(
            _many2one_id(vals.get(name))
            for vals in vals_list
            for name in _SCAN_EVIDENCE_FIELDS
        ):
            raise AccessError(_("The scanned pallet and location are set by the scan."))
        if self._wms_has_scan_evidence_guard():
            return super().create(vals_list)
        # La garde ne lit que les valeurs : un ``default_<champ>`` du contexte
        # de l'appelant ou un ``ir.default`` poserait sinon la palette ou
        # l'emplacement « scannés ».
        return super(
            WizStockBarcodesReadPicking, without_defaults(self, _SCAN_EVIDENCE_FIELDS)
        ).create(with_code_defaults(self, vals_list, _SCAN_EVIDENCE_FIELDS))

    def write(self, vals):
        if vals.get("wms_scan_count_success") is False:
            vals = dict(vals, wms_scan_count_receipt=False)
        # Form onchanges run on a pseudo-record: reset on the actual write too.
        # A picking or batch changed (unlocked, chosen) is a new context too;
        # ``action_confirm`` sets the flag after its own picking choice.
        if any(
            name in vals and any(wizard[name] != vals[name] for wizard in self)
            for name in ("manual_entry", "lot_name", "product_qty")
        ) or any(
            name in vals
            and name in self._fields
            and any(wizard[name].id != _many2one_id(vals[name]) for wizard in self)
            for name in (
                "package_id",
                "result_package_id",
                "product_id",
                "lot_id",
                "location_id",
                "picking_id",
                "picking_batch_id",
            )
        ):
            vals = dict(vals, wms_scan_count_success=False, wms_scan_count_receipt=False)
        # ``action_confirm`` réécrit tout le cache de l'écran : une valeur
        # inchangée passe, seule une valeur nouvelle exige le scan.
        if not self._wms_has_scan_evidence_guard():
            for name in _SCAN_EVIDENCE_FIELDS:
                if name in vals and any(
                    wizard[name].id != _many2one_id(vals[name]) for wizard in self
                ):
                    raise AccessError(
                        _("The scanned pallet and location are set by the scan.")
                    )
        return super().write(vals)

    def _wms_has_scan_evidence_guard(self):
        return self.env.context.get(_SCAN_EVIDENCE_GUARD_KEY) is _SCAN_EVIDENCE_GUARD

    def _wms_set_scan_evidence(self, vals):
        buffer = self.env.context.get(_SOUND_BUFFER_KEY)
        if isinstance(buffer, _SoundBuffer) and vals.get(
            "wms_scanned_location_dest_id"
        ):
            buffer.destination_scanned = True
        if not all(self._ids):
            # Écran en cours d'onchange : rien n'est écrit, seul le cache change.
            self.update(vals)
            return
        self.with_context(**{_SCAN_EVIDENCE_GUARD_KEY: _SCAN_EVIDENCE_GUARD}).write(
            vals
        )

    @api.depends(
        "picking_id.picking_type_id.code",
        "picking_id.picking_type_id.wms_scan_required",
        "picking_id.picking_type_id.company_id.wms_3pl",
        "product_id",
        "package_id",
        "picking_id.move_line_ids.package_id",
        "picking_id.move_line_ids.wms_swap_reason",
        # Une ligne vide ne porte pas la palette (``_wms_pallet_lines``).
        "picking_id.move_line_ids.quantity",
        "picking_id.move_line_ids.qty_picked",
        # Sur un lot de transferts (``_wms_pallet_picking``) : la carte
        # courante, les bons du lot et leurs lignes.
        "todo_line_id",
        "picking_batch_id.picking_ids.picking_type_id.code",
        "picking_batch_id.picking_ids.picking_type_id.wms_scan_required",
        "picking_batch_id.picking_ids.picking_type_id.company_id.wms_3pl",
        "picking_batch_id.picking_ids.move_line_ids.package_id",
        "picking_batch_id.picking_ids.move_line_ids.wms_swap_reason",
        "picking_batch_id.picking_ids.move_line_ids.quantity",
        "picking_batch_id.picking_ids.move_line_ids.qty_picked",
        "picking_batch_id.picking_ids.move_line_ids.state",
        "todo_line_id.stock_move_ids.picking_id",
        "todo_line_id.line_ids.move_id.picking_id",
    )
    def _compute_wms_swap(self):
        for wizard in self:
            reserved = wizard._wms_swap_reserved_packages()
            wizard.wms_swap_reserved_package_ids = reserved
            has_issue = False
            if reserved:
                picking = wizard._wms_pallet_picking()
                replaced = wizard._wms_swap_replaced_package(reserved)
                source = picking.move_line_ids.filtered(
                    lambda line: line.package_id == replaced
                )[:1]
                if source:
                    _report, _decision, has_issue = self.env[
                        "wms.pallet.issue.report"
                    ].sudo()._wms_approved_for_scan(
                        picking, source.move_id, wizard.package_id
                    )
            wizard.wms_swap_required = bool(reserved and not has_issue)

    def _wms_swap_reserved_packages(self):
        """Les palettes réservées de l'article quand la palette scannée n'est
        sur aucune ligne du bon ; vide sinon, et hors sortie."""
        self.ensure_one()
        packages = self.env["stock.package"]
        # Le bon décide, jamais le code de l'écran, que le client peut écrire ;
        # sans bon, aucune ligne réservée à comparer. Le contrôle suit le scan
        # bloquant de la sortie (spécification), sans effet hors société 3PL.
        picking = self._wms_pallet_picking()
        if (
            not picking._wms_exit_scan_required()
            or not self.package_id
            or not self.product_id
        ):
            return packages
        lines = self._wms_pallet_lines(
            picking.move_line_ids, picking.move_line_ids.package_id
        ).filtered(lambda line: line.product_id == self.product_id)
        if self.package_id in lines.package_id:
            return packages
        # La palette d'un autre client ne se prend avec aucun motif : rien à
        # demander, ``check_done_conditions`` la refuse.
        if self._wms_foreign_owners(self.package_id):
            return packages
        # Une palette déjà prise avec un motif n'est pas une palette réservée.
        return lines.filtered(lambda line: not line.wms_swap_reason).package_id

    def _wms_expected_owner(self):
        """Le client de la sortie : ``owner_id`` du bon, sinon son
        destinataire, comme la réservation par palettes ; son entité
        commerciale. Vide hors sortie : le bon décide, jamais le code de
        l'écran. Sur un lot de transferts, le bon de la palette
        (``_wms_pallet_picking``, tâche 534) ; sans bon seul, les clients des
        sorties de la carte courante : la ségrégation ne dépend pas de la
        résolution d'un bon (relecture de la tâche 534). Ces sorties d'un
        même client donnent le refus d'une sortie seule."""
        self.ensure_one()
        pickings = self._wms_pallet_picking()
        if not pickings and not self.picking_id:
            card = self.todo_line_id
            pickings = (
                card.stock_move_ids | card.line_ids.move_id
            ).picking_id & self._wms_exit_pickings()
        return self._wms_exit_clients(pickings)

    def _wms_exit_clients(self, pickings):
        """Les clients des sorties ``pickings`` : ``owner_id`` du bon, sinon
        son destinataire, par entité commerciale ; vide hors sortie."""
        return self.env["res.partner"].union(
            *(
                (picking.owner_id or picking.partner_id).commercial_partner_id
                for picking in pickings
                if picking.picking_type_id.code == "outgoing"
            )
        )

    def _wms_pallet_owners(self, package):
        """Les clients de la palette, lus sur elle et sur ses quants, par
        entité commerciale."""
        owners = package.wms_pallet_id.owner_id | package.quant_ids.owner_id
        return owners.commercial_partner_id

    def _wms_foreign_owners(self, package):
        """Les clients de ``package`` autres que celui de la sortie.

        Ségrégation 3PL, règle dure : à la sortie d'un client, la palette d'un
        autre client ne se prend jamais, motif ou non. Le client se lit sur la
        palette et sur ses quants, comparé par entité commerciale. Sans client
        sur le bon, rien à comparer.
        """
        expected = self._wms_expected_owner()
        if not expected or not package:
            return self.env["res.partner"]
        return self._wms_pallet_owners(package) - expected

    def _wms_other_client_message(self, package, foreign, clients):
        return _(
            "Pallet %(pallet)s belongs to %(owners)s, not to %(client)s, the "
            "client of this delivery: it cannot be taken, whatever the reason.",
            pallet=package.name,
            owners=", ".join(foreign.mapped("display_name")),
            client=", ".join(clients.mapped("display_name")),
        )

    def _wms_check_pallet_owner(self, package):
        """``False``, et le refus affiché sur l'écran, quand ``package``
        appartient à un autre client que celui de la sortie."""
        foreign = self._wms_foreign_owners(package)
        if not foreign:
            return True
        self._set_messagge_info(
            "more_match",
            self._wms_other_client_message(
                package, foreign, self._wms_expected_owner()
            ),
        )
        return False

    def _wms_exit_pickings(self):
        """Les bons que la confirmation de l'écran peut prendre : le sien, ou
        ceux de son lot de transferts (``stock_barcodes_picking_batch``, dont
        l'écran n'a pas de bon).

        Lot déverrouillé : ceux des lots où sont les mouvements candidats, parmi
        lesquels la confirmation reprend le sien
        (``_search_candidate_picking_batch``). Ce choix peut venir après
        cette garde : un registre chargé pendant l'installation du module des
        lots place sa vérification au-dessus de celle-ci."""
        self.ensure_one()
        if self.picking_id or "picking_batch_id" not in self._fields:
            return self.picking_id
        if self.picking_batch_id or self.picking_mode != "picking_batch":
            return self.picking_batch_id.picking_ids
        moves = self.env["stock.move"].search(self._prepare_stock_moves_domain())
        return moves.picking_id.batch_id.picking_ids

    def _wms_pallet_picking(self, packages=None):
        """Le bon sur lequel la palette lue se juge, comme sur une sortie
        seule (tâche 534) : celui de l'écran ; sur l'écran d'un lot de
        transferts, qui n'en a pas, le bon du lot dont une ligne ouverte
        porte la palette, sinon, pour une palette libre, celui de la carte
        courante. Vide quand aucun bon seul ne la porte : rien ne se juge
        alors sur un bon.

        ``packages`` : les colis lus, quand l'écran ne les montre pas encore ;
        par défaut, la palette de l'écran."""
        self.ensure_one()
        if self.picking_id:
            return self.picking_id
        pickings = self._wms_exit_pickings()
        if packages is None:
            packages = self.package_id
        owning = self._wms_pallet_lines(pickings.move_line_ids, packages).picking_id
        if not owning:
            card = self.todo_line_id
            owning = (card.stock_move_ids | card.line_ids.move_id).picking_id & pickings
        return owning if len(owning) == 1 else pickings.browse()

    @api.model
    def _wms_pallet_lines(self, lines, packages):
        """Les lignes de ``lines`` qui portent vraiment ``packages`` : ouvertes,
        avec une réservation ou une quantité prise. La répartition d'OCA d'un
        lot de transferts pose une ligne vide de la palette sur chaque bon
        suivant de l'article (relecture 4 de la tâche 534) : elle ne la porte
        pas."""
        return lines.filtered(
            lambda line: line.package_id in packages
            and line.state not in ("done", "cancel")
            and not (
                line.uom_id.is_zero(line.quantity)
                and line.uom_id.is_zero(line.qty_picked)
            )
        )

    def _wms_check_exit_pallet_scanned(self):
        """``False``, et le refus affiché sur l'écran, quand la palette de
        l'écran n'a pas été lue d'un code alors qu'un de ses bons sort sous le
        scan bloquant d'une société 3PL : choisie à la main, elle ne sort pas.
        Comme au rangement, un scan fait en saisie manuelle ne vaut pas
        lecture."""
        package = self.package_id
        if not package or package == self.wms_scanned_package_id:
            return True
        if not any(
            picking._wms_exit_scan_required() for picking in self._wms_exit_pickings()
        ):
            return True
        self._set_messagge_info(
            "more_match",
            _(
                "Pallet %(pallet)s was chosen by hand: leave manual entry, scan "
                "its label, then confirm.",
                pallet=package.name,
            ),
        )
        return False

    def _wms_swap_replaced_package(self, reserved):
        """La palette réservée que la palette scannée remplace : une pas encore
        scannée ni déjà remplacée, du même lot si possible."""
        picking = self._wms_pallet_picking()
        replaced = picking.move_line_ids.wms_swap_replaced_package_id
        lines = self._wms_pallet_lines(picking.move_line_ids, reserved)
        lines = lines.filtered(lambda line: line.package_id not in replaced) or lines
        pending = lines.filtered(lambda line: not line.barcode_scanned) or lines
        same_lot = pending.filtered(lambda line: line.lot_id == self.lot_id)
        return (same_lot or pending)[:1].package_id

    def check_done_conditions(self):
        self._wms_lock_alternative_count()
        limitation = self._wms_unsupported_guided_photo_scan()
        if limitation:
            self._set_messagge_info("more_match", limitation)
            return False
        res = super().check_done_conditions()
        if not res:
            return res
        self._wms_lock_scan_packages()
        if self._wms_unresolved_pallet_issue():
            self._set_messagge_info(
                "more_match",
                _(
                    "Pallet %(pallet)s has an unresolved photo report. "
                    "Prepare another planned pallet or ask the coordinator "
                    "to decide its replacement.",
                    pallet=self.package_id.name,
                ),
            )
            return False
        allowed, issue_report, _decision = self._wms_issue_scan_decision()
        if not allowed:
            return False
        if not self._wms_check_pallet_owner(self.package_id):
            return False
        if not self._wms_check_exit_pallet_scanned():
            return False
        if not self._wms_retained_alternative_plan_matches():
            self._set_messagge_info(
                "more_match",
                _("The planned pallet reservation is missing or changed; reserve it again."),
            )
            return False
        approved = self._wms_approved_alternative()
        if approved and (approved.picking_id.batch_id or self.picking_batch_id):
            self._set_messagge_info(
                "more_match",
                _("Alternative pallets in a batch require a separate approved workflow."),
            )
            return False
        policy_picking = self._wms_alternative_picking()
        if self._wms_ambiguous_batch_alternative():
            self._set_messagge_info(
                "more_match",
                _("Alternative pallets in a batch require a separate approved workflow."),
            )
            return False
        if policy_picking and not policy_picking._wms_exit_scan_required():
            self._set_messagge_info(
                "more_match",
                _("Alternative pallet approval requires blocking scan on this operation type."),
            )
            return False
        reserved = self._wms_swap_reserved_packages()
        if reserved and policy_picking and (
            policy_picking.batch_id or self.picking_batch_id
        ):
            self._set_messagge_info(
                "more_match",
                _("Alternative pallets in a batch require a separate approved workflow."),
            )
            return False
        if reserved and policy_picking:
            self._set_messagge_info(
                "more_match",
                _(
                    "This pallet needs the coordinator's approval before it can be "
                    "counted. Add a photo and observation, then propose it."
                ),
            )
            return False
        if reserved and not issue_report and not (
            self.wms_swap_reason or ""
        ).strip():
            self._set_messagge_info(
                "more_match",
                _(
                    "Pallet %(scanned)s is not the one reserved for this article "
                    "(%(reserved)s): enter the reason for the change, then confirm.",
                    scanned=self.package_id.name,
                    reserved=", ".join(reserved.mapped("name")),
                ),
            )
            return False
        return res

    def _wms_ambiguous_batch_alternative(self):
        """Fail closed when an unsupported batch could count a free pallet."""
        self.ensure_one()
        if not self.picking_batch_id or not self.package_id or not self.product_id:
            return False
        card = self.todo_line_id
        batch_pickings = self._wms_exit_pickings()
        if card:
            pickings = (
                (card.stock_move_ids | card.line_ids.move_id).picking_id
                & batch_pickings
            )
        else:
            # Unguided OCA screens have no selected card. Their confirmation
            # searches the batch by product; use that same reachable set and
            # the pallet's owner to exclude other clients' independent cards.
            owners = self._wms_pallet_owners(self.package_id)
            pickings = batch_pickings.filtered(
                lambda picking: self.product_id in picking.move_ids.product_id
                and (
                    not owners
                    or not self._wms_exit_clients(picking)
                    or bool(owners & self._wms_exit_clients(picking))
                )
            )
        if not pickings:
            return False
        relevant = pickings.filtered(
            lambda picking: picking.picking_type_code == "outgoing"
            and picking.company_id.wms_3pl
            and self.product_id in picking.move_ids.product_id
        )
        protected = relevant.filtered(
            lambda picking: picking.picking_type_id.wms_alternative_approval
            or any(picking.move_ids.mapped("wms_alternative_plan_snapshot"))
        )
        if not protected:
            return False
        lines = self._wms_pallet_lines(
            relevant.move_line_ids, relevant.move_line_ids.package_id
        ).filtered(lambda line: line.product_id == self.product_id)
        if not protected & (lines.picking_id | lines.move_id.picking_id):
            return False
        matching = lines.filtered(lambda line: line.package_id == self.package_id)
        if not matching:
            return True
        product_uom = self.product_id.uom_id
        available = sum(
            max(0, line.quantity_product_uom - line.uom_id._compute_quantity(
                line.qty_picked, product_uom, round=False
            ))
            for line in matching
        )
        requested = (self.product_uom_id or product_uom)._compute_quantity(
            self.product_qty, product_uom, round=False
        )
        return product_uom.compare(requested, available) > 0

    def _wms_alternative_picking(self):
        self.ensure_one()
        picking = self._wms_pallet_picking()
        if (
            picking and (
                any(picking.move_ids.mapped("wms_alternative_plan_snapshot"))
                or picking.picking_type_code == "outgoing"
                and picking.company_id.wms_3pl
                and picking.picking_type_id.wms_alternative_approval
            )
        ):
            return picking
        return self.env["stock.picking"]

    def _wms_alternative_policy(self):
        self.ensure_one()
        picking = self._wms_alternative_picking()
        return bool(picking and not picking.batch_id and not self.picking_batch_id)

    def _wms_lock_alternative_count(self):
        """Serialize the scanned pallet's eligibility with approval and stock."""
        self.ensure_one()
        picking = self._wms_alternative_picking()
        if not picking or not self.package_id:
            return
        plans = picking.move_ids.mapped("wms_alternative_plan_snapshot")
        package_ids = {self.package_id.id}
        package_ids.update(
            package_id for plan in plans for package_id, _quantity in plan or []
        )
        self.env["stock.package"].browse(sorted(package_ids))._wms_lock_alternative_packages()
        self.env.cr.execute(
            "UPDATE stock_picking SET write_date = write_date WHERE id = %s",
            [picking.id],
        )
        self.env.invalidate_all()

    def _wms_retained_alternative_plan_matches(self):
        """A canceled plan cannot be replaced by a scan without approval."""
        self.ensure_one()
        picking = self._wms_alternative_picking()
        if not picking or not self.product_id:
            return True
        for move in picking.move_ids.filtered(
            lambda item: item.product_id == self.product_id
            and item.wms_alternative_plan_snapshot
            and item.state not in ("done", "cancel")
        ):
            if move._wms_current_alternative_plan() != move.wms_alternative_plan_snapshot:
                return False
        return True

    def action_wms_propose_alternative(self):
        """The scanned alternative becomes a pending, immutable proposal."""
        self.ensure_one()
        if (
            not self._wms_alternative_policy()
            or self.manual_entry
            or not self.package_id
            or self.package_id != self.wms_scanned_package_id
        ):
            raise UserError(_("Scan an alternative pallet on a single outgoing transfer."))
        reserved = self._wms_swap_reserved_packages()
        original = self.wms_alternative_original_package_id
        if len(reserved) == 1 and not original:
            original = reserved
        if not reserved or (len(reserved) > 1 and not original):
            raise UserError(_("Choose the planned pallet to replace."))
        if original not in reserved:
            raise UserError(_("This first approval path needs one whole planned pallet."))
        if not (self.wms_swap_reason or "").strip() or not self.wms_alternative_photo:
            raise UserError(_("A photo and an observation are required for this proposal."))
        lines = self._wms_pallet_lines(self.picking_id.move_line_ids, original)
        moves = lines.move_id
        if len(moves) != 1 or moves.product_id != self.product_id:
            raise UserError(_("The proposed pallet must replace one planned article."))
        proposal = self.env["wms.alternative.pallet.proposal"]._wms_create_from_scan(
            self, original, moves
        )
        proposal._wms_validate_current()
        return {
            "type": "ir.actions.act_window", "res_model": proposal._name,
            "res_id": proposal.id, "view_mode": "form", "target": "current",
        }

    def _wms_approved_alternative(self):
        self.ensure_one()
        pickings = self._wms_exit_pickings()
        if not self.package_id or not pickings:
            return self.env["wms.alternative.pallet.proposal"]
        return self.env["wms.alternative.pallet.proposal"].search([
            ("move_id.picking_id", "in", pickings.ids),
            ("proposed_package_id", "=", self.package_id.id),
            ("state", "=", "approved"),
        ], limit=1)

    def action_clean_values(self):
        res = super().action_clean_values()
        self._wms_propose(0.0)
        self.wms_scan_count_success = False
        self.wms_swap_reason = False
        self.wms_alternative_photo = False
        self.wms_alternative_original_package_id = False
        self._wms_set_scan_evidence(dict.fromkeys(_SCAN_EVIDENCE_FIELDS, False))
        return res

    @api.onchange("step")
    def action_show_step(self):
        res = super().action_show_step()
        self._wms_skip_whole_pallet_lot_step()
        options = self.option_group_id.option_ids.filtered(
            lambda option: option.step == self.step
        )
        # Rien à scanner à cette étape (la quantité, l'emplacement repris de la
        # tâche) : l'indication d'OCA, « Scanner » suivi d'une liste vide,
        # laissait l'opérateur sans consigne (recette MKZ du 29 octobre 2026).
        # À la sortie, rien non plus quand ce qui s'y scanne est déjà lu : la
        # palette à deux lots dont la sortie n'entame qu'un lot laissait
        # « Scanner Palette » sur la palette lue, et c'est le lot qui manque
        # (recette du 31). Seule la sortie ouvre alors le champ du lot : un
        # autre écran n'invite pas à saisir ce qu'il garde fermé.
        to_scan = options.filtered("to_scan")
        if self.picking_type_code == "outgoing":
            to_scan = to_scan.filtered(self._wms_option_empty)
        if options and not to_scan:
            to_enter = (
                options.filtered(
                    lambda option: option.required and self._wms_option_empty(option)
                )
                or options.filtered("required")
                or options
            )
            self._set_messagge_info(
                "info_page",
                _("Enter %(names)s", names=", ".join(to_enter.mapped("name"))),
            )
        return res

    def _wms_skip_whole_pallet_lot_step(self):
        """Passer l'étape du lot quand l'écran prend la palette entière.

        L'étape d'OCA s'arrête au premier champ exigé vide, sans
        ``_option_required_hook`` : le lot vide de la palette à deux lots
        prise entière gardait l'écran sur l'étape de la palette, et le
        transfert interne, dont la destination se scanne après, la refusait
        « introuvable » (ligne 134 de la liste MKZ). L'étape suivante est
        celle du premier autre champ exigé vide ; sans lui, rien ne change."""
        required = self.option_group_id.option_ids.filtered("required")
        lot_steps = required.filtered(
            lambda option: option.field_name == "lot_id"
        ).mapped("step")
        if (
            self.lot_id
            or self.step not in lot_steps
            or not self._wms_whole_pallet_taken()
        ):
            return
        following = required.filtered(
            lambda option: option.field_name != "lot_id"
            and self._wms_option_empty(option)
        )
        if not following:
            return
        self.step = following[:1].step
        to_scan = self.option_group_id.option_ids.filtered(
            lambda option: option.step == self.step and option.to_scan
        )
        self._set_messagge_info(
            "info_page", _("Scan {}").format(", ".join(to_scan.mapped("name")))
        )

    def _wms_option_empty(self, option):
        """L'option reste à remplir, comme l'étape d'OCA la juge : le lot d'un
        article sans suivi n'en est jamais une (``action_show_step``)."""
        if option.field_name == "lot_id" and not self.product_id.tracking:
            return False
        return not getattr(self, option.field_name, False)

    def _wms_follow_other_pallet(self):
        """Une sortie bloquante : l'écran suit la palette scannée sur une autre
        position (recette MKZ du 31 octobre 2026).

        L'écran guidé ne cherche la palette qu'à l'emplacement de la ligne, et
        une position du plan n'a pas de code-barres : sans cela, l'échange de
        palette décidé le 11 octobre 2026 ne vaudrait qu'à la même position.
        """
        if self.manual_entry:
            return
        # La palette lue par son code-barres est suivie par son colis même, pas
        # par son nom qu'un autre colis peut porter.
        packages = self._wms_read_packages()
        picking = self._wms_pallet_picking(packages)
        if not picking._wms_exit_scan_required():
            return
        quants = self.env["stock.quant"].search(
            [
                ("package_id", "in", packages.ids),
                ("quantity", ">", 0.0),
                ("location_id.usage", "=", "internal"),
            ]
        )
        location = quants.location_id
        if len(location) != 1 or not self._wms_in_exit_source(location, picking):
            return
        # Une palette du bon aussi : retour à la réservée après une autre palette,
        # et la confirmation contrôle encore la ligne guidée. Sinon, une palette
        # libre seulement : celle d'un autre bon n'est pas à échanger.
        held = self._wms_pallet_lines(picking.move_line_ids, quants.package_id)
        if held or (
            quants.product_id & picking.move_ids.product_id
            and not any(quants.mapped("reserved_quantity"))
        ):
            self.location_id = location

    def _wms_read_packages(self):
        """Les colis du code lu : celui de la palette lue par son code-barres
        (``wms_pallet_package_id``), sinon ceux qui portent ce nom, qu'un
        autre colis peut aussi porter."""
        packages = self.env["stock.package"]
        pallet_package = self.env.context.get("wms_pallet_package_id")
        if pallet_package:
            return packages.browse(pallet_package)
        return packages.search([("name", "=", self.barcode)])

    def _wms_explain_pallet_of_another_picking(self):
        """Sur l'écran d'une sortie, la palette refusée parce qu'un autre bon
        la réserve le dit, et nomme ce bon, au lieu du message générique
        d'OCA (rejeu 8 du 3 novembre 2026). Rien d'autre ne change : la
        palette n'est pas prise."""
        pickings = self._wms_exit_pickings()
        if self.manual_entry or not any(
            p.picking_type_id.code == "outgoing" for p in pickings
        ):
            return
        package = self._wms_read_packages()
        if not package or package & pickings.move_line_ids.package_id:
            return
        others = (
            self.env["stock.move.line"]
            .search(
                [
                    ("package_id", "in", package.ids),
                    ("state", "not in", ("done", "cancel")),
                    ("picking_id", "not in", pickings.ids),
                    ("picking_code", "=", "outgoing"),
                    # La quantité d'une ligne ouverte est sa réservation.
                    ("quantity", ">", 0.0),
                ]
            )
            .picking_id
        )
        if not others:
            return
        self._set_messagge_info(
            "more_match",
            _(
                "Pallet %(pallet)s is reserved for another delivery (%(pickings)s): "
                "it is not taken here. Scan a pallet of this delivery or a free "
                "pallet of the article.",
                pallet=", ".join(package.mapped("name")),
                pickings=", ".join(others.mapped("name")),
            ),
        )

    def _wms_in_exit_source(self, location, picking=None):
        if picking is None:
            picking = self._wms_pallet_picking()
        source = picking.location_id
        return bool(source) and location.parent_path.startswith(source.parent_path)

    def _wms_swap_location(self):
        """L'emplacement où est la palette échangée, dans la source du bon ;
        jamais celui de l'écran, que le client peut écrire."""
        if not self._wms_swap_reserved_packages():
            return self.env["stock.location"]
        location = self._wms_pallet_stock_location()
        if len(location) == 1 and self._wms_in_exit_source(location):
            return location
        return self.env["stock.location"]

    def _wms_own_line_location(self):
        """L'emplacement de l'écran quand c'est celui d'une ligne de la sortie
        portant la palette scannée : une palette réservée se prend là où elle
        est, dans n'importe quel ordre, même si la carte guidée montre l'autre
        emplacement du mouvement (rejeu MKZ/OUT/00002 du 4 novembre 2026).
        L'emplacement vient de la ligne et du stock de la palette, jamais de
        l'écran, que le client peut écrire."""
        if not self.package_id or not self.product_id:
            return self.env["stock.location"]
        if self._wms_pallet_stock_location() != self.location_id:
            return self.env["stock.location"]
        lines = self._wms_pallet_lines(
            self._wms_exit_pickings().move_line_ids, self.package_id
        ).filtered(
            lambda line: line.product_id == self.product_id
            and line.location_id == self.location_id
            and line.picking_id._wms_exit_scan_required()
        )
        return lines.location_id[:1]

    def _wms_pallet_stock_location(self):
        """Là où est le stock de la palette de l'écran, lu en base."""
        return (
            self.package_id.sudo()
            .quant_ids.filtered(lambda quant: quant.quantity > 0)
            .location_id
        )

    def _wms_pallet_elsewhere(self):
        """Sur une sortie sous scan bloquant, la palette lue est rangée en un
        seul autre emplacement que celui de l'écran : la ligne d'où elle
        partait n'est plus là où elle est, et l'écran, que le client peut
        écrire, ne la fait pas compter ailleurs."""
        if not self.package_id or not any(
            picking._wms_exit_scan_required()
            for picking in self._wms_exit_pickings()
        ):
            return False
        stock = self._wms_pallet_stock_location()
        return len(stock) == 1 and stock != self.location_id

    def _check_guided_values(self):
        limitation = self._wms_unsupported_guided_photo_scan()
        if limitation:
            self._set_messagge_info("more_match", limitation)
            return False
        if self._wms_pallet_elsewhere():
            self._set_messagge_info(
                "more_match",
                _(
                    "Wrong location: pallet %(pallet)s is at %(location)s.",
                    pallet=self.package_id.name,
                    location=self._wms_pallet_stock_location().display_name,
                ),
            )
            return False
        location = self._wms_swap_location() or self._wms_own_line_location()
        if not location:
            return self._wms_check_guided_values()
        # Le temps du contrôle seulement : une confirmation refusée laisse la
        # ligne guidée, et la palette réservée reste atteignable.
        guided = self.guided_location_id
        self.guided_location_id = location
        try:
            return self._wms_check_guided_values()
        finally:
            self.guided_location_id = guided

    def _wms_check_guided_values(self):
        """Le contrôle guidé d'OCA ; sur un écran armé, son refus dit le cas
        quand il en connaît un (tâche 538)."""
        if self._wms_scan_screen_armed() and self._wms_refuse_guided_mismatch():
            return False
        return super()._check_guided_values()

    def _wms_refuse_guided_mismatch(self):
        """``True``, et le refus expliqué sur l'écran, quand le contrôle guidé
        d'OCA (``stock_barcodes``, ``_check_guided_values``) refuserait pour un
        cas que l'écran sait nommer. Ses conditions sont reprises dans son
        ordre : la première qui échoue décide, comme chez OCA ; sans cas
        connu, ``False``, et OCA garde son message."""
        group = self.option_group_id
        if self.product_id != self.guided_product_id and group.get_option_value(
            "product_id", "forced"
        ):
            message = self._wms_wrong_product_reason()
            if message:
                self._set_messagge_info("more_match", message)
                self.product_qty = 0.0
            return bool(message)
        if (
            self.guided_product_id.tracking
            and self.lot_id != self.guided_lot_id
            and group.get_option_value("lot_id", "forced")
        ):
            return False
        guided = self.guided_location_id
        if (
            self.location_id == guided
            or not guided
            or not group.get_option_value("location_id", "forced")
        ):
            # La destination reste au contrôle d'OCA et à son message.
            return False
        self._set_messagge_info(
            "more_match",
            _("Wrong location: expected %(location)s.", location=guided.display_name),
        )
        return True

    def _wms_wrong_product_reason(self):
        """Pourquoi la palette de l'écran n'est pas celle de la ligne guidée :
        la palette réservée qu'un échange a déjà remplacée, ou l'article d'une
        autre ligne à faire du bon. ``False`` sinon."""
        package = self.package_id
        if not package:
            return False
        lines = _exit_lines(self._wms_exit_pickings())
        swap_lines = lines.filtered(
            lambda line: line.wms_swap_replaced_package_id == package
        )
        # Seulement quand l'échange a couvert ses mouvements : rien n'y reste à
        # prendre, et la palette remplacée n'y sert plus.
        if swap_lines and all(
            move.product_id.uom_id.compare(
                self._wms_picked_qty(move.move_line_ids, move.product_id),
                move.product_qty,
            )
            >= 0
            for move in swap_lines.move_id
        ):
            swapped = swap_lines.package_id
            return _(
                "Pallet %(pallet)s was replaced by pallet %(swapped)s, which "
                "already covers this line: nothing more is taken from %(pallet)s.",
                pallet=package.name,
                swapped=", ".join(swapped.mapped("name")),
            )
        other_line = (self.todo_line_ids - self.todo_line_id).filtered(
            lambda todo: todo._origin.state == "pending"
            and todo.product_id == self.product_id
        )
        if self.product_id and other_line:
            return _(
                "Pallet %(pallet)s holds %(product)s, on another line of this "
                "transfer: open that line in the list, then scan the pallet again.",
                pallet=package.name,
                product=self.product_id.display_name,
            )
        return False

    def _wms_pallet_barcode_package(self):
        """Le colis de la palette dont le code lu est le code-barres, quand ce
        code ne nomme aucun colis : ``wms.pallet.barcode`` est le champ sur
        lequel repose le scan, et le colis peut porter un autre nom (code-barres
        tapé à la création, colis renommé ensuite). Le nom d'un colis l'emporte ;
        la palette se cherche dans les sociétés de l'utilisateur."""
        packages = self.env["stock.package"]
        if not self.barcode or packages.search_count(
            [("name", "=", self.barcode)], limit=1
        ):
            return packages
        return (
            self.env["wms.pallet"]
            .search(
                [
                    ("barcode", "=", self.barcode),
                    ("company_id", "in", self.env.companies.ids),
                ],
                limit=1,
            )
            .package_id
        )

    def _wms_read_pallet_as_taken_package(self, package):
        """Lire comme colis pris le colis de la palette lue par son code-barres,
        sous son nom, ce que fait déjà la saisie manuelle (``onchange_package_id``) :
        les règles qui suivent sont les mêmes. Un autre colis peut porter ce nom
        (``stock.package.name`` n'est pas unique) : seul le stock de celui de la
        palette est suivi et lu (``_wms_follow_other_pallet``,
        ``set_info_from_quants``), et un écran qui afficherait un autre colis
        est remis comme avant le scan, sans preuve de scan."""
        scanned = self.barcode
        self.barcode = package.name
        try:
            return self.with_context(
                wms_pallet_package_id=package.id
            ).process_barcode_package_id()
        finally:
            self.barcode = scanned

    def process_barcode_package_id(self):
        # The native package onchange calls this directly in manual entry.
        if self.manual_entry:
            self.wms_scan_count_success = False
            self.wms_scan_count_receipt = False
        if (
            not self.manual_entry
            and self.picking_type_code == "outgoing"
            and self._wms_scan_screen_armed()
            and self.package_id
            and self.wms_scanned_package_id == self.package_id
            and self.product_qty
        ):
            uom = self.product_uom_id or self.product_id.uom_id
            proposed = self.wms_proposed_qty
            entered = not proposed or (uom and uom.compare(self.product_qty, proposed))
            if entered:
                packages = (
                    self._wms_pallet_barcode_package() or self._wms_read_packages()
                )
                # Names are not unique: a scan matching both A and B may
                # resolve to B in OCA, even though A is among the matches.
                if packages and packages != self.package_id:
                    limitation = len(packages) == 1 and (
                        self._wms_unsupported_guided_photo_scan(packages)
                    )
                    self._set_messagge_info(
                        "more_match",
                        limitation or _(
                            "Confirm or clear the quantity entered for pallet "
                            "%(pallet)s before scanning another pallet.",
                            pallet=self.package_id.name,
                        ),
                    )
                    return False
        if not self.env.context.get("wms_pallet_package_id"):
            package = self._wms_pallet_barcode_package()
            if package:
                return self._wms_read_pallet_as_taken_package(package)
        before = {name: self[name] for name in _QUANT_SCAN_FIELDS}
        # A refused read must leave a pallet already being prepared intact.
        # OCA fills product/lot/quantity from B before this method knows that
        # B is an unsupported photo successor; our quant hook also resets the
        # previous proposal and replacement reason when the package changes.
        before.update({
            "lot_name": self.lot_name,
            "wms_proposed_qty": self.wms_proposed_qty,
            "wms_swap_reason": self.wms_swap_reason,
            "step": self.step,
        })
        # B's lot read inside super() can switch to B's card before a refusal.
        before.update({
            name: self[name] for name in _GUIDED_CARD_FIELDS if name in self._fields
        })
        self._wms_follow_other_pallet()
        res = super().process_barcode_package_id()
        # Lue par son code-barres, la palette n'est lue que si l'écran affiche
        # son colis : sinon rien n'en reste, ni preuve de scan.
        pallet_package = self.env.context.get("wms_pallet_package_id")
        if res and pallet_package and self.package_id.id != pallet_package:
            self.update(before)
            return False
        if not res:
            self.location_id = before["location_id"]
            self._wms_explain_pallet_of_another_picking()
        # La palette d'un autre client est refusée dès le scan, et rien n'en
        # reste sur l'écran : son client y filtrerait la recherche des palettes
        # suivantes (``stock_barcodes``). La confirmation la refuse encore, sur
        # un écran dont le bon n'est connu qu'à ce moment.
        if res and not self._wms_check_pallet_owner(self.package_id):
            self.update(before)
            return False
        # The package scan already identifies an approved photo successor and
        # its product. Refuse this guided-only unsupported lot before OCA can
        # offer a quantity; confirmation repeats the guard if the form changes.
        limitation = res and not self.manual_entry and (
            self._wms_unsupported_guided_photo_scan()
        )
        if limitation:
            self.update(before)
            self._set_messagge_info("more_match", limitation)
            return False
        # En saisie manuelle, ``onchange_package_id`` passe aussi par ici avec
        # le nom tapé : ce n'est pas un scan.
        if res and not self.manual_entry:
            self._wms_go_to_pallet_card()
            self._wms_set_scan_evidence({"wms_scanned_package_id": self.package_id.id})
        return res

    def _wms_go_to_pallet_card(self):
        """Sur une sortie guidée sous scan bloquant, la palette lue que réserve
        une autre carte à faire du bon fait passer l'écran sur cette carte, au
        lieu du refus « Wrong product » ou « Wrong lot » de la carte courante.

        Le passage est celui d'OCA quand l'écran change de carte en gardant ce
        qui est lu (``_refresh_todo_records_keep_screen``) : la carte remplit
        l'écran, puis la lecture de la palette y revient. La confirmation
        contrôle ensuite tout ce qu'elle contrôlait."""
        # Hors du mode guidé, l'écran ne passe pas du tout par ce changement :
        # ``determine_todo_action`` d'OCA (lignes 265-266) n'y ferait rien, mais
        # ``action_show_step`` y remettrait l'étape à zéro. Une palette à
        # plusieurs articles ne pose aucun article, et aucune carte n'a
        # l'article vide.
        # Le scan bloquant se lit sur le bon qui porte la carte : sur un lot de
        # transferts, un bon d'un type non armé ne change pas de carte, même à
        # côté d'une sortie armée (tâche 534).
        if (
            self.option_group_id.barcode_guided_mode != "guided"
            or not self.package_id
        ):
            return
        card = (self.todo_line_ids - self.todo_line_id).filtered(
            lambda todo: todo._origin.state == "pending"
            and todo.product_id == self.product_id
            and self._wms_card_accepts_scanned_package(todo)
        )[:1]
        if not card:
            return
        screen_vals = {name: self[name] for name in self._get_screen_fields_to_keep()}
        self.determine_todo_action(card)
        self.update(screen_vals)
        self.action_show_step()

    def _wms_card_accepts_scanned_package(self, todo):
        """A guided card owns its reserved pallet or its approved successor."""
        lines = todo.line_ids.filtered(
            lambda line: line.picking_id._wms_exit_scan_required()
        )
        lot_matches = (
            not self.lot_id or not todo.lot_id or todo.lot_id == self.lot_id
        )
        if lot_matches and self.package_id in lines.package_id:
            return True
        reports = self.env["wms.pallet.issue.report"].sudo()
        for line in lines:
            report, _decision, _has_issue = reports._wms_approved_for_scan(
                line.picking_id, line.move_id, self.package_id
            )
            if (
                report
                and report.root_package_id == line.package_id
                and lot_matches
                and not self._wms_photo_successor_limitation(
                    line.picking_id, line.move_id, report, self.package_id
                )
            ):
                return True
        return False

    def action_lot_scaned_post(self, lot):
        res = super().action_lot_scaned_post(lot)
        # A multi-lot pallet leaves the native lot selector empty. Once its
        # label is read, follow the card for that lot without choosing it for
        # the operator at the package scan.
        if self.package_id and self.lot_id and not self.manual_entry:
            self._wms_go_to_pallet_card()
        return res

    def process_barcode_result_package_id(self):
        package = self._wms_pallet_barcode_package()
        if package:
            # Le colis de la palette même, jamais un homonyme pris par son nom
            # (``stock_barcodes`` garde le premier colis de ce nom).
            res = self.env.user.has_group("stock.group_tracking_lot")
            if res:
                self.result_package_id = package
        else:
            res = super().process_barcode_result_package_id()
        # À la réception, la palette rangée est le colis de destination : elle
        # n'a pas encore de stock, ``process_barcode_package_id`` ne la lit pas.
        # Ailleurs, la palette rangée reste le colis pris.
        if res and not self.manual_entry and self.picking_type_code == "incoming":
            self._wms_drop_previous_fill(self.wms_scanned_package_id)
            self._wms_set_scan_evidence(
                {"wms_scanned_package_id": self.result_package_id.id}
            )
            self._wms_fill_from_control_lines()
        return res

    def _wms_drop_previous_fill(self, previous):
        """Une autre palette lue sans enregistrer la précédente : l'article, le
        lot et la quantité que la fiche de la précédente avait remplis quittent
        l'écran, dont l'étape suit alors la nouvelle palette comme avant la
        tâche 545 (relecture du 13 novembre 2026). Le lot lu ensuite sur
        l'article rempli part avec lui ; sur une palette que la fiche n'a pas
        remplie, ce que le magasinier a lu lui-même reste, comme avant."""
        if not previous or previous == self.result_package_id:
            return
        product = self._wms_control_fill(previous)[0]
        if not product or self.product_id != product:
            return
        self.product_id = False
        self.lot_id = False
        self.lot_name = False
        self._wms_propose(0.0)

    def _wms_control_fill(self, pallet=None):
        """L'article et le lot que la fiche remplit pour ``pallet`` (la palette
        de l'écran par défaut) : l'article de ses lignes s'il est seul, et
        leur lot quand toutes en portent un même ; vides sinon."""
        lines = self._wms_pallet_control_lines(pallet)
        product = lines.product_id
        lot = lines.lot_id
        if len(product) != 1:
            return product.browse(), lot.browse()
        if (
            not product.tracking
            or len(lot) != 1
            or lines.filtered(lambda line: not line.lot_id)
        ):
            lot = lot.browse()
        return product, lot

    def _wms_fill_from_control_lines(self):
        """À la réception contrôlée, la palette lue remplit l'article de sa
        ligne de fiche, et son lot quand la palette n'en a qu'un (décision de
        Rachid du 12 novembre 2026, guide MKZ A.4/A.5) : l'écran passe à
        l'emplacement, qui reste à scanner, jamais repris de la fiche. La
        quantité est celle que la validation garde
        (``_wms_controlled_pallet_qty``), proposée par ``_wms_process_barcode``.
        Une palette de plusieurs articles ne remplit rien ; de plusieurs lots,
        l'article seul : le lot reste à lire. Sans ligne de fiche, rien."""
        product, lot = self._wms_control_fill()
        if not product:
            return
        self.action_product_scaned_post(product)
        if lot:
            self.action_lot_scaned_post(lot)

    def _wms_filled_code_rescanned(self, barcode):
        """À l'étape de l'emplacement d'une palette remplie par sa fiche, le
        code de l'article ou du lot déjà à l'écran : le guide fait scanner
        l'article après la palette, l'habitude ne vaut pas un refus. Le code
        est accepté sans rien changer ni sonner ; tout autre code suit
        l'étape (décision du 13 novembre 2026, tâche 545). Seulement quand
        l'article de l'écran est celui que la fiche a rempli, et son lot un
        lot des lignes de la palette."""
        barcode = (barcode or "").strip()
        if (
            not barcode
            or self.picking_type_code != "incoming"
            or not self.product_id
            or self._wms_step_reads("product_id", "lot_id", "result_package_id")
            or not self._wms_step_reads("location_dest_id")
            or self._wms_control_fill()[0] != self.product_id
        ):
            return False
        if barcode == self.product_id.barcode:
            return True
        return bool(
            self.product_id.tracking
            and self.lot_id.name == barcode
            and self.lot_id in self._wms_pallet_control_lines().lot_id
        )

    def _wms_pallet_control_lines(self, pallet=None):
        """Les lignes de fiche de contrôle de ``pallet``, la palette rangée à
        l'écran par défaut, sur un écran de réception qui attend la
        confirmation."""
        self.ensure_one()
        pallet = pallet or self.result_package_id
        if (
            self.picking_id.picking_type_id.code != "incoming"
            or not self.option_group_id.is_manual_confirm
            or not pallet
        ):
            return self.env["wms.reception.control.line"]
        return self.picking_id.wms_reception_control_ids.line_ids.filtered(
            lambda line: line.pallet_id.package_id == pallet
        )

    def process_barcode_location_dest_id(self):
        before = self.location_dest_id
        res = super().process_barcode_location_dest_id()
        if res and self._wms_destination_is_pallet_source():
            # Refusé avant la preuve : rien ne s'enregistre au scan, et la
            # destination d'avant reste à l'écran.
            location = self.location_dest_id
            self.location_dest_id = before
            self._set_messagge_info(
                "more_match",
                _(
                    "%(location)s is where the pallet already is: scan the "
                    "destination location.",
                    location=location.display_name,
                ),
            )
            return False
        if res and not self.manual_entry:
            self._wms_set_scan_evidence(
                {"wms_scanned_location_dest_id": self.location_dest_id.id}
            )
        return res

    def _wms_destination_is_pallet_source(self):
        """Au transfert interne armé, la destination lue est l'emplacement
        d'où l'on prend : celui de la palette à l'écran, sinon celui de
        l'écran (la ligne). Acceptée, elle enregistrerait la palette là où
        elle est (``_wms_whole_pallet_saved_at_destination``)."""
        self.ensure_one()
        if self.picking_type_code != "internal" or not self._wms_scan_screen_armed():
            return False
        # Tout emplacement de prise, transit compris : la palette y est déjà.
        source = self.package_id.location_id or self.location_id
        return bool(source) and self.location_dest_id == source

    def on_barcode_scanned(self, barcode):
        # A blank scan reads nothing, so ``process_barcode`` never runs
        # (``dummy_on_barcode_scanned``): it still clears the last count. A
        # label QR detail line, which also reads nothing, follows the pallet
        # line it belongs to and keeps it. The view saves this onchange value.
        if not (barcode or "").strip():
            self.wms_scan_count_success = False
            self.wms_scan_count_receipt = False
        return super().on_barcode_scanned(barcode)

    def dummy_on_barcode_scanned(self):
        # Check before process_barcode can select a pallet or count it.
        if len(self) == 1:
            self._wms_check_scan_generation()
        return super().dummy_on_barcode_scanned()

    def process_barcode(self, barcode):
        """Un scan qui confirme l'écran (confirmation automatique d'OCA, ou
        palette entière comptée au scan) ne sonne qu'une fois : la cloche de
        la lecture précédait le son de l'enregistrement. L'erreur l'emporte :
        un refus n'est jamais précédé d'un succès (tâche 542). Un scan qui ne
        confirme rien garde ses sons, dans leur ordre."""
        if len(self) != 1 or isinstance(
            self.env.context.get(_SOUND_BUFFER_KEY), _SoundBuffer
        ):
            return self._wms_process_barcode(barcode)
        self.wms_scan_count_success = False
        self.wms_scan_count_receipt = False
        buffer = _SoundBuffer()
        res = self.with_context(**{_SOUND_BUFFER_KEY: buffer})._wms_process_barcode(
            barcode
        )
        if buffer.confirmed and buffer.sounds:
            self.play_sounds("ko" not in buffer.sounds)
        else:
            for sound in buffer.sounds:
                self.play_sounds(sound == "ok")
        return res

    def _wms_note_scan_confirmation(self):
        """Noter que le scan en cours confirme l'écran : ses sons se fondent
        en un seul. Sans scan en cours (bouton « Enregistrer »), rien."""
        buffer = self.env.context.get(_SOUND_BUFFER_KEY)
        if isinstance(buffer, _SoundBuffer):
            buffer.confirmed = True

    def _wms_process_barcode(self, barcode):
        """Au rangement d'une réception contrôlée, le scan qui complète la
        palette, l'article et le lot propose la quantité de la fiche ; une
        proposition ne survit pas à sa palette (``_wms_drop_stale_proposal``).
        L'article ou le lot déjà remplis, relus à l'étape de l'emplacement, ne
        changent rien (``_wms_filled_code_rescanned``). L'emplacement retenu ou
        proposé scanné sur cette quantité enregistre la ligne
        (``_wms_proposal_saved_at_scan``). Au transfert interne, la
        destination scannée d'une palette prise entière enregistre la ligne
        (``_wms_whole_pallet_saved_at_destination``). Une destination que
        l'écran signale (``_wms_save_at_scan_held``) attend « Enregistrer »."""
        if len(self) != 1:
            return super().process_barcode(barcode)
        if self._wms_filled_code_rescanned(barcode):
            return False
        before = self._wms_proposal_state()
        scanned_destination = self.wms_scanned_location_dest_id
        res = super().process_barcode(barcode)
        self._wms_explain_not_found()
        if self._wms_proposal_identity() != before[0]:
            controlled = self._wms_controlled_pallet_qty()
            if controlled:
                self._wms_propose(controlled)
        self._wms_drop_stale_proposal(before)
        if not res and (
            self._wms_whole_pallet_counted_at_scan(before[0])
            or (
                (
                    self._wms_proposal_saved_at_scan(before[0])
                    or self._wms_whole_pallet_saved_at_destination(
                        scanned_destination
                    )
                )
                and not self._wms_save_at_scan_held()
            )
        ):
            return self.action_confirm()
        return res

    def _wms_save_at_scan_held(self):
        """La destination scannée attend « Enregistrer » au lieu de
        s'enregistrer au scan : l'opérateur doit lire ce que l'écran en dit
        avant que la ligne ne parte. Ici, rien ; ``wms_scan_suggestion`` y
        met l'avertissement de capacité."""
        return False

    def _wms_proposal_saved_at_scan(self, identity_before):
        """Au rangement armé d'une réception contrôlée, le scan de
        l'emplacement que la fiche retient ou que l'écran propose
        (``_wms_save_at_scan_destinations``), sur la quantité que la fiche a
        proposée, intacte, enregistre la ligne sans « Enregistrer » (décision
        de Rachid du 12 novembre 2026, rangement MKZ).

        Une exception à la règle du 29 octobre 2026 (« une proposition, jamais
        une prise »), comme la sortie de la palette entière
        (``_wms_whole_pallet_counted_at_scan``) : le groupe garde la
        confirmation manuelle, et la ligne passe par ``action_confirm``, le
        chemin d'« Enregistrer », refus compris. Seulement quand ce scan même
        a posé la preuve de la destination : un emplacement tapé, choisi dans
        la liste ou repris de la proposition attend « Enregistrer », comme un
        autre emplacement ou une quantité changée. OCA a demandé de vérifier et
        de confirmer (``message_type`` « info ») : rien d'obligatoire ne
        manque."""
        self.ensure_one()
        buffer = self.env.context.get(_SOUND_BUFFER_KEY)
        location = self.location_dest_id
        package = self.result_package_id
        if (
            not isinstance(buffer, _SoundBuffer)
            or not buffer.destination_scanned
            or self.picking_type_code != "incoming"
            or not self.picking_id.picking_type_id.wms_scan_required
            or self.manual_entry
            or self.message_type != "info"
            or self._wms_proposal_identity() != identity_before
            or not package
            or package != self.wms_scanned_package_id
            or not location
            or location != self.wms_scanned_location_dest_id
            or location not in self._wms_save_at_scan_destinations()
        ):
            return False
        controlled = self._wms_controlled_pallet_qty()
        uom = self.product_uom_id or self.product_id.uom_id
        return bool(
            controlled
            and uom
            and not uom.compare(self.product_qty, controlled)
            and not uom.compare(self.wms_proposed_qty, controlled)
        )

    def _wms_save_at_scan_destinations(self):
        """Les emplacements dont le scan enregistre la ligne : celui que la
        fiche de contrôle retient pour la palette. ``wms_scan_suggestion``
        y ajoute celui que l'écran propose."""
        return self._wms_retained_putaway_destination()

    def _wms_whole_pallet_saved_at_destination(self, scanned_before):
        """Au transfert interne (réorganisation, transfert correctif), le scan
        de la destination d'une palette que le transfert prend entière
        l'enregistre, sans « Enregistrer », comme la sortie compte la palette
        entière à son scan, armée ou non (décision de Rachid du 12 novembre
        2026, réorganisation MKZ, dont le type interne n'est pas armé). Armé,
        l'enregistrement note les deux preuves du scan sur les lignes.

        Seulement quand ce scan même a posé la preuve de la destination
        (``scanned_before``, la destination scannée avant lui, en diffère) :
        un emplacement tapé, choisi dans la liste ou repris de la proposition
        (« Utiliser la proposition »), un scan en saisie manuelle, ou le même
        emplacement scanné de nouveau après un refus attendent
        « Enregistrer ». La palette est celle que l'écran a lue d'un code, et
        sa quantité à l'écran est tout son stock
        (``_wms_internal_whole_pallet_planned``) : une palette prise en partie
        ou une quantité changée attendent aussi « Enregistrer ». OCA a demandé
        de vérifier et de confirmer (``message_type`` « info ») : rien
        d'obligatoire ne manque. La ligne passe par ``action_confirm``, le
        chemin d'« Enregistrer », refus et sons compris."""
        self.ensure_one()
        package = self.package_id
        location = self.location_dest_id
        if (
            self.picking_type_code != "internal"
            or self.manual_entry
            or self.message_type != "info"
            or not package
            or package != self.wms_scanned_package_id
            or not location
            or location != self.wms_scanned_location_dest_id
            or location == scanned_before
        ):
            return False
        return self._wms_internal_whole_pallet_planned()

    def _wms_internal_whole_pallet_planned(self):
        """L'écran du transfert interne prend toute la palette lue, et le
        transfert la prévoit entière : tout son stock est de l'article de
        l'écran, réservé par des lignes du transfert sur elle, aucune encore
        scannée, sans part réservée par un autre bon, et la quantité de
        l'écran est ce stock. La palette à plusieurs lots suit la règle de sa
        prise entière (``_wms_whole_pallet_taken``) ; celle d'un lot, ou sans
        lot, la même : un seul mouvement, celui de la ligne guidée, qui la
        déplace dans son colis (``_wms_internal_pallet_moves_whole``)."""
        self.ensure_one()
        package = self.package_id
        product = self.product_id
        quants = self._wms_stored_quants(package)
        if not self.picking_id or not quants or quants.product_id != product:
            return False
        if len(quants.lot_id) > 1:
            return bool(self._wms_whole_pallet_taken())
        if self.lot_id != quants.lot_id:
            return False
        uom = product.uom_id
        reserved = self.picking_id.move_line_ids.filtered(
            lambda line: line.package_id == package
            and line.state not in ("done", "cancel")
        )
        stock = sum(quants.mapped("quantity"))
        planned = sum(reserved.mapped("quantity_product_uom"))
        shown = self.product_qty
        if self.product_uom_id and self.product_uom_id != uom:
            shown = self.product_uom_id._compute_quantity(shown, uom, round=False)
        return bool(
            reserved
            and not reserved.filtered("barcode_scanned")
            and not uom.compare(planned, stock)
            and uom.compare(sum(quants.mapped("reserved_quantity")), planned) <= 0
            and not uom.compare(shown, stock)
            and self._wms_internal_pallet_moves_whole(reserved)
        )

    # ------------------------------------------------------------------
    # Un code que l'étape ne lit pas dit pourquoi (tâche 538)
    # ------------------------------------------------------------------
    def _wms_scan_screen_armed(self):
        """L'écran est sous le scan bloquant : le type de son bon, ou de son lot
        de transferts, l'est ; sans bon, le type qui l'a ouvert
        (``stock_barcodes``, ``action_barcode_scan`` du type)."""
        picking_types = self._wms_exit_pickings().picking_type_id
        if not picking_types and self.res_model_id.model == "stock.picking.type":
            picking_types = self.env["stock.picking.type"].browse(self.res_id).exists()
        return any(picking_type._wms_scan_enforced() for picking_type in picking_types)

    def _wms_explain_not_found(self):
        """Le « Barcode not found » d'OCA (``process_barcode``, aucune option de
        l'étape n'a lu le code) devient, sur un écran armé, le cas que l'écran
        sait nommer et ce qu'il faut faire. Seul ce texte générique est
        remplacé : un refus qu'une option a déjà motivé, même « not_found »
        (« The product type is not allowed »), et un cas inconnu restent tels
        quels."""
        if (
            self.message_type != "not_found"
            or self.message not in self._wms_oca_not_found_messages()
            or not self._wms_scan_screen_armed()
        ):
            return
        # Sans bon, aucun autre conseil ne peut aboutir : celui-ci d'abord.
        reason = (
            self._wms_no_transfer_reason()
            or self._wms_pending_pallet_reason()
            or self._wms_carton_code_reason()
            or self._wms_location_name_reason()
        )
        if reason:
            self._set_messagge_info("not_found", reason)
            return
        confirmed, reason = self._wms_location_barcode_reason()
        if not reason:
            return
        if not confirmed:
            self._set_messagge_info("not_found", reason)
            return
        # Une confirmation : rien ne change à l'écran, et le refus qu'OCA vient
        # de sonner devient le son du succès.
        self._set_messagge_info("info", reason)
        buffer = self.env.context.get(_SOUND_BUFFER_KEY)
        if isinstance(buffer, _SoundBuffer) and buffer.sounds[-1:] == ["ko"]:
            buffer.sounds[-1] = "ok"

    def _wms_oca_not_found_messages(self):
        """Les textes génériques d'OCA pour le code lu, tels que
        ``stock_barcodes`` les écrit (``process_barcode``,
        ``stock_barcodes_read.py:420-426``), dans son catalogue : traduits par
        ce module-ci, ils resteraient en anglais. La langue suit l'ordre de
        ``_get_lang`` (``odoo/tools/translate.py``), que le ``_()`` d'OCA
        emploie : celle du contexte, puis celle de l'utilisateur, sans l'étape
        de la requête (``request.env.lang``). Sur l'écran de scan, c'est
        équivalent : l'appel JSON-RPC porte la langue de l'utilisateur dans son
        contexte, et ``request.env.lang`` vient de la même session."""
        lang = (
            self.env.lang
            or self.env["res.users"].context_get().get("lang")
            or "en_US"
        )
        return {
            get_translation(
                "stock_barcodes",
                lang,
                "%(barcode)s (%(message)s)",
                {
                    "barcode": self.barcode,
                    "message": get_translation("stock_barcodes", lang, source, ()),
                },
            )
            for source in (
                "Barcode not found or field already filled",
                "Barcode not found with this screen values",
            )
        }

    def _wms_pending_pallet_reason(self):
        """Une autre palette lue alors que celle de l'écran n'est pas encore
        enregistrée : l'étape de la quantité ne lit plus de palette (sonde du
        12 novembre 2026)."""
        pending = self.package_id
        if not pending or self._wms_step_reads("package_id"):
            return False
        package = self._wms_pallet_barcode_package() or self.env[
            "stock.package"
        ].search([("name", "=", self.barcode)], limit=1)
        if not package or package == pending:
            return False
        return _(
            "Pallet %(pending)s is still on screen, not saved: tap Clear, then "
            "scan %(pallet)s again.",
            pending=pending.name,
            pallet=package.name,
        )

    def _wms_carton_code_reason(self):
        """À la sortie, seule l'étiquette de la palette se lit : le code de
        l'article ou du lot, imprimé sur le carton, n'est pas lu. Une palette
        déjà à l'écran : l'étape attend autre chose, ce conseil n'y mène pas."""
        if (
            self.picking_type_code != "outgoing"
            or self._wms_step_reads("product_id", "lot_id")
            or (self.package_id and not self._wms_step_reads("package_id"))
        ):
            return False
        product = self.env["product.product"].search(
            [("barcode", "=", self.barcode)], limit=1
        )
        if product:
            return _(
                "Article code %(product)s, printed on its cartons: on an exit, "
                "scan the pallet label instead.",
                product=product.display_name,
            )
        if self.env["stock.lot"].search_count([("name", "=", self.barcode)], limit=1):
            return _(
                "Lot code, printed on the cartons: on an exit, scan the pallet "
                "label instead."
            )
        return False

    def _wms_step_options(self):
        """Les options que l'étape courante lit."""
        return self.option_group_id.option_ids.filtered(
            lambda option: option.step == self.step and option.to_scan
        )

    def _wms_step_reads(self, *field_names):
        return bool(
            self._wms_step_options().filtered(
                lambda option: option.field_name in field_names
            )
        )

    def _wms_location_name_reason(self):
        """Le nom d'un emplacement (une position du plan) scanné ou tapé au
        lieu de son code-barres."""
        locations = (
            self.env["stock.location"]
            .search(
                [
                    ("usage", "=", "internal"),
                    "|",
                    ("name", "=", self.barcode),
                    ("complete_name", "=", self.barcode),
                ]
            )
            .filtered(lambda loc: loc.barcode != self.barcode)
        )
        if not locations:
            return False
        # Plusieurs emplacements portent ce nom : en nommer un serait au hasard,
        # le message dit le nom lu, sans chemin.
        name = locations.display_name if len(locations) == 1 else self.barcode
        options = self._wms_step_options()
        if not options:
            # Une étape qui ne lit aucun code : ni étiquette à scanner, ni liste
            # de ce qu'elle lit ; le texte d'OCA reste.
            return False
        if self._wms_step_reads("location_id", "location_dest_id"):
            return _(
                "%(location)s is a location name, not its barcode: scan the label "
                "of the location, or of its level.",
                location=name,
            )
        return _(
            "%(location)s is a location name, not a barcode: this step reads "
            "%(expected)s.",
            location=name,
            expected=", ".join(options.mapped("name")),
        )

    def _wms_location_barcode_reason(self):
        """Le code-barres d'un emplacement interne lu à une étape qui ne lit
        pas d'emplacement (signalement du 13 novembre 2026). L'emplacement de
        prise, celui de l'écran ou de la palette à l'écran, ou à défaut celui
        d'une ligne ouverte de la ligne guidée, est confirmé sans rien changer ;
        un autre est refusé. Renvoie ``(confirmé, texte)``."""
        if self._wms_step_reads("location_id", "location_dest_id"):
            return False, False
        # Le code-barres n'est unique que par société : les emplacements des
        # sociétés actives, ou partagés, celui de prise d'abord.
        locations = self.env["stock.location"].search(
            [
                ("usage", "=", "internal"),
                ("barcode", "=", self.barcode),
                ("company_id", "in", self.env.companies.ids + [False]),
            ]
        )
        if not locations:
            return False, False
        expected = ", ".join(self._wms_step_options().mapped("name"))
        sources = (self.location_id | self.package_id.location_id).filtered(
            lambda loc: loc.usage == "internal"
        )
        if self.todo_line_id and not self.location_id and not self.package_id:
            # Avant la palette, l'écran guidé n'a pas de source : celles des
            # lignes ouvertes de la ligne qu'OCA guide (tâche 558). Une ligne
            # est ouverte tant que sa prise reste sous sa quantité : cochée
            # prise par OCA en partie, elle attend encore le reste. La ligne
            # vide qu'OCA pose sur chaque bon d'un lot de transferts ne prend
            # rien : sa quantité nulle n'attend aucune prise.
            sources = (
                self.todo_line_id.line_ids.filtered(
                    lambda line: line.state not in ("done", "cancel")
                    and line.uom_id.compare(line.qty_picked, line.quantity) < 0
                )
                .location_id.filtered(lambda loc: loc.usage == "internal")
            )
        location = (locations & sources)[:1] or locations[:1]
        if location in sources:
            if not expected:
                return True, _(
                    "Location %(location)s confirmed.", location=location.display_name
                )
            return True, _(
                "Location %(location)s confirmed: scan %(expected)s.",
                location=location.display_name,
                expected=expected,
            )
        # La palette à l'écran dit d'où l'on prend, mieux que l'écran.
        source = (self.package_id.location_id or self.location_id).filtered(
            lambda loc: loc.usage == "internal"
        )
        if source and expected:
            return False, _(
                "%(location)s is not the location to take from (%(source)s): this "
                "step reads %(expected)s.",
                location=location.display_name,
                source=source.display_name,
                expected=expected,
            )
        if source:
            return False, _(
                "%(location)s is not the location to take from (%(source)s).",
                location=location.display_name,
                source=source.display_name,
            )
        if expected:
            return False, _(
                "%(location)s is not the location to take from: this step reads "
                "%(expected)s.",
                location=location.display_name,
                expected=expected,
            )
        return False, False

    def _wms_no_transfer_reason(self):
        """L'écran d'un type, sans bon : rien n'y est attendu."""
        if self.picking_id or self.picking_mode != "picking":
            return False
        return _("No transfer on this screen: open an operation from the list to scan it.")

    def _wms_whole_pallet_counted_at_scan(self, identity_before):
        """Le scan qui vient de lire une palette que la sortie prend entière la
        compte, sans « Enregistrer » (décision de Rachid du 2 novembre 2026) :
        sa quantité est connue, la taper ou la confirmer n'apportait rien.

        Une exception à la règle du 30 octobre 2026 (« une proposition, jamais
        une prise »), pour la sortie seulement : le groupe garde la
        confirmation manuelle, et tout autre écran attend toujours
        « Enregistrer ». Seule la proposition intacte de ce scan est prise :
        OCA a demandé de vérifier et de confirmer (``message_type`` « info »,
        donc rien d'obligatoire ne manque), la quantité est celle de la palette
        entière. Une palette partielle n'a pas de proposition, une quantité
        tapée n'en est plus une, et une palette choisie à la main n'est pas un
        scan. La confirmation contrôle encore tout ce qu'elle contrôlait."""
        self.ensure_one()
        if (
            self.picking_type_code != "outgoing"
            or self.manual_entry
            or self.message_type != "info"
            or not self.package_id
            or self._wms_proposal_identity() == identity_before
        ):
            return False
        whole = self._wms_whole_pallet_qty()
        uom = self.product_uom_id or self.product_id.uom_id
        return bool(
            whole
            and uom
            and not uom.compare(self.product_qty, whole)
            and not uom.compare(self.wms_proposed_qty, whole)
        )

    def action_clean_package(self):
        self.wms_scan_count_success = False
        self.wms_scan_count_receipt = False
        before = self._wms_proposal_state()
        res = super().action_clean_package()
        self._wms_drop_stale_proposal(before)
        return res

    def action_clean_product(self):
        self.wms_scan_count_success = False
        self.wms_scan_count_receipt = False
        before = self._wms_proposal_state()
        res = super().action_clean_product()
        self._wms_drop_stale_proposal(before)
        return res

    def action_clean_lot(self):
        self.wms_scan_count_success = False
        self.wms_scan_count_receipt = False
        before = self._wms_proposal_state()
        res = super().action_clean_lot()
        self._wms_drop_stale_proposal(before)
        return res

    @api.onchange("package_id", "result_package_id", "product_id", "lot_id", "lot_name")
    def onchange_wms_stale_proposal(self):
        # En saisie manuelle, le champ est déjà changé : l'état d'avant est
        # celui de l'écran enregistré, au dernier scan ou bouton.
        if self.manual_entry and self._origin:
            self.wms_scan_count_success = False
            self.wms_scan_count_receipt = False
            self._wms_follow_typed_lot()
            self._wms_drop_stale_proposal(self._origin._wms_proposal_state())
            if self.lot_id and self.package_id == self.wms_scanned_package_id:
                self._wms_go_to_pallet_card()

    def _wms_follow_typed_lot(self):
        """À la réception, le lot tapé à la main remplace le lot lu : celui de
        ce nom pour l'article, sinon aucun, et la confirmation crée le lot tapé
        (``process_lot_before_done``). L'écran ne montre que le nom ; le lot lu
        restait celui de la ligne, et la quantité proposée pour le lot tapé lui
        allait (relecture du 30 octobre 2026)."""
        if (
            self.picking_type_code != "incoming"
            or not self.lot_id
            or self.lot_name == self.lot_id.name
        ):
            return
        name = self.lot_name
        lot = self.env["stock.lot"]
        if name:
            lot = lot.search(
                [("name", "=", name), ("product_id", "=", self.product_id.id)],
                limit=1,
            )
        self.lot_id = lot
        self.lot_name = name

    def _wms_proposal_identity(self):
        """Ce à quoi une quantité proposée appartient : la palette rangée à la
        réception, la palette prise ailleurs, avec l'article et le lot."""
        if self.picking_type_code == "incoming":
            return (self.result_package_id, self.product_id, self.lot_name)
        return (self.package_id, self.product_id, self.lot_id)

    def _wms_proposed_qty(self):
        """La quantité que l'écran propose pour ce qu'il montre ; 0 sinon."""
        return self._wms_whole_pallet_qty() or self._wms_controlled_pallet_qty()

    def _wms_whole_pallet_qty(self):
        """La quantité de la palette que la sortie prend entière ; 0 sinon.

        Seul un écran qui attend la confirmation la reçoit. La palette à
        plusieurs lots la recevait aussi dans un groupe qui confirme seul : son
        scan la prenait toute (relecture du 30 octobre 2026). À la sortie, le
        scan qui la reçoit la compte aussitôt (décision de Rachid du 2 novembre
        2026, ``_wms_whole_pallet_counted_at_scan``). Sa prise entière à la
        confirmation (``_wms_whole_pallet_taken``) ne change pas."""
        if not self.option_group_id.is_manual_confirm:
            return 0.0
        whole = (
            self._wms_whole_pallet_lot_quants()
            or self._wms_whole_pallet_one_lot_quants()
        )
        return sum(whole.mapped("quantity"))

    def _wms_propose(self, qty):
        """Mettre ``qty`` à l'écran comme sa proposition, et la retenir."""
        self.product_qty = qty
        self.wms_proposed_qty = qty

    def _wms_proposal_state(self):
        """Ce que l'écran montre, et sa quantité si c'est encore celle qu'il a
        proposée : la retenue, pas un nouveau calcul, qu'une fiche corrigée ou
        un stock bougé depuis rendraient autre."""
        proposed = self.wms_proposed_qty
        uom = self.product_uom_id or self.product_id.uom_id
        if proposed and uom and not uom.compare(self.product_qty, proposed):
            return self._wms_proposal_identity(), self.product_qty
        return self._wms_proposal_identity(), None

    def _wms_drop_stale_proposal(self, before):
        """Une proposition ne survit pas à sa palette (relecture du 29 octobre
        2026) : la palette, l'article ou le lot de l'écran changés, la quantité
        encore proposée devient celle de ce que l'écran montre, 0 s'il n'en a
        pas. Sinon l'écran d'une palette non proposée gardait la quantité de la
        précédente, prête à être confirmée, et un autre lot tapé à la main
        celle du premier (relecture du 30 octobre 2026). Une quantité tapée
        reste, mais son ancien marqueur de proposition ne suit pas l'identité."""
        identity, proposal = before
        if self._wms_proposal_identity() == identity:
            return
        if proposal is not None and self.product_qty == proposal:
            self._wms_propose(self._wms_proposed_qty())
        elif self.product_qty != self.wms_proposed_qty:
            self.wms_proposed_qty = 0.0

    def _wms_controlled_pallet_qty(self):
        """La quantité que la fiche de contrôle a constatée pour la palette,
        l'article et le lot de l'écran, à la réception ; 0 sinon.

        La validation écrit cette quantité sur la ligne de chaque palette
        (``wms_reception_control``, ``_wms_align_expected_moves_on_control``) :
        la taper au rangement ne servait à rien (rejeu MKZ du 29 octobre 2026).
        Une palette dont une part de cet article et de ce lot est déjà scannée
        n'est pas proposée : un nouveau scan la compte (palette rangée
        ailleurs), la proposer entière la compterait deux fois ; les autres
        lots de la palette gardent la leur. La
        proposition ne prend rien : seul un écran qui attend la confirmation
        la reçoit.
        """
        self.ensure_one()
        picking = self.picking_id
        pallet = self.result_package_id
        product = self.product_id
        if (
            picking.picking_type_id.code != "incoming"
            or not self.option_group_id.is_manual_confirm
            or not pallet
            or not product
            or (product.tracking and not self.lot_name)
        ):
            return 0.0
        if picking.move_line_ids.filtered(
            lambda line: line.barcode_scanned
            and line.state not in ("done", "cancel")
            and pallet in (line.result_package_id | line.wms_scan_package_id)
            and line.product_id == product
            and (
                not product.tracking
                or (line.lot_id.name or line.lot_name) == self.lot_name
            )
        ):
            return 0.0
        lines = picking.wms_reception_control_ids.line_ids.filtered(
            lambda line: line.pallet_id.package_id == pallet
            and line.product_id == product
            and (not product.tracking or line.lot_id.name == self.lot_name)
        )
        uom = self.product_uom_id or product.uom_id
        return sum(
            line.uom_id._compute_quantity(line.quantity, uom, round=False)
            for line in lines
        )

    def _wms_note_scanned_destination(self, replaced=False):
        """Noter la destination de l'écran comme scannée.

        Pour un geste qui vaut le scan de cette destination, venu de
        ``wms_scan_suggestion`` : un libellé de niveau résolu en position, une
        proposition prise. Avec ``replaced``, Odoo a déplacé la destination
        depuis ``replaced`` : elle n'est notée que si ``replaced`` était la
        destination scannée.
        """
        self.ensure_one()
        if replaced and self.wms_scanned_location_dest_id != replaced:
            return
        self._wms_set_scan_evidence(
            {"wms_scanned_location_dest_id": self.location_dest_id.id}
        )

    def _wms_record_putaway_scan(self, lines):
        """Noter la palette et l'emplacement scannés sur les lignes confirmées
        d'un rangement armé, s'ils sont encore ceux de l'écran.

        La saisie manuelle ne crée aucune preuve, mais garde celle des scans
        faits avant elle : seule compte l'égalité avec ce qui a été lu. La
        palette est le colis pris au rangement interne, le colis de
        destination à la réception (``_wms_putaway_pallet`` de la ligne) ; le
        type de la ligne en décide, jamais le code de l'écran.
        """
        package = self.wms_scanned_package_id
        location = self.wms_scanned_location_dest_id
        if not package or not location or location != self.location_dest_id:
            return
        lines.filtered(
            lambda line: line.picking_id.picking_type_id.code
            in ("incoming", "internal")
            and line.picking_id.picking_type_id.wms_scan_required
            and line._wms_putaway_pallet() == package
            and self._wms_putaway_pallet(line) == package
            and line.location_dest_id == location
        )._wms_record_putaway_scan(package, location)

    def _wms_putaway_pallet(self, line):
        """La palette que l'écran range sur ``line`` : son colis de
        destination à la réception, son colis pris ailleurs."""
        if line.picking_id.picking_type_id.code == "incoming":
            return self.result_package_id
        return self.package_id

    def _wms_retained_putaway_destination(self):
        """L'emplacement que la fiche de contrôle retient pour la palette
        scannée sur une réception armée : la quarantaine d'une palette non
        conforme, sinon l'emplacement validé ; vide sans emplacement retenu.

        ``wms_reception_control`` le donne
        (``stock.picking._wms_retained_destination``) : la validation
        n'accepte que lui."""
        self.ensure_one()
        picking = self.picking_id
        package = self.wms_scanned_package_id
        if (
            not package
            or picking.picking_type_id.code != "incoming"
            or not picking.picking_type_id.wms_scan_required
        ):
            return self.env["stock.location"]
        pallet = picking.wms_reception_control_ids.line_ids.pallet_id.filtered(
            lambda pallet: pallet.package_id == package
        )[:1]
        if not pallet:
            return self.env["stock.location"]
        return picking._wms_retained_destination(pallet)[0]

    def _wms_astray_putaway_lines(self):
        """Les lignes de la palette scannée notées ailleurs qu'à l'emplacement
        retenu, quand l'écran la scanne à cet emplacement ; vide sinon."""
        self.ensure_one()
        location = self.wms_scanned_location_dest_id
        retained = self._wms_retained_putaway_destination()
        if not retained or location != retained or location != self.location_dest_id:
            return self.env["stock.move.line"]
        package = self.wms_scanned_package_id
        return self.picking_id.move_line_ids.filtered(
            lambda line: line.wms_scan_package_id == package
            and line.wms_scan_location_dest_id
            and line.wms_scan_location_dest_id != location
            and line.state not in ("done", "cancel")
        )

    def _wms_pallet_scanned_qty(self):
        """La quantité de l'article (et du lot) de l'écran déjà scannée sur la
        palette, où qu'elle ait été scannée : un nouveau scan de la palette la
        compte, au lieu de l'ajouter."""
        package = self.wms_scanned_package_id
        return sum(
            self.picking_id.move_line_ids.filtered(
                lambda line: line.wms_scan_package_id == package
                and line.state not in ("done", "cancel")
                and line.product_id == self.product_id
                and (not self.lot_id or line.lot_id == self.lot_id)
            ).mapped("qty_picked")
        )

    def _wms_put_right_astray(self, lines):
        """Ranger à l'emplacement retenu les ``lines`` de la palette scannées
        ailleurs (recette MKZ du 27 octobre 2026) : le nouveau scan de la
        palette remplace le précédent."""
        location = self.wms_scanned_location_dest_id
        lines.write({"location_dest_id": location.id})
        lines._wms_record_putaway_scan(self.wms_scanned_package_id, location)
        return {line.id: line.qty_picked for line in lines}

    def _wms_rescan_astray_pallet(self, astray):
        """Le nouveau scan, à l'emplacement retenu, d'une palette scannée
        ailleurs. La quantité déjà scannée sur la palette compte dans celle de
        l'écran ; seul le reste passe par le scan ordinaire. Les lignes ne
        changent d'emplacement qu'une fois ce scan accepté : stock_barcodes
        refuse en rendant ``False``, sans lever d'erreur qui annulerait une
        écriture faite avant."""
        asked = self.product_qty
        scanned = self._wms_pallet_scanned_qty()
        rest = asked - scanned
        compare = self.product_id.uom_id.compare(rest, 0)
        if compare < 0:
            # La palette passe entière : une quantité moindre ne dirait pas
            # ce que le nouveau scan range.
            self._set_messagge_info(
                "more_match",
                _(
                    "Pallet %(pallet)s already holds %(qty)s scanned: confirm "
                    "at least that quantity to store the whole pallet here.",
                    pallet=self.wms_scanned_package_id.name,
                    qty=scanned,
                ),
            )
            self._set_focus_on_qty_input("product_qty")
            return False
        if compare == 0:
            return self._wms_put_right_astray(astray)
        self.product_qty = rest
        # Le contexte ne fait que sauter cette reprise : forgé, il rend le
        # scan ordinaire.
        res = self.with_context(
            wms_pallet_rescan_counted=True
        )._process_stock_move_line()
        if not res:
            self.product_qty = asked
            return res
        self._wms_put_right_astray(astray)
        return res

    def action_confirm(self):
        """Dire où ranger une palette scannée ailleurs qu'à l'emplacement que
        sa fiche retient, et qu'un nouveau scan l'y a rangée : la validation
        refuserait sinon sans que l'écran l'ait dit."""
        if len(self) == 1:
            self._wms_check_scan_generation()
        self._wms_note_scan_confirmation()
        if len(self) != 1:
            return super().action_confirm()
        self.wms_scan_count_success = False
        self.wms_scan_count_receipt = False
        counted = self.package_id
        eligible = bool(
            self.picking_type_code == "outgoing"
            and counted
            and counted == self.wms_scanned_package_id
            and not self.env.context.get("force_create_move")
        )
        pickings = self.env["stock.picking"]
        if eligible:
            # Without a picking on the screen, the native confirm takes the
            # candidate among these moves' pickings (``_search_candidate_picking``).
            pickings = (
                self._wms_exit_pickings()
                or self.env["stock.move"]
                .search(self._prepare_stock_moves_domain())
                .picking_id
            )
        before = {
            line.id: line.qty_picked
            for line in self._wms_counted_package_lines(pickings, counted)
        }
        # Lus avant : la confirmation vide la palette et la destination.
        package = self.wms_scanned_package_id
        counted_uom = self.product_uom_id or self.product_id.uom_id
        location = self.location_dest_id
        retained = self._wms_retained_putaway_destination()
        put_right = retained and self._wms_astray_putaway_lines()
        screen = self
        if retained and location != retained:
            # The reminder below follows the save: heard as an error, never
            # after the bell of a success (task 542).
            screen = self.with_context(**{_REMINDER_SOUND_KEY: _REMINDER_SOUND})
        res = super(WizStockBarcodesReadPicking, screen).action_confirm()
        if res and eligible:
            # Read after the confirm, which may have chosen the picking.
            pickings |= self._wms_exit_pickings()
            lines = self._wms_counted_package_lines(pickings, counted)
            uom = counted_uom
            added = sum(
                line.uom_id._compute_quantity(
                    line.qty_picked - before.get(line.id, 0), uom, round=False
                )
                for line in lines
                if line.uom_id.compare(line.qty_picked, before.get(line.id, 0)) > 0
            )
            self.wms_scan_count_success = bool(added)
            if added and not self.picking_batch_id:
                self.wms_scan_count_receipt = _(
                    "Recorded · %(pallet)s · +%(quantity)s %(unit)s",
                    pallet=counted.name,
                    quantity=formatLang(
                        self.env,
                        uom.round(added),
                        digits=self.env["decimal.precision"].precision_get("Product Unit"),
                    ),
                    unit=uom.name,
                )
        if not res or not retained:
            return res
        if location != retained:
            self._set_messagge_info(
                "info_page",
                _(
                    "Pallet %(pallet)s must be stored at %(location)s, the "
                    "location its control sheet retains: store it there, then "
                    "scan the pallet again and scan that location or the label "
                    "of its level, or tap « Utiliser la proposition ».",
                    pallet=package.name,
                    location=retained.display_name,
                ),
            )
        elif put_right:
            self._set_messagge_info(
                "info_page",
                _(
                    "Pallet %(pallet)s scanned again: it is now stored at "
                    "%(location)s.",
                    pallet=package.name,
                    location=retained.display_name,
                ),
            )
        return res

    def _wms_counted_package_lines(self, pickings, package):
        return _exit_lines(pickings).filtered(
            lambda line: line.package_id == package
            and line.picking_id.picking_type_id.code == "outgoing"
        )

    def play_sounds(self, res):
        if self.env.context.get(_REMINDER_SOUND_KEY) is _REMINDER_SOUND:
            res = False
        buffer = self.env.context.get(_SOUND_BUFFER_KEY)
        if isinstance(buffer, _SoundBuffer):
            buffer.sounds.append("ok" if res else "ko")
            return None
        return super().play_sounds(res)

    def _wms_drop_stored_destination(self):
        """Écarter un colis de destination qui contient du stock, à la sortie."""
        destination = self.result_package_id
        if (
            self.picking_type_code == "outgoing"
            and destination
            and destination.quant_ids.filtered(lambda quant: quant.quantity > 0)
        ):
            self.result_package_id = False

    def set_info_from_quants(self, quants):
        # Une palette lue par son code-barres ne prend que le stock de son colis,
        # pas celui d'un colis qui porte le même nom.
        pallet_package = self.env.context.get("wms_pallet_package_id")
        if pallet_package:
            quants = quants.filtered(lambda q: q.package_id.id == pallet_package)
            if not quants:
                # Rien de la palette n'est lu : l'écran ne la montre pas, et
                # ``process_barcode_package_id`` refuse alors la lecture.
                self.package_id = False
                return None
        # ``stock_barcodes`` remplace la destination par la palette scannée,
        # cadenas ou non : la destination verrouillée est remise.
        locked = self.keep_result_package and self.result_package_id
        previous_identity = self._wms_proposal_identity()
        previous_package = self.package_id
        res = super().set_info_from_quants(quants)
        if locked and self.picking_type_code == "outgoing":
            self.result_package_id = locked
        # Au transfert interne, sans cadenas, la palette à plusieurs quants qui
        # part entière devient sa propre destination, comme ``stock_barcodes``
        # le fait pour celle d'un seul : l'écran l'affiche, et un autre colis
        # choisi ensuite se lit à la confirmation. Celle qui ne part pas
        # entière garde la destination d'OCA : prise en partie dans son colis,
        # elle serait à deux emplacements (relecture du 2 novembre 2026).
        if (
            self.picking_type_code == "internal"
            and self.package_id
            and len(quants) > 1
            and not self.keep_result_package
        ):
            previous_destination = self.result_package_id
            self.result_package_id = self.package_id
            if not self._wms_whole_pallet_lot_quants():
                self.result_package_id = previous_destination
        self._wms_drop_stored_destination()
        # Un motif donné pour une palette ne vaut pas pour la suivante.
        if self.package_id != previous_package:
            self.wms_swap_reason = False
            self.wms_alternative_photo = False
            self.wms_alternative_original_package_id = False
        if self._wms_proposal_identity() != previous_identity:
            self.wms_proposed_qty = 0.0
        # La palette à plusieurs lots que la sortie prend entière : sa quantité
        # est proposée, aucun lot n'est à choisir (recette MKZ C.3). Celle d'un
        # lot, ou sans lot, l'est aussi (rejeu MKZ du 29 octobre 2026).
        whole = self._wms_whole_pallet_qty()
        if whole:
            self._wms_propose(whole)
        return res

    def _wms_stored_quants(self, package):
        """Le stock d'une palette : ses quants en emplacement interne."""
        return package.quant_ids.filtered(
            lambda quant: quant.quantity > 0 and quant.location_id.usage == "internal"
        )

    def _wms_whole_pallet_one_lot_quants(self):
        """Les quants de la palette d'un lot, ou sans lot, scannée quand la
        sortie la prend entière ; vide sinon.

        ``stock_barcodes`` ne propose aucune quantité sur l'écran de sortie :
        chaque palette se tapait, même entière. La palette n'est proposée que
        si elle est réservée par le bon, pas encore scannée, sans carton
        réservé par un autre bon (la réservation de ses quants ne dépasse pas
        celle des lignes du bon sur elle), et si toutes les palettes
        réservées de l'article tiennent entières dans ce qui reste à prendre :
        aucune n'a alors à être entamée, du vrac réservé à côté ou non
        (relecture du 30 octobre 2026). Une palette qui doit être entamée se
        tape, comme avant.
        """
        self.ensure_one()
        none = self.env["stock.quant"]
        product = self.product_id
        package = self.package_id
        picking = self._wms_pallet_picking()
        if picking.picking_type_id.code != "outgoing" or not package or not product:
            return none
        quants = self._wms_stored_quants(package)
        # Le lot de l'écran, vidé ou choisi à la main, doit être celui de la
        # palette (relecture du 30 octobre 2026).
        if (
            quants.product_id != product
            or len(quants.lot_id) > 1
            or self.lot_id != quants.lot_id
        ):
            return none
        moves = picking.move_ids.filtered(
            lambda move: move.product_id == product
            and move.state not in ("done", "cancel")
        )
        lines = moves.move_line_ids.filtered(
            lambda line: line.state not in ("done", "cancel")
        )
        unscanned = lines.filtered(lambda line: not line.barcode_scanned)
        if (
            self._wms_pallet_lines(picking.move_line_ids, package).filtered(
                lambda line: line.barcode_scanned
            )
            or not unscanned.filtered(
                lambda line: line.package_id == package
                and line.lot_id == quants.lot_id
            )
            or product.uom_id.compare(
                sum(quants.mapped("reserved_quantity")),
                sum(
                    lines.filtered(lambda line: line.package_id == package).mapped(
                        "quantity_product_uom"
                    )
                ),
            )
            > 0
        ):
            return none
        # Tout le stock de l'article sur chaque palette réservée, tous lots :
        # une palette dont un lot seul est réservé est entamée elle aussi.
        reserved_stock = sum(
            sum(
                self._wms_stored_quants(line_package)
                .filtered(lambda quant: quant.product_id == product)
                .mapped("quantity")
            )
            for line_package in unscanned.package_id
        )
        remaining = sum(moves.mapped("product_qty")) - self._wms_picked_qty(
            lines, product
        )
        if product.uom_id.compare(reserved_stock, remaining) > 0:
            return none
        return quants

    def _wms_whole_pallet_lot_quants(self):
        """Les quants de la palette scannée quand la sortie la prend entière
        sans qu'un lot soit à choisir ; vide sinon.

        ``stock_barcodes`` ne pose le lot que si la palette n'en porte qu'un :
        avec deux lots, il attend un lot que l'écran de sortie ne lit pas, et la
        confirmation ne prend rien. Ici, la palette ne porte que l'article
        scanné, en plusieurs lots, et tient dans ce qui reste à prendre de cet
        article sur le bon : la confirmation prend chaque lot sur sa ligne.
        Une palette dont une ligne du bon est déjà scannée n'est plus entière :
        ses lots se prennent un à un, comme avant. Une palette dont un lot
        n'est pas réservé sur elle par le bon ne l'est pas non plus : la
        prendre toute sortirait ce lot hors de la réservation, et la palette
        réservée suivante serait refusée (rejeu MKZ du 25 octobre 2026).
        Le transfert interne (transfert correctif, réorganisation) la prend
        de même : son écran exige le lot sans le lire, et la palette à deux
        lots y restait à l'étape de la palette (ligne 134 de la liste MKZ).
        """
        self.ensure_one()
        quants = self.env["stock.quant"]
        product = self.product_id
        picking = self._wms_pallet_picking()
        # Sur un lot de transferts, seule la sortie la prend entière (tâche
        # 534) ; le transfert interne garde l'écran de son seul bon.
        codes = ("outgoing", "internal") if self.picking_id else ("outgoing",)
        if (
            picking.picking_type_id.code not in codes
            or not self.package_id
            or not product.tracking
            or self.lot_id
        ):
            return quants
        quants = self.package_id.quant_ids.filtered(
            lambda quant: quant.quantity > 0 and quant.location_id.usage == "internal"
        )
        if (
            quants.product_id != product
            or len(quants.lot_id) < 2
            or self._wms_pallet_lines(
                picking.move_line_ids, self.package_id
            ).filtered(lambda line: line.barcode_scanned)
        ):
            return self.env["stock.quant"]
        # La réservation se lit à ses lignes : chaque lot de la palette doit y
        # être réservé sur elle pour tout ce qu'elle en porte ; un lot sans la
        # sienne, ou en partie seulement, n'est pas réservé (relecture du
        # 2 novembre 2026).
        reserved = picking.move_line_ids.filtered(
            lambda line: line.package_id == self.package_id
            and line.state not in ("done", "cancel")
        )
        for lot in quants.lot_id:
            on_pallet = sum(
                quants.filtered(lambda quant, lot=lot: quant.lot_id == lot).mapped(
                    "quantity"
                )
            )
            reserved_lot = sum(
                reserved.filtered(lambda line, lot=lot: line.lot_id == lot).mapped(
                    "quantity_product_uom"
                )
            )
            if product.uom_id.compare(on_pallet, reserved_lot) > 0:
                return self.env["stock.quant"]
        if self.picking_type_code == "internal" and not self._wms_internal_pallet_moves_whole(
            reserved
        ):
            return self.env["stock.quant"]
        # Une palette dont un autre bon réserve une part n'est pas entière
        # pour celui-ci, comme au chemin à un lot.
        if (
            product.uom_id.compare(
                sum(quants.mapped("reserved_quantity")),
                sum(reserved.mapped("quantity_product_uom")),
            )
            > 0
        ):
            return self.env["stock.quant"]
        moves = picking.move_ids.filtered(
            lambda move: move.product_id == product
            and move.state not in ("done", "cancel")
        )
        remaining = sum(moves.mapped("product_qty")) - self._wms_picked_qty(
            moves.move_line_ids, product
        )
        if product.uom_id.compare(sum(quants.mapped("quantity")), remaining) > 0:
            return self.env["stock.quant"]
        return quants

    def _wms_internal_pallet_moves_whole(self, reserved):
        """Au transfert interne, la palette se prend entière seulement quand le
        scan correspond exactement à ses lignes réservées : un seul mouvement,
        celui de la ligne guidée (l'écran guidé ne traite que lui), chaque ligne
        avec la palette pour colis de destination (elle se déplace dans son
        colis), et la destination de l'écran vide ou la palette elle-même (un
        autre colis, verrouillé ou choisi, la reconditionnerait). Dans tout
        autre cas, ses lots se prennent un à un, comme avant (relecture du
        2 novembre 2026, décision du pilote)."""
        destination = self.result_package_id
        guided = self.option_group_id.barcode_guided_mode == "guided"
        return (
            len(reserved.move_id) == 1
            and (not guided or reserved.move_id <= self.todo_line_id.stock_move_ids)
            and all(line.result_package_id == self.package_id for line in reserved)
            and (not destination or destination == self.package_id)
        )

    def _wms_whole_pallet_taken(self):
        """Les quants de la palette entière, si l'écran la prend toute."""
        quants = self._wms_whole_pallet_lot_quants()
        if quants and not self.product_id.uom_id.compare(
            sum(quants.mapped("quantity")), self.product_qty
        ):
            return quants
        return self.env["stock.quant"]

    def _option_required_hook(self, option_required):
        if option_required.field_name == "lot_id" and self._wms_whole_pallet_taken():
            return True
        return super()._option_required_hook(option_required)

    def check_lot_contidion(self):
        if self._wms_whole_pallet_taken():
            return True
        return super().check_lot_contidion()

    def _get_candidate_line_domain(self):
        domain = super()._get_candidate_line_domain()
        if self.picking_type_code in ("outgoing", "incoming"):
            # Odoo pose la palette en destination de la ligne réservée quand
            # la réservation la prend entière ; à la réception, la ligne en
            # attente n'a pas encore de palette, et la palette scannée la
            # laissait de côté pour en créer une autre (recette MKZ W.1 du
            # 5 novembre 2026 : 160 pour une demande de 80). Une ligne pas
            # encore scannée se reprend quelle que soit sa destination ; une
            # ligne scannée garde le colis où le magasinier l'a mise.
            domain = [
                leaf for leaf in domain if leaf[0] != "result_package_id"
            ] + [
                "|",
                ("barcode_scanned", "=", False),
                ("result_package_id", "=", self.result_package_id.id),
            ]
        return domain

    def _update_stock_move_line(self, line, sml_vals):
        # Une ligne de réception ne réserve aucun stock : elle prend la
        # quantité scannée. Gardant toute la demande, la ligne remplie par la
        # première palette restait à côté de celle de la palette suivante, et
        # la réception dépassait sa demande.
        if (
            self.picking_type_code == "incoming"
            and "qty_picked" in sml_vals
            and line.move_id._should_bypass_reservation(line.location_id)
        ):
            sml_vals = dict(sml_vals, quantity=sml_vals["qty_picked"])
        return super()._update_stock_move_line(line, sml_vals)

    def action_done(self):
        # La confirmation de l'écran pose la marque « scannée » des lignes
        # (``stock_barcodes`` : ``_process_stock_move_line``, ``done_forced``) :
        # elle seule en a la permission. « Forcer » marque « done_forced » les
        # lignes de l'écran : sur une sortie armée, la règle de « terminée » y
        # tient à l'écriture de la ligne (``stock_move_line``). Il pose le scan
        # des lignes avant ce refus : un point de sauvegarde l'annule avec lui.
        if self.env.context.get("force_create_move") and not self.env.su:
            # Sans palette lue d'un code, les lignes que « Forcer » marque
            # « scannées » ne le sont pas : sur une sortie armée, au
            # responsable, une note par ligne au bon qui la reçoit. Jugé après
            # coup, sur ce qui a été marqué : rien de marqué, rien de noté
            # (relectures 19 et 20, décisions du lead du 04/11/2026).
            unread = not (
                self.package_id and self.package_id == self.wms_scanned_package_id
            )
            # Sans bon sur l'écran, OCA prend le sien parmi les bons des
            # mouvements candidats pendant la confirmation (relecture 23).
            pickings = self._wms_exit_pickings() or self.env["stock.move"].search(
                self._prepare_stock_moves_domain()
            ).picking_id
            # Une marque qui ne vaut pas sur sa sortie armée (prise hors de la
            # règle armée) n'en dispense pas (relecture codex de la tâche 462).
            scanned = set(
                _exit_lines(pickings)
                .filtered(
                    lambda line: line.barcode_scanned
                    and mark_counts_on(line, line.picking_id)
                )
                .ids
            )
            with self.env.cr.savepoint():
                result = super(
                    WizStockBarcodesReadPicking, with_scan_mark_guard(self)
                ).action_done()
                marked = _exit_lines(pickings).filtered(
                    lambda line: unread
                    and line.barcode_scanned
                    and line.id not in scanned
                    and wms_scan_armed(line.picking_id)
                )
                trace = [(line.picking_id, line_note_values(line)) for line in marked]
                check_forced(self.env, trace)
            post_forced_notes(self.env, trace)
        else:
            result = super(
                WizStockBarcodesReadPicking, with_scan_mark_guard(self)
            ).action_done()
        if result:
            # A kept screen can bypass action_clean_values after a count.
            # Its visible quantity is OCA's to retain; only the old proposal ends.
            self.wms_proposed_qty = 0.0
        return result

    def _process_stock_move_line(self):
        return with_scan_mark_guard(self)._wms_process_stock_move_line()

    def _wms_process_stock_move_line(self):
        self._wms_lock_alternative_count()
        if not self._wms_retained_alternative_plan_matches():
            raise UserError(_(
                "The planned pallet reservation is missing or changed; reserve it again."
            ))
        self._wms_lock_scan_packages()
        if self._wms_unresolved_pallet_issue():
            self._wms_refuse_pallet_at_confirmation(
                _(
                    "Pallet %(pallet)s has an unresolved photo report. "
                    "Prepare another planned pallet or ask the coordinator "
                    "to decide its replacement.",
                    pallet=self.package_id.name,
                )
            )
            return False
        allowed, issue_report, issue_decision = self._wms_issue_scan_decision()
        if not allowed:
            return False
        scan = with_issue_root_scan(self, issue_report) if issue_report else self
        astray = (
            not self.env.context.get("wms_pallet_rescan_counted")
            and self._wms_astray_putaway_lines()
        )
        if astray:
            return self._wms_rescan_astray_pallet(astray)
        package = self.package_id
        approved = self._wms_approved_alternative()
        if approved:
            if approved.picking_id.batch_id or self.picking_batch_id:
                raise UserError(_(
                    "Alternative pallets in a batch require a separate approved workflow."
                ))
            approved._wms_validate_approved_for_scan()
        # Lu avant que le scan ne pose sa ligne : la palette scannée y serait.
        reserved = self._wms_swap_reserved_packages()
        replaced = (
            issue_report.planned_package_id if issue_report
            else reserved and self._wms_swap_replaced_package(reserved)
        )
        reason = (
            issue_decision.reason if issue_report
            else (self.wms_swap_reason or "").strip()
        )
        # Une palette restée d'une confirmation précédente emporterait ces
        # cartons avec elle ; un refus la rend à l'écran.
        destination = self.result_package_id
        self._wms_drop_stored_destination()
        # Le bon qui reçoit la palette n'est connu qu'après la répartition
        # d'OCA : sur un lot de transferts, elle va à la première carte en
        # attente de l'article, quel que soit son bon (relecture de la tâche
        # 534). Ce bon doit être celui du client de la palette, sinon rien
        # n'est pris. Une palette comptée au-delà de ce qu'elle contient,
        # toutes sorties confondues, est refusée par sa ligne (tâche 536) :
        # l'écran le dit comme ses autres refus.
        refusal = None
        try:
            with self.env.cr.savepoint() as savepoint:
                whole = scan._wms_whole_pallet_taken()
                if whole:
                    move_lines_dic = scan._wms_take_whole_pallet(whole)
                else:
                    move_lines_dic = super(
                        WizStockBarcodesReadPicking, scan
                    )._process_stock_move_line()
                lines = self.env["stock.move.line"].browse(list(move_lines_dic or ()))
                refusal = self._wms_other_client_refusal(package, lines)
                if refusal:
                    savepoint.close(rollback=True)
        except PalletOverCountError as error:
            refusal = error.args[0]
        if refusal:
            self.result_package_id = destination
            self._wms_refuse_pallet_at_confirmation(refusal)
            return False
        if self.picking_type_code == "outgoing" and package and lines:
            self._wms_settle_pallet_destination(package, lines.picking_id)
        self._wms_record_putaway_scan(lines)
        # ``check_done_conditions`` n'a laissé passer la palette qu'avec un
        # motif ; ``replaced`` se lit sur le bon, pas sur le code de l'écran.
        if replaced and reason and lines:
            taking = self._wms_pallet_taking_lines(package, lines)
            if issue_report:
                taking = taking.filtered(
                    lambda line: line.wms_issue_report_id != issue_report
                )
            else:
                taking = taking.filtered(lambda line: not line.wms_swap_reason)
            taking._wms_record_pallet_swap(
                replaced, reason, issue_report=issue_report,
                issue_decision=issue_decision,
            )
            self.wms_swap_reason = False
        if approved and lines:
            self._wms_pallet_taking_lines(package, lines).filtered(
                lambda line: not line.wms_swap_replaced_package_id
            )._wms_record_pallet_swap(
                approved.original_package_id, approved.observation,
                approved_proposal=True,
            )
        return move_lines_dic

    def _wms_pallet_taking_lines(self, package, lines):
        """Les lignes de ``lines`` qui comptent des cartons de ``package`` :
        celles qui la portent vraiment, avec une quantité prise."""
        return self._wms_pallet_lines(lines, package).filtered(
            lambda line: not line.uom_id.is_zero(line.qty_picked)
        )

    def _wms_other_client_refusal(self, package, lines):
        """Le refus, quand une ligne de sortie qui vient de prendre la palette
        scannée est sur le bon d'un autre client que celui de la palette ;
        ``None`` sinon. Sur une sortie seule, la confirmation ne remplit que
        son bon, que ``check_done_conditions`` a déjà jugé : rien n'y change."""
        if not package:
            return None
        lines = self._wms_pallet_taking_lines(package, lines).filtered(
            lambda line: line.picking_id.picking_type_id.code == "outgoing"
        )
        owners = self._wms_pallet_owners(package)
        for picking in lines.picking_id:
            client = self._wms_exit_clients(picking)
            foreign = owners - client
            if client and foreign:
                return self._wms_other_client_message(package, foreign, client)
        return None

    def _wms_refuse_pallet_at_confirmation(self, message):
        """Le refus d'une palette à la confirmation, comme au scan : rien n'est
        pris, et la palette ne reste pas sur l'écran, ni sa preuve de scan, ni
        un motif donné pour elle."""
        self.package_id = False
        self.wms_swap_reason = False
        self._wms_set_scan_evidence({"wms_scanned_package_id": False})
        self._set_messagge_info("more_match", message)

    def _wms_announced_lot_rank(self, move):
        """Rang d'un mouvement pour le lot scanné : celui qui l'annonce, puis un
        mouvement sans lot annoncé, puis les autres."""
        return (
            move.wms_announced_lot_id != self.lot_id,
            bool(move.wms_announced_lot_id),
        )

    def _get_candidate_stock_move_lines(self, moves_todo, sml_vals):
        """Seules les lignes du mouvement qui annonce le lot scanné, s'il y en a.

        ``stock_barcodes`` remplit les lignes en attente dans l'ordre des
        mouvements, et répartit un surplus sur les suivantes : sur une palette
        déjà posée, le lot scanné se comptait sur la ligne du premier mouvement
        de l'article, ou débordait sur celle d'un autre lot annoncé. Aucune
        ligne du mouvement du lot : une ligne nouvelle lui est rattachée
        (``create_new_stock_move_line``). Sans mouvement qui l'annonce, les
        mouvements sans lot annoncé passent d'abord.
        """
        lines = super()._get_candidate_stock_move_lines(moves_todo, sml_vals)
        report = issue_root_scan_report(self)
        if report:
            picking = self._wms_pallet_picking()
            lines = lines.filtered(
                lambda line: line.package_id == self.package_id
                and line.wms_issue_report_id.root_package_id == report.root_package_id
                and report._wms_move_is_current(picking, line.move_id)
            )
        if not self.lot_id or len(moves_todo) < 2:
            return lines
        announcing = moves_todo.filtered(
            lambda move: move.wms_announced_lot_id == self.lot_id
        )
        if announcing:
            return lines.filtered(lambda line: line.move_id in announcing)
        return lines.sorted(lambda line: self._wms_announced_lot_rank(line.move_id))

    def create_new_stock_move_line(self, moves_todo, available_qty):
        """Rattacher la ligne nouvelle au mouvement qui annonce le lot scanné.

        ``stock_barcodes`` la rattache au premier mouvement de l'article. Un
        listing pose un mouvement par (article, lot) annoncé
        (``wms_reception_listing``) : chaque lot scanné y était compté sur le
        premier, les autres restaient attendus (recette MKZ du 25 octobre
        2026).
        """
        report = issue_root_scan_report(self)
        if report:
            picking = self._wms_pallet_picking()
            moves_todo = moves_todo.filtered(
                lambda move: report._wms_move_is_current(picking, move)
            )
            if len(moves_todo) != 1:
                raise UserError(_(
                    "Choose and approve this replacement from the photo "
                    "report before scan."
                ))
        if self.lot_id and len(moves_todo) > 1:
            moves_todo = moves_todo.sorted(self._wms_announced_lot_rank)
        return super().create_new_stock_move_line(moves_todo, available_qty)

    def _wms_take_whole_pallet(self, quants):
        """Prendre chaque lot de la palette comme un scan de ce lot, pour tout
        son contenu ; ``False`` si l'un n'est pas pris, comme ``stock_barcodes``.

        La palette part entière ou pas du tout : un lot refusé (numéro de série
        déjà pris, quantité au-delà de la ligne guidée) annule les lots déjà
        pris, et l'écran garde le message du refus."""
        move_lines_dic = {}
        refused = None
        # Au transfert interne, la palette arrive entière dans son colis : ses
        # lignes réservées l'ont pour destination (``action_add_entire_packs``),
        # et l'écran d'une palette à plusieurs quants n'en pose aucune ; sans
        # elle, la confirmation laissait ces lignes et en créait d'autres
        # (relecture du 2 novembre 2026). Elle ne vaut que pour cette prise ;
        # ``_wms_internal_pallet_moves_whole`` a vérifié que ces lignes l'ont
        # pour destination et que celle de l'écran est vide ou la palette.
        previous_destination = self.result_package_id
        if self.picking_type_code == "internal":
            self.result_package_id = self.package_id
        with self.env.cr.savepoint() as savepoint:
            for lot in quants.lot_id:
                self.lot_id = lot
                self.product_qty = sum(
                    quants.filtered(
                        lambda quant, lot=lot: quant.lot_id == lot
                    ).mapped("quantity")
                )
                taken = super()._process_stock_move_line()
                if not taken:
                    refused = (self.message_type, self.message)
                    # Base et cache reviennent à l'écran d'avant la confirmation.
                    savepoint.close(rollback=True)
                    break
                for line_id, qty in taken.items():
                    move_lines_dic[line_id] = move_lines_dic.get(line_id, 0.0) + qty
        # La palette prise entière n'est plus la destination de l'écran : la
        # palette suivante, prise en partie, irait sinon dans son colis sans
        # que l'opérateur l'ait choisi (relecture du 2 novembre 2026).
        if (
            not refused
            and self.picking_type_code == "internal"
            and previous_destination == self.package_id
        ):
            previous_destination = self.env["stock.package"]
        self.result_package_id = previous_destination
        if refused:
            self.message_type, self.message = refused
            return False
        # L'écran revient à la palette scannée, sans lot : gardé d'une
        # confirmation à l'autre, le dernier lot pris fermerait la palette
        # suivante au scan unique.
        self.lot_id = False
        self.product_qty = sum(quants.mapped("quantity"))
        return move_lines_dic

    def _wms_picked_qty(self, lines, product):
        """Ce que les ``lines`` scannées ont pris de ``product``, dans son
        unité : leur ``qty_picked``, jamais leur réservation."""
        return sum(
            line.uom_id._compute_quantity(line.qty_picked, product.uom_id, round=False)
            for line in lines
            if line.barcode_scanned and line.product_id == product
        )

    def _wms_picked_maps_pallet(self, package, lines):
        """Les ``lines`` ont pris tout le contenu de ``package``, ni plus ni
        moins, par article et lot : le contrôle d'Odoo
        (``_check_move_lines_map_quant``) sur la quantité prise, que la
        réservation de la ligne ne dit pas."""
        taken = defaultdict(float)
        for line in lines:
            taken[line.product_id, line.lot_id] += line.uom_id._compute_quantity(
                line.qty_picked, line.product_id.uom_id, round=False
            )
        stored = defaultdict(float)
        for quant in package.contained_quant_ids:
            stored[quant.product_id, quant.lot_id] += quant.quantity
        return all(
            product.uom_id.is_zero(taken[product, lot] - stored[product, lot])
            for product, lot in set(taken) | set(stored)
        )

    def _wms_settle_pallet_destination(self, package, pickings):
        """La palette est la destination de ses lignes si, et seulement si, la
        sortie la prend entière.

        ``stock_barcodes`` en décide ligne par ligne, en comparant la ligne au
        seul lot scanné : prendre tout un lot d'une palette qui en porte deux la
        ferait partir en colis, le reste dans l'allée. Ici, les lignes scannées
        de la palette se comparent à tout son contenu, par le contrôle même
        qu'Odoo applique à la réservation (``_check_move_lines_map_quant``).
        Une ligne envoyée dans un autre colis, choisi par le magasinier, le
        garde.
        """
        lines = pickings.move_line_ids.filtered(
            lambda line: line.package_id == package
            and line.state not in ("done", "cancel")
        )
        scanned = lines.filtered("barcode_scanned")
        # Des cartons mis dans un autre colis : la palette ne part pas entière.
        repacked = scanned.filtered(
            lambda line: line.result_package_id
            and line.result_package_id != package
        )
        if scanned and not repacked and self._wms_picked_maps_pallet(package, scanned):
            lines.filtered(
                lambda line: not line.result_package_id
            ).result_package_id = package
        else:
            lines.filtered(
                lambda line: line.result_package_id == package
            ).result_package_id = False

    # ------------------------------------------------------------------
    # « Demander validation » depuis l'écran d'une réception contrôlée
    # (tâche 544) : le bouton de la réception, une fois chaque palette prouvée.
    # ------------------------------------------------------------------
    wms_can_request_validation = fields.Boolean(
        string="Validation Can Be Requested",
        compute="_compute_wms_can_request_validation",
    )

    @api.depends(
        "picking_id.state",
        "picking_id.review_ids",
        "picking_id.wms_scanner_unavailable_datetime",
        "picking_id.wms_reception_control_ids.line_ids.pallet_id",
        "picking_id.wms_reception_control_ids.line_ids.validated_location_id",
        "picking_id.move_line_ids.wms_scan_package_id",
        "picking_id.move_line_ids.wms_scan_location_dest_id",
    )
    def _compute_wms_can_request_validation(self):
        for wizard in self:
            wizard.wms_can_request_validation = bool(
                wizard._wms_request_validation_offered()
                and not wizard._wms_unproven_pallets()
            )

    def action_wms_request_validation(self):
        """Ce que fait « Demander validation » de la réception : la même
        méthode, appelée sur la réception, pour que chaque surcharge s'applique
        (le verrou de la validation finale de ``wms_picking_workflow``). La
        règle d'approbation ne change pas ; l'écran ne fait que refuser tant
        qu'une palette n'est pas prouvée."""
        self.ensure_one()
        if not self._wms_request_validation_offered():
            raise UserError(
                _(
                    "Validation is requested from the scan screen only on a "
                    "controlled reception that needs it."
                )
            )
        unproven = self._wms_unproven_pallets()
        if unproven:
            raise UserError(
                _(
                    "Validation cannot be requested yet: these pallets are not "
                    "proven at the location their control sheet retains: "
                    "%(pallets)s. Scan each pallet, then its location, on this "
                    "screen.",
                    pallets=", ".join(unproven.package_id.mapped("name")),
                )
            )
        self.picking_id.request_validation()
        # Pas ``_set_messagge_info`` : il préfixerait le dernier code lu, qui
        # n'a rien à voir avec la demande.
        self.write(
            {
                "message_type": "success",
                "message": _("Validation requested: the reception awaits its approval."),
            }
        )
        return True

    def _wms_request_validation_offered(self):
        """Le bouton de la réception (``base_tier_validation``,
        ``tier_validation_buttons``) serait offert : validation attendue, non
        rejetée, réception encore dans un état qui la demande ; et l'écran est
        celui d'une réception contrôlée (une fiche de contrôle avec des
        lignes)."""
        self.ensure_one()
        picking = self.picking_id
        return bool(
            picking
            and picking.picking_type_code == "incoming"
            and picking.wms_reception_control_ids.line_ids
            and picking.need_validation
            and picking.validation_status != "rejected"
            and not picking.hide_reviews
        )

    def _wms_unproven_pallets(self):
        """Les palettes de la fiche de contrôle que la garde du rangement
        refuserait encore, lues avant la validation.

        La garde (``stock.picking._wms_check_putaway_scan``, après
        l'alignement de ``_wms_align_expected_moves_on_control``) ne juge que
        les lignes finales ; elle se relit ici palette par palette, sur les
        mêmes règles :

        - hors réception armée d'une société 3PL, rien n'est exigé ;
        - « Scanner indisponible » déclaré, la saisie compte comme lue ;
        - une palette sans colis n'a pas d'étiquette à scanner : son colis
          naît à la validation, qui la juge (``_wms_putaway_exempt_lines``) ;
        - une palette scannée l'est à l'emplacement que la fiche retient
          (``_wms_control_destination``), chaque scan compris : sinon
          l'alignement la refuse, avec ou sans listing ;
        - sur une réception d'un listing, la palette doit avoir été scannée ;
          sans listing, son scan reste facultatif
          (``_wms_putaway_exempt_lines``).
        """
        self.ensure_one()
        picking = self.picking_id
        pallets = self.env["wms.pallet"]
        if (
            picking.picking_type_code != "incoming"
            or not picking.company_id.wms_3pl
            or not picking.picking_type_id.wms_scan_required
            or picking.wms_scanner_unavailable_datetime
        ):
            return pallets
        scan_required = bool(picking.wms_reception_listing_id)
        lines = picking.move_line_ids.filtered(
            lambda line: line.state not in ("done", "cancel")
        )
        for control_line in picking.wms_reception_control_ids.line_ids:
            package = control_line.pallet_id.package_id
            if not package:
                continue
            scans = lines.filtered(
                lambda line, p=package: line.wms_scan_package_id == p
            ).wms_scan_location_dest_id
            if not scans:
                if scan_required:
                    pallets |= control_line.pallet_id
                continue
            if scans != picking._wms_control_destination(control_line):
                pallets |= control_line.pallet_id
        return pallets
