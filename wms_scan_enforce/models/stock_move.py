# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from contextlib import nullcontext

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .stock_move_line import (
    _check_swap_lock,
    _wms_check_issue_release,
    _marked,
    check_forced,
    mark_counts_on,
    post_forced_notes,
    unmark_lines,
    wms_scan_armed,
    with_issue_cancel_release,
)
from .stock_picking import _EXIT_CONTROL_CHECKED_KEY, with_swap_lock_bypass
from .wms_alternative_pallet_proposal import (
    alternative_reservation_purpose,
    with_alternative_reservation_guard,
)

# Le choix de reliquat d'``stock_barcodes`` qui clôt la demande du mouvement à
# la validation ; « en attente » la laisse ouverte.
_CLOSING_ACTIONS = ("create_backorder", "skip_backorder")
_ALTERNATIVE_PLAN_IDENTITY = frozenset({
    "product_id", "uom_id", "product_uom_qty", "location_id",
    "picking_id", "company_id", "restrict_lot_id", "wms_restrict_pallet_id",
})


class StockMove(models.Model):
    _inherit = "stock.move"

    wms_alternative_plan_snapshot = fields.Json(
        string="Approved Pallet Plan", readonly=True, copy=False,
    )
    wms_alternative_return_origin_move_id = fields.Many2one(
        "stock.move", string="Original Pallet Move", readonly=True,
        copy=False, index=True, ondelete="restrict", check_company=True,
    )

    def _wms_current_alternative_plan(self):
        self.ensure_one()
        amounts = {}
        for line in self.move_line_ids:
            if (
                line.package_id and line.state not in ("done", "cancel")
                and self.product_id.uom_id.compare(line.quantity_product_uom, 0) > 0
            ):
                package_id = line.package_id.id
                amounts[package_id] = amounts.get(package_id, 0) + line.quantity_product_uom
        return [[package_id, amounts[package_id]] for package_id in sorted(amounts)]

    def _wms_alternative_plan_applies(self):
        self.ensure_one()
        picking = self.picking_id
        return bool(
            self.wms_alternative_plan_snapshot
            # A native split copies the server-managed origin lineage, not the
            # snapshot or the picking seal. Its proof duty survives a later
            # policy disable through that link alone.
            or self.wms_alternative_return_origin_move_id
            or picking and picking.picking_type_code == "outgoing"
            and picking.company_id.wms_3pl
            and picking.picking_type_id.wms_alternative_approval
        )

    def _wms_bind_alternative_plan(self):
        for move in self:
            if not move.wms_alternative_plan_snapshot:
                plan = move._wms_current_alternative_plan()
                if plan:
                    with_alternative_reservation_guard(move, "assign").write({
                        "wms_alternative_plan_snapshot": plan,
                    })
                    if not move.picking_id.wms_alternative_plan_bound:
                        with_alternative_reservation_guard(
                            move.picking_id, "assign"
                        ).write({"wms_alternative_plan_bound": True})
            elif move.picking_id and not move.picking_id.wms_alternative_plan_bound:
                with_alternative_reservation_guard(
                    move.picking_id, "assign"
                ).write({"wms_alternative_plan_bound": True})

    @api.model_create_multi
    def create(self, vals_list):
        purpose = alternative_reservation_purpose(self)
        if "default_wms_alternative_return_origin_move_id" in self.env.context:
            raise AccessError(_("The original pallet move lineage is server-managed."))
        if not purpose:
            for vals in vals_list:
                if vals.get("wms_alternative_return_origin_move_id"):
                    raise AccessError(_("The original pallet move lineage is server-managed."))
                vals["wms_alternative_return_origin_move_id"] = False
                if "wms_alternative_plan_snapshot" in vals:
                    raise AccessError(_("The planned pallet audit is server-managed."))
                vals["wms_alternative_plan_snapshot"] = False
        default_picking = self.default_get(["picking_id"]).get("picking_id")
        pickings = [
            self.env["stock.picking"].browse(
                vals.get("picking_id") if "picking_id" in vals else default_picking
            )
            for vals in vals_list
        ]
        if purpose != "finish" and any(
            picking._wms_has_alternative_plan() for picking in pickings if picking
        ):
            raise AccessError(_("A transfer with a planned pallet cannot add a new move."))
        guarded = any(
            picking.picking_type_code == "outgoing"
            and picking.company_id.wms_3pl
            and picking.picking_type_id.wms_alternative_approval
            for picking in pickings if picking
        )
        if not guarded:
            return super().create(vals_list)
        with self.env.cr.savepoint():
            moves = super().create(vals_list)
            if purpose != "finish" and any(
                move.picking_id not in pickings
                and move.picking_id._wms_has_alternative_plan()
                for move in moves if move.picking_id
            ):
                raise AccessError(_(
                    "A transfer with a planned pallet cannot add a new move."
                ))
            return moves

    def _action_assign(self, force_qty=False):
        # Only native assignment may create the initial planned reservations.
        protected = self.filtered(lambda move: move._wms_alternative_plan_applies())
        before = {
            move.id: move.wms_alternative_plan_snapshot
            or move._wms_current_alternative_plan()
            for move in protected
        }
        result = super(
            StockMove, with_alternative_reservation_guard(self, "assign")
        )._action_assign(force_qty=force_qty)
        for move in protected:
            current = move._wms_current_alternative_plan()
            previous = before[move.id]
            amounts = dict(current)
            if any(
                move.product_id.uom_id.compare(amounts.get(package_id, 0), quantity) < 0
                for package_id, quantity in previous
            ):
                raise UserError(_(
                    "The planned pallet reservation changed without approval."
                ))
            if current != move.wms_alternative_plan_snapshot:
                with_alternative_reservation_guard(move, "assign").write({
                    "wms_alternative_plan_snapshot": current,
                })
            if current and not move.picking_id.wms_alternative_plan_bound:
                with_alternative_reservation_guard(
                    move.picking_id, "assign"
                ).write({"wms_alternative_plan_bound": True})
        return result

    def _action_cancel(self):
        _wms_check_issue_release(
            with_issue_cancel_release(self.move_line_ids)
        )
        # Cancellation removes reservations, rather than substituting them.
        releases = []
        protected = self.filtered(
            lambda move: move._wms_alternative_plan_applies()
        )
        if protected:
            origins = protected.picking_id
            for picking in protected.picking_id:
                origins |= picking._wms_backorder_parents()
            proposals = self.env["wms.alternative.pallet.proposal"].sudo().search([
                ("state", "in", ("pending", "refused")),
                "|", ("move_id", "in", protected.ids),
                ("picking_id", "in", origins.ids),
            ])
            for move in protected:
                for proposal in proposals:
                    if proposal._wms_move_is_current(move.picking_id, move):
                        proposal._wms_lock_return_proof()
                        proposal._wms_require_return_proof()
                        proposal._wms_validate_original_return_stock(move=move)
                        releases.append((proposal, move.picking_id, move))
        protected._wms_bind_alternative_plan()
        # Both capabilities reach the native cancellation and its line writes:
        # the issue-return release and the alternative-plan reservation guard.
        result = super(
            StockMove, with_alternative_reservation_guard(
                with_issue_cancel_release(self), "cancel"
            ),
        )._action_cancel()
        for proposal, picking, move in releases:
            proposal._wms_note_original_release(picking, move)
        return result

    # Sur une sortie armée, finir sans scan revient au responsable du stock,
    # noté au bon (décision du lead du 04/11/2026). Deux puits, deux rôles :
    # l'écriture du choix de reliquat tient la carte vide (rien de scanné) ;
    # la validation tient l'abandon de la demande non couverte, quelle que
    # soit l'écriture qui l'a laissée sans couverture.

    def write(self, vals):
        if "wms_alternative_return_origin_move_id" in vals:
            raise AccessError(_("The original pallet move lineage is server-managed."))
        """Clore un mouvement d'une sortie armée dont rien n'est scanné ni
        « terminé » (carte « terminée » sans ligne, écriture directe) revient
        au responsable. Seuls les mouvements dont la décision change sont
        jugés : la réécrire ne clôt rien de plus."""
        if "picking_id" in vals:
            _wms_check_issue_release(
                self.move_line_ids, {"picking_id": vals["picking_id"]}
            )
            # A line under approval keeps its exit, superuser too (backorder aside).
            _check_swap_lock(self.move_line_ids, {"picking_id": vals["picking_id"]})
        purpose = alternative_reservation_purpose(self)
        if "wms_alternative_plan_snapshot" in vals and not purpose:
            raise AccessError(_("The planned pallet audit is server-managed."))
        if "picking_id" in vals and purpose != "finish":
            target = self.env["stock.picking"].browse(vals["picking_id"])
            if target and target._wms_has_alternative_plan() and any(
                move.picking_id != target for move in self
            ):
                raise AccessError(_(
                    "A transfer with a planned pallet cannot add a new move."
                ))
        if _ALTERNATIVE_PLAN_IDENTITY.intersection(vals) and not purpose:
            if any(
                (
                    move.wms_alternative_plan_snapshot
                    or move.state not in ("done", "cancel")
                    and move._wms_alternative_plan_applies()
                    and move._wms_current_alternative_plan()
                )
                for move in self
            ):
                raise AccessError(_(
                    "The planned pallet's article, quantity and source are fixed."
                ))
        if self.env.su:
            return super().write(vals)
        action = vals.get("barcode_backorder_action")
        trace = []
        if action in _CLOSING_ACTIONS:
            empty = self.filtered(
                lambda move: move.barcode_backorder_action != action
                and wms_scan_armed(move.picking_id)
                and not move._wms_covered_qty()
            )
            trace = empty._wms_gap_trace()
            check_forced(self.env, trace)
        result = super().write(vals)
        post_forced_notes(self.env, trace)
        self._wms_unmark_other_products(vals)
        return result

    @api.ondelete(at_uninstall=False)
    def _unlink_except_bound_alternative_plan(self):
        if any(move.wms_alternative_plan_snapshot for move in self):
            raise AccessError(_("A planned pallet move cannot be deleted."))
        if alternative_reservation_purpose(self) != "finish" and any(
            move.picking_id._wms_has_alternative_plan()
            for move in self if move.picking_id
        ):
            raise AccessError(_("A transfer with a planned pallet cannot delete a move."))

    def _wms_unmark_other_products(self, vals):
        """Une ligne marquée reste sur un mouvement de son article
        (``_mark_holds``) : l'article du mouvement changé, la marque tombe
        (relecture 39, décision du lead du 04/11/2026)."""
        if "product_id" in vals:
            unmark_lines(
                self.move_line_ids.filtered(
                    lambda line: _marked(line) and line.product_id != line.move_id.product_id
                )
            )

    def _merge_moves(self, merge_into=False):
        # Within one exit (core groups by exit), lines may change move under the swap lock.
        across = merge_into and len((self | merge_into).picking_id) > 1
        moves = self if across else with_swap_lock_bypass(self)
        return super(StockMove, moves)._merge_moves(merge_into=merge_into).with_env(self.env)

    @api.model
    def _prepare_merge_moves_distinct_fields(self):
        fields_to_distinguish = super()._prepare_merge_moves_distinct_fields()
        return fields_to_distinguish + ["wms_alternative_return_origin_move_id"]

    def _prepare_move_split_vals(self, qty):
        self.ensure_one()
        vals = super()._prepare_move_split_vals(qty)
        if alternative_reservation_purpose(self) != "finish":
            return vals
        origin = self.wms_alternative_return_origin_move_id
        if not origin:
            proposals = self.env["wms.alternative.pallet.proposal"].sudo().search([
                ("move_id", "=", self.id),
                ("company_id", "=", self.company_id.id),
                ("state", "in", ("pending", "refused")),
            ], limit=1)
            if proposals:
                origin = self
        if origin:
            vals["wms_alternative_return_origin_move_id"] = origin.id
        return vals

    def _wms_check_approved_reservations_before_finish(self):
        """Do not let core delete an approved, uncounted pallet on a picked move."""
        protected = self.filtered(
            lambda move: move.picked and move.wms_alternative_plan_snapshot
        )
        if not protected:
            return
        proposals = self.env["wms.alternative.pallet.proposal"].sudo().search([
            ("move_id", "in", protected.ids), ("state", "=", "approved"),
        ])
        for proposal in proposals:
            move = proposal.move_id
            plan = dict(move.wms_alternative_plan_snapshot or [])
            if proposal.proposed_package_id.id not in plan:
                # A superseded approval whose pallet is no longer part of the
                # reserved plan: only the active approval must be counted.
                continue
            lines = move.move_line_ids.filtered(
                lambda line: line.package_id == proposal.proposed_package_id
                and line.state not in ("done", "cancel")
            )
            taken = sum(
                line.uom_id._compute_quantity(
                    line.qty_picked, move.product_id.uom_id, round=False
                ) for line in lines
            )
            if move.product_id.uom_id.compare(taken, proposal.quantity) < 0:
                raise UserError(_(
                    "Scan the approved pallet %(pallet)s in full before validating "
                    "%(picking)s; a partial validation would discard its approval.",
                    pallet=proposal.proposed_package_id.name,
                    picking=move.picking_id.name,
                ))

    def _action_done(self, cancel_backorder=False):
        """Valider sans reliquat (« Pas de reliquat » d'Odoo, ou le choix
        ``skip_backorder`` d'``stock_barcodes``) abandonne la demande que les
        lignes scannées ou « terminées » ne couvrent pas : sur une sortie armée,
        le responsable seul, noté au bon avec l'écart. Avec un reliquat, rien
        n'est abandonné. L'écart se mesure avant la validation, et la note se
        pose après : une validation qui échoue n'en laisse pas (relecture 13)."""
        def retained_state(proposal, move):
            lines = move.move_line_ids
            quants = proposal.original_package_id.quant_ids
            return (
                tuple(sorted(
                    (line.id, line.quantity, line.qty_picked,
                     line.package_id.id, line.location_id.id, line.lot_id.id,
                     line.owner_id.id)
                    for line in lines
                )),
                tuple(sorted(
                    (quant.id, quant.quantity, quant.reserved_quantity,
                     quant.location_id.id, quant.lot_id.id, quant.owner_id.id)
                    for quant in quants
                )),
            )

        retained = {}
        for picking in self.picking_id:
            for proposal in picking._wms_retained_original_proposals(
                cancel_backorder=cancel_backorder, completing_moves=self
            ):
                current_move = proposal._wms_current_original_move(picking=picking)
                retained[current_move.id] = (
                    picking.id, retained_state(proposal, current_move), proposal
                )
        self.picking_id._wms_check_alternative_return_proof(
            cancel_backorder=cancel_backorder, completing_moves=self
        )
        self._wms_check_approved_reservations_before_finish()
        trace = []
        if not self.env.su:
            abandoned = (
                self
                if cancel_backorder
                else self.filtered(
                    lambda move: move.barcode_backorder_action == "skip_backorder"
                )
            )
            trace = abandoned.filtered(
                lambda move: wms_scan_armed(move.picking_id)
                and move.product_id.uom_id.compare(
                    move._wms_covered_qty(), move.product_qty
                )
                < 0
            )._wms_gap_trace()
            check_forced(self.env, trace)
        # The exit control of ``stock.picking._action_done``, for callers of the moves alone.
        checked = self.env.cr.cache.setdefault(_EXIT_CONTROL_CHECKED_KEY, set())
        judged = set(self.picking_id.ids) - checked
        self.picking_id.browse(judged)._wms_check_exit_control()
        checked |= judged
        original_pickings = self.picking_id
        return_evidence = {
            picking.id: picking._wms_alternative_return_evidence()
            for picking in original_pickings
        }
        with (self.env.cr.savepoint() if retained else nullcontext()):
            try:
                result = super(
                    StockMove, with_alternative_reservation_guard(self, "finish")
                )._action_done(cancel_backorder=cancel_backorder)
                for move_id, (picking_id, before, proposal) in retained.items():
                    move = self.browse(move_id)
                    if (
                        move.state in ("done", "cancel")
                        or move.picking_id.backorder_id.id != picking_id
                        or any(line.picking_id != move.picking_id
                               for line in move.move_line_ids)
                        or retained_state(proposal, move) != before
                    ):
                        raise UserError(self.env._(
                            "The original pallet reservation did not remain intact "
                            "on its backorder; record its physical return before departure."
                        ))
            finally:
                checked -= judged
        post_forced_notes(self.env, trace)
        original_pickings._wms_freeze_alternative_return_proofs(return_evidence)
        return result

    def _wms_covered_qty(self):
        """Ce que les lignes scannées ou « terminées » ont prélevé, dans
        l'unité du produit. Une ligne couvre son prélevé, jamais sa
        réservation : un scan partiel laisse ``barcode_scanned`` posé
        (``stock_barcodes`` ``_process_stock_move_line``), et « terminée » finit
        la ligne avec son prélevé (``action_todo_next``). Sur une sortie armée,
        la marque ne compte que prise sur le bon du mouvement ou sur celui dont
        il est le reliquat (``mark_counts_on``)."""
        self.ensure_one()
        return sum(
            line.uom_id._compute_quantity(
                line.qty_picked, self.product_id.uom_id, round=False
            )
            for line in self.move_line_ids
            if mark_counts_on(line, self.picking_id)
        )

    def _wms_gap_trace(self):
        """(bon, valeurs de la note) de chaque mouvement : l'écart non
        couvert ; un mouvement n'a ni lot ni palette."""
        trace = []
        for move in self:
            uom = move.product_id.uom_id
            trace.append(
                (
                    move.picking_id,
                    {
                        "product": move.product_id.display_name,
                        "lot": "-",
                        "package": "-",
                        "qty": uom.round(move.product_qty - move._wms_covered_qty()),
                        "uom": uom.name,
                    },
                )
            )
        return trace
