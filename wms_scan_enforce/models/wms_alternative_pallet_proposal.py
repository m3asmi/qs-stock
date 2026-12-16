# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""A coordinator's decision on a whole pallet before it is counted."""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.wms_outbound_request.models.security import without_defaults
from odoo.addons.wms_picking_strategy.models.stock_quant import RESERVE_PACKAGE_KEY

from .wms_loading_discrepancy import ACCEPT_GROUP


_WRITE_KEY = "_wms_scan_enforce_alternative_write"
_WRITE_CAPABILITY = object()
_RESERVATION_KEY = "_wms_alternative_reservation_capability"
_RESERVATION_CAPABILITIES = {
    "assign": object(), "swap": object(), "cancel": object(), "finish": object(),
}
_PROTECTED_FIELDS = (
    "picking_id", "move_id", "original_package_id", "proposed_package_id",
    "product_id", "owner_id", "quantity", "photo", "observation",
    "proposed_by_id", "proposed_datetime", "state", "decided_by_id",
    "decided_datetime", "original_location_id", "original_stock_snapshot",
    "proposed_stock_snapshot", "original_lots_display", "proposed_lots_display",
    "request_line_ids", "request_line_snapshot", "request_lines_display",
    "physical_move_declaration", "return_declared_by_id",
    "return_declared_datetime", "return_proof_package_id",
    "return_proof_location_id", "return_proof_package_barcode",
    "return_proof_location_barcode", "return_proved_by_id",
    "return_proved_datetime", "return_proof_required", "original_count_started",
    "return_proof_history",
    "original_reservation_released",
)


def with_alternative_reservation_guard(records, purpose):
    """Server-only authorization for a native assignment, swap or cancellation."""
    return records.with_context(**{
        _RESERVATION_KEY: _RESERVATION_CAPABILITIES[purpose],
    })


def alternative_reservation_purpose(records):
    value = records.env.context.get(_RESERVATION_KEY)
    for purpose, capability in _RESERVATION_CAPABILITIES.items():
        if value is capability:
            return purpose
    return False


class WmsAlternativePalletProposal(models.Model):
    _name = "wms.alternative.pallet.proposal"
    _description = "Outgoing Alternative Pallet Proposal"
    _order = "id desc"
    _check_company_auto = True

    picking_id = fields.Many2one(
        "stock.picking", required=True, ondelete="restrict", index=True,
        check_company=True, readonly=True,
    )
    company_id = fields.Many2one(
        related="picking_id.company_id", store=True, readonly=True, index=True,
    )
    move_id = fields.Many2one(
        "stock.move", required=True, ondelete="restrict", check_company=True,
        readonly=True,
    )
    request_line_ids = fields.Many2many(
        "wms.outbound.request.line", relation="wms_alt_proposal_request_line_rel",
        column1="proposal_id", column2="line_id", string="Client Request Lines",
        check_company=True, readonly=True,
    )
    request_line_snapshot = fields.Json(
        string="Client Request at Proposal", readonly=True,
    )
    request_lines_display = fields.Text(
        string="Frozen Client Request", readonly=True,
    )
    original_package_id = fields.Many2one(
        "stock.package", string="Planned Pallet", required=True,
        ondelete="restrict", readonly=True,
    )
    proposed_package_id = fields.Many2one(
        "stock.package", string="Alternative Pallet", required=True,
        ondelete="restrict", readonly=True,
    )
    original_location_id = fields.Many2one(
        "stock.location", string="Original Position", required=True,
        ondelete="restrict", readonly=True,
    )
    original_stock_snapshot = fields.Json(
        string="Original Pallet Stock at Proposal", readonly=True,
    )
    proposed_stock_snapshot = fields.Json(
        string="Alternative Pallet Stock at Proposal", readonly=True,
    )
    original_lots_display = fields.Text(string="Planned Lots and Expiries", readonly=True)
    proposed_lots_display = fields.Text(string="Alternative Lots and Expiries", readonly=True)
    product_id = fields.Many2one(
        "product.product", required=True, readonly=True,
    )
    owner_id = fields.Many2one(
        "res.partner", string="Client Owner", required=True, readonly=True,
    )
    quantity = fields.Float(
        string="Cartons", digits="Product Unit of Measure", readonly=True,
    )
    photo = fields.Image(
        string="Photo of Proposed Pallet", required=True, readonly=True,
        attachment=False, max_width=2048, max_height=2048,
    )
    observation = fields.Text(required=True, readonly=True)
    proposed_by_id = fields.Many2one(
        "res.users", required=True, readonly=True, ondelete="restrict",
    )
    proposed_datetime = fields.Datetime(required=True, readonly=True)
    state = fields.Selection(
        [("pending", "Pending"), ("approved", "Approved"),
         ("refused", "Refused"), ("superseded", "Superseded")],
        required=True, default="pending", readonly=True, index=True,
    )
    decided_by_id = fields.Many2one(
        "res.users", readonly=True, ondelete="restrict",
    )
    decided_datetime = fields.Datetime(readonly=True)

    return_proof_required = fields.Boolean(
        string="Physical Return Proof Required", readonly=True, copy=False,
        default=False,
    )
    original_count_started = fields.Boolean(
        string="Original Pallet Counting Started", readonly=True, copy=False,
        default=False,
    )
    return_proof_history = fields.Json(
        string="Earlier Original Pallet Return Scans", readonly=True,
        copy=False, default=list,
    )
    original_reservation_released = fields.Boolean(
        string="Original Reservation Released After Return", readonly=True,
        copy=False, default=False,
    )
    physical_move_declaration = fields.Selection(
        [("never_moved", "Original Pallet Never Moved"),
         ("needs_return", "Original Pallet Needs Return")],
        string="Physical Move Declaration", readonly=True, copy=False,
    )
    return_declared_by_id = fields.Many2one(
        "res.users", string="Declared By", readonly=True, copy=False,
        ondelete="restrict",
    )
    return_declared_datetime = fields.Datetime(
        string="Declared On", readonly=True, copy=False,
    )
    return_proof_package_id = fields.Many2one(
        "stock.package", string="Returned Pallet Scanned", readonly=True,
        copy=False, ondelete="restrict",
    )
    return_proof_location_id = fields.Many2one(
        "stock.location", string="Original Position Scanned", readonly=True,
        copy=False, ondelete="restrict",
    )
    return_proof_package_barcode = fields.Text(
        string="Pallet Barcode Scanned", readonly=True, copy=False,
    )
    return_proof_location_barcode = fields.Char(
        string="Position Barcode Scanned", readonly=True, copy=False,
    )
    return_proved_by_id = fields.Many2one(
        "res.users", string="Return Scanned By", readonly=True, copy=False,
        ondelete="restrict",
    )
    return_proved_datetime = fields.Datetime(
        string="Return Scanned On", readonly=True, copy=False,
    )

    def _wms_internal(self):
        return self.env.context.get(_WRITE_KEY) is _WRITE_CAPABILITY

    @api.model_create_multi
    def create(self, vals_list):
        if not self._wms_internal():
            raise AccessError(_("Propose an alternative pallet from its scan screen."))
        return super().create(vals_list)

    def write(self, vals):
        if not self._wms_internal():
            raise AccessError(_("A pallet proposal and its decision are immutable."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_immutable(self):
        raise AccessError(_("A pallet proposal and its decision are immutable."))

    @api.model
    def _wms_create_from_scan(self, screen, original, move):
        """Only the scanner calls this with its server-held scan evidence."""
        picking = move.picking_id
        positions = self._wms_stock_quants(original).location_id
        if len(positions) != 1:
            raise UserError(_("The planned pallet has no single original position."))
        reserved = move.move_line_ids.filtered(
            lambda line: line.package_id == original
            and line.state not in ("done", "cancel")
        )
        if not reserved or any(line.location_id != positions for line in reserved):
            raise UserError(_(
                "The reserved pallet position differs from recorded stock; "
                "ask the stock manager to correct it."
            ))
        request = picking.wms_outbound_request_id
        request_lines = request.line_ids.filtered(lambda line: line.move_id == move)
        if request and not request_lines:
            raise UserError(_("The client request line for this pallet is missing."))
        request_snapshot = sorted(({
            "line_id": line.id,
            "client_ref": line.client_ref or "",
            "product_id": line.product_id.id or False,
            "product_ref": line.product_ref or "",
            "lot_id": line.lot_id.id or False,
            "lot_name": line.lot_name or "",
            "expiry_date": (
                fields.Date.to_string(line.expiry_date)
                if line.expiry_date else False
            ),
            "pallet_id": line.pallet_id.id or False,
            "pallet_ref": line.pallet_ref or "",
            "quantity_requested": line.quantity_requested,
            "quantity": line.quantity,
        } for line in request_lines), key=lambda row: row["line_id"])
        vals = {
            "picking_id": picking.id,
            "move_id": move.id,
            "request_line_ids": [fields.Command.set(request_lines.ids)],
            "request_line_snapshot": request_snapshot,
            "request_lines_display": "\n".join(
                "%s · %s · %s · %s · %s"
                % (row["client_ref"] or "—", row["quantity"],
                   row["pallet_ref"] or "—", row["lot_name"] or "—",
                   row["expiry_date"] or "—")
                for row in request_snapshot
            ),
            "original_package_id": original.id,
            "proposed_package_id": screen.package_id.id,
            "original_location_id": positions.id,
            "original_stock_snapshot": self._wms_snapshot(original),
            "proposed_stock_snapshot": self._wms_snapshot(screen.package_id),
            "original_lots_display": self._wms_lots_display(original),
            "proposed_lots_display": self._wms_lots_display(screen.package_id),
            "product_id": move.product_id.id,
            "owner_id": (picking.owner_id or picking.partner_id).id,
            "quantity": sum(
                move.move_line_ids.filtered(
                    lambda line: line.package_id == original
                ).mapped("quantity_product_uom")
            ),
            "photo": screen.wms_alternative_photo,
            "observation": screen.wms_swap_reason.strip(),
            "proposed_by_id": self.env.user.id,
            "proposed_datetime": fields.Datetime.now(),
            "state": "pending",
            "decided_by_id": False,
            "decided_datetime": False,
            "return_proof_required": True,
            "original_count_started": False,
            "return_proof_history": [],
            "original_reservation_released": False,
            "physical_move_declaration": False,
            "return_declared_by_id": False,
            "return_declared_datetime": False,
            "return_proof_package_id": False,
            "return_proof_location_id": False,
            "return_proof_package_barcode": False,
            "return_proof_location_barcode": False,
            "return_proved_by_id": False,
            "return_proved_datetime": False,
        }
        safe = without_defaults(self, _PROTECTED_FIELDS)
        return safe.with_context(**{_WRITE_KEY: _WRITE_CAPABILITY}).create(vals)

    @api.model
    def _wms_stock_quants(self, package):
        return package.quant_ids.filtered(
            lambda quant: quant.quantity > 0 and quant.location_id.usage == "internal"
        )

    @api.model
    def _wms_snapshot(self, package):
        """Frozen stock, lot and DLC facts the coordinator actually reviewed."""
        quants = self._wms_stock_quants(package)
        pallet = package.wms_pallet_id
        return {
            "quants": sorted([
                [quant.product_id.id, quant.lot_id.id or False,
                 quant.owner_id.id or False, quant.location_id.id, quant.quantity]
                for quant in quants
            ]),
            "lots": sorted(
                ([line.lot_id.id or False, line.carton_qty,
                  fields.Date.to_string(line.expiry_date) if line.expiry_date else False]
                 for line in pallet.lot_line_ids),
                key=lambda row: (row[0] or 0, row[1], row[2] or ""),
            ),
        }

    @api.model
    def _wms_lots_display(self, package):
        return "\n".join(
            "%s · %s · %s"
            % (line.lot_id.name or "—", line.carton_qty,
               fields.Date.to_string(line.expiry_date) if line.expiry_date else "—")
            for line in package.wms_pallet_id.lot_line_ids
        )

    def _wms_validate_current(self):
        """Recheck the request, stock and reservations at proposal and decision."""
        self.ensure_one()
        picking, move = self.picking_id, self.move_id
        original, candidate = self.original_package_id, self.proposed_package_id
        uom = move.product_id.uom_id
        if (
            not (picking.picking_type_id.wms_alternative_approval
                 or move.wms_alternative_plan_snapshot)
            or picking.picking_type_code != "outgoing"
            or not picking.company_id.wms_3pl
            or picking.batch_id
            or move.picking_id != picking
            or move.state in ("done", "cancel")
            or picking.state in ("done", "cancel")
            or not original or not candidate or original == candidate
        ):
            raise UserError(_("This transfer no longer allows a pallet proposal."))
        request = picking.wms_outbound_request_id
        lines = request.line_ids.filtered(lambda line: line.move_id == move)
        if (
            move.wms_restrict_pallet_id
            or picking.wms_picking_strategy == "palette_precise"
            or any(line.pallet_id or (line.pallet_ref or "").strip() for line in lines)
        ):
            raise UserError(_("A pallet named by the client cannot be replaced."))
        reserved = move.move_line_ids.filtered(
            lambda line: line.state not in ("done", "cancel")
            and line.package_id == original
        )
        if (
            not reserved
            or any(line.location_id != self.original_location_id for line in reserved)
            or any(line.barcode_scanned or line.qty_picked or line.picked for line in reserved)
            or uom.compare(sum(reserved.mapped("quantity_product_uom")), self.quantity)
        ):
            raise UserError(_("The planned pallet has changed or counting has begun."))
        original_stock = self._wms_stock_quants(original)
        candidate_stock = self._wms_stock_quants(candidate)
        pallet = candidate.wms_pallet_id
        owner = (picking.owner_id or picking.partner_id).commercial_partner_id
        if (
            not owner or not pallet or pallet.company_id != picking.company_id
            or pallet.owner_id.commercial_partner_id != owner
            or pallet.state != "stored" or pallet.wms_quarantined
            or pallet.product_id != move.product_id
            or any(q.product_id != move.product_id for q in candidate_stock)
            or any(q.owner_id and q.owner_id.commercial_partner_id != owner
                   for q in candidate_stock)
            or len(candidate_stock.location_id) != 1
            or len(original_stock.location_id) != 1
            or original_stock.location_id != self.original_location_id
            or not candidate_stock.location_id.parent_path.startswith(
                picking.location_id.parent_path
            )
            or not original_stock
            or uom.compare(sum(original_stock.mapped("quantity")), self.quantity)
            or uom.compare(sum(candidate_stock.mapped("quantity")), self.quantity)
            or uom.compare(pallet.residual_carton_qty, self.quantity)
            or any(q.reserved_quantity for q in candidate_stock)
            or self._wms_snapshot(original) != self.original_stock_snapshot
            or self._wms_snapshot(candidate) != self.proposed_stock_snapshot
        ):
            raise UserError(_("The alternative pallet is no longer compatible or free."))
        required_lots = move.restrict_lot_id | lines.lot_id
        if required_lots and candidate_stock.lot_id != required_lots:
            raise UserError(_("The alternative pallet does not have the required lot."))
        required_dates = set(filter(None, lines.mapped("expiry_date")))
        if required_dates and (
            not pallet.lot_line_ids
            or any(
                lot_line.expiry_date not in required_dates
                for lot_line in pallet.lot_line_ids
            )
        ):
            raise UserError(_("The alternative pallet does not have the required expiry."))
        return reserved

    def _wms_decision_rights(self):
        self.ensure_one()
        if (
            not self.env.user.has_group(ACCEPT_GROUP)
            or self.env.user == self.proposed_by_id
            or self.company_id not in self.env.companies
        ):
            raise AccessError(_("Only a different coordinator of this company may decide."))
        self.picking_id.check_access("write")

    def _wms_move_is_current(self, picking, move, require_reservation=True):
        """Only the unique native backorder of this move may inherit its proof."""
        self.ensure_one()
        if move.picking_id != picking or move.company_id != self.company_id:
            return False
        if picking != self.picking_id and (
            picking not in self.picking_id._wms_backorder_chain()
            or picking.wms_outbound_request_id
            != self.picking_id.wms_outbound_request_id
        ):
            return False
        root_move = (
            self.move_id.wms_alternative_return_origin_move_id or self.move_id
        )
        if move != self.move_id and (
            picking == self.picking_id
            or not move.wms_alternative_return_origin_move_id
            or move.wms_alternative_return_origin_move_id != root_move
            or move.product_id != self.product_id
        ):
            return False
        if not require_reservation:
            return True
        return bool(move.move_line_ids.filtered(
            lambda line: line.package_id == self.original_package_id
            and line.state not in ("done", "cancel")
            and line.quantity_product_uom > 0
        ))

    def _wms_current_original_moves(self, picking=None):
        self.ensure_one()
        candidates = self.env["stock.move"]
        pickings = picking or self.picking_id | self.picking_id._wms_backorder_chain()
        for current in pickings:
            candidates |= current.move_ids.filtered(
                lambda move: move.state not in ("done", "cancel")
                and self._wms_move_is_current(current, move)
            )
        return candidates

    def _wms_current_original_move(self, picking=None):
        self.ensure_one()
        candidates = self._wms_current_original_moves(picking=picking)
        if len(candidates) > 1:
            raise UserError(_(
                "The original pallet has multiple active transfers; "
                "open return proof from the current transfer."
            ))
        return candidates

    def _wms_return_operator_rights(self, picking=None):
        self.ensure_one()
        current_move = self._wms_current_original_move(picking=picking)
        current_picking = current_move.picking_id
        if (
            not current_move
            or self.state not in ("pending", "refused")
            or current_picking.company_id != self.company_id
            or self.picking_id not in (
                current_picking | current_picking._wms_backorder_parents()
            )
            or current_picking.state in ("done", "cancel")
            or current_move.state in ("done", "cancel")
            or not self.env.user.has_group("wms_security.group_cariste")
            or self.company_id not in self.env.companies
        ):
            raise AccessError(_(
                "Only an operator of this company can record the original "
                "pallet's return."
            ))
        self.picking_id.check_access("read")
        current_picking.check_access("write")
        return current_move

    def action_open_return_proof(self):
        self.ensure_one()
        picking_id = self.env.context.get("wms_alternative_return_picking_id")
        picking = self.env["stock.picking"].browse(picking_id).exists()
        if picking_id and not picking:
            raise AccessError(_("Choose an accessible pallet proposal."))
        current_move = self._wms_return_operator_rights(picking=picking)
        wizard = self.env["wms.alternative.return.proof.wizard"].create({
            "proposal_id": self.id,
            "current_picking_id": current_move.picking_id.id,
        })
        return {
            "type": "ir.actions.act_window",
            "res_model": wizard._name,
            "res_id": wizard.id,
            "view_mode": "form",
            "target": "new",
        }

    def _wms_declare_physical_move(self, declaration, picking=None):
        self.ensure_one()
        current_move = self._wms_return_operator_rights(picking=picking)
        self.original_package_id._wms_lock_alternative_packages()
        self._wms_lock()
        self._wms_return_operator_rights(picking=picking)
        if self.physical_move_declaration:
            raise UserError(_("The physical move declaration is already recorded."))
        if declaration == "never_moved":
            self._wms_validate_original_return_stock(move=current_move)
            reserved = current_move.move_line_ids.filtered(
                lambda line: line.package_id == self.original_package_id
                and line.state not in ("done", "cancel")
            )
            if self._wms_original_has_count() or any(
                   line.barcode_scanned or line.qty_picked or line.picked
                   for line in reserved):
                raise UserError(_("The planned pallet has changed or counting has begun."))
        elif declaration != "needs_return":
            raise UserError(_("Choose whether the original pallet was moved."))
        self.with_context(**{_WRITE_KEY: _WRITE_CAPABILITY}).write({
            "physical_move_declaration": declaration,
            "return_declared_by_id": self.env.user.id,
            "return_declared_datetime": fields.Datetime.now(),
        })

    def _wms_validate_original_return_stock(self, move=None):
        self.ensure_one()
        original = self.original_package_id
        move = move or self._wms_current_original_move()
        quants = self._wms_stock_quants(original)
        reserved = move.move_line_ids.filtered(
            lambda line: line.package_id == original
            and line.state not in ("done", "cancel")
        )
        if (
            not move or not reserved or not quants
            or len(quants.location_id) != 1
            or quants.location_id != self.original_location_id
            or any(line.location_id != self.original_location_id for line in reserved)
        ):
            raise UserError(_(
                "Recorded stock does not match the original pallet position; "
                "ask the stock manager to correct it before approval."
            ))
        released = self.original_reservation_released or (
            move != self.move_id and self.move_id.state == "done"
        )
        if not released:
            if self._wms_snapshot(original) != self.original_stock_snapshot:
                raise UserError(_(
                    "Recorded stock does not match the original pallet position; "
                    "ask the stock manager to correct it before approval."
                ))
            return
        frozen = {tuple(row[:4]) for row in self.original_stock_snapshot["quants"]}
        current = {}
        for quant in quants:
            key = (
                quant.product_id.id, quant.lot_id.id or False,
                quant.owner_id.id or False, quant.location_id.id,
            )
            if key not in frozen:
                raise UserError(_(
                    "Recorded stock does not match the original pallet position; "
                    "ask the stock manager to correct it before approval."
                ))
            quantity, reserved_qty = current.get(key, (0, 0))
            current[key] = (
                quantity + quant.quantity,
                reserved_qty + quant.reserved_quantity,
            )
        needs = {}
        for line in reserved:
            key = (
                line.product_id.id, line.lot_id.id or False,
                line.owner_id.id or False, line.location_id.id,
            )
            needs[key] = needs.get(key, 0) + line.quantity_product_uom
        uom = self.product_id.uom_id
        if any(
            key not in current
            or uom.compare(current[key][0], amount) < 0
            or uom.compare(current[key][1], amount) < 0
            for key, amount in needs.items()
        ):
            raise UserError(_(
                "Recorded stock does not match the original pallet position; "
                "ask the stock manager to correct it before approval."
            ))

    def _wms_note_original_release(self, picking, move):
        self.ensure_one()
        vals = {}
        if not self.original_reservation_released:
            vals["original_reservation_released"] = True
        if self.return_proved_datetime:
            history = list(self.return_proof_history or [])
            generation = sum(
                not row.get("released_on_picking_id") for row in history
            )
            if not any(
                row.get("released_on_picking_id") == picking.id
                and row.get("generation") == generation
                for row in history
            ):
                history.append({
                    **self._wms_return_proof_entry(),
                    "released_on_picking_id": picking.id,
                    "generation": generation,
                    "by_name": self.return_proved_by_id.name,
                })
                vals["return_proof_history"] = history
        if vals:
            self.with_context(**{_WRITE_KEY: _WRITE_CAPABILITY}).write(vals)
        plan = dict(move.wms_alternative_plan_snapshot or [])
        package_id = self.original_package_id.id
        if package_id in plan:
            current = sum(
                line.quantity_product_uom for line in move.move_line_ids
                if line.package_id == self.original_package_id
                and line.state not in ("done", "cancel")
            )
            if self.product_id.uom_id.compare(current, plan[package_id]) > 0:
                raise UserError(_(
                    "The planned pallet reservation changed without approval."
                ))
            if self.product_id.uom_id.is_zero(current):
                del plan[package_id]
            else:
                plan[package_id] = current
            revised = [[key, plan[key]] for key in sorted(plan)]
            if revised != move.wms_alternative_plan_snapshot:
                with_alternative_reservation_guard(move, "finish").write({
                    "wms_alternative_plan_snapshot": revised,
                })

    def _wms_return_proof_entry(self):
        self.ensure_one()
        return {
            "package_id": self.return_proof_package_id.id,
            "location_id": self.return_proof_location_id.id,
            "package_barcode": self.return_proof_package_barcode,
            "location_barcode": self.return_proof_location_barcode,
            "by_id": self.return_proved_by_id.id,
            "proved_at": fields.Datetime.to_string(self.return_proved_datetime),
        }

    def _wms_record_return_scan(self, pallet_barcode, location_barcode,
                                picking=None):
        self.ensure_one()
        current_move = self._wms_return_operator_rights(picking=picking)
        if not self._wms_return_scan_needed():
            raise UserError(_("Declare that the original pallet needs return first."))
        if self.return_proved_datetime:
            raise UserError(_("The original pallet return was already scanned."))
        self.original_package_id._wms_lock_alternative_packages()
        self._wms_lock()
        current_move = self._wms_return_operator_rights(picking=picking)
        if self.return_proved_datetime:
            raise UserError(_("The original pallet return was already scanned."))
        expected_pallet = self.original_package_id.name
        expected_location = self.original_location_id.barcode
        scanned_pallet = (pallet_barcode or "").strip()
        reference = self.env["stock.package"]._wms_label_qr_reference(
            scanned_pallet
        )
        if (
            not expected_pallet or not expected_location
            or reference != expected_pallet
            or (location_barcode or "").strip() != expected_location
        ):
            raise UserError(_(
                "Scan the original pallet and its exact reserved position."
            ))
        self._wms_validate_original_return_stock(move=current_move)
        self.with_context(**{_WRITE_KEY: _WRITE_CAPABILITY}).write({
            "return_proof_package_id": self.original_package_id.id,
            "return_proof_location_id": self.original_location_id.id,
            "return_proof_package_barcode": scanned_pallet,
            "return_proof_location_barcode": expected_location,
            "return_proved_by_id": self.env.user.id,
            "return_proved_datetime": fields.Datetime.now(),
        })

    def _wms_original_has_count(self):
        self.ensure_one()
        if self.original_count_started:
            return True
        root_move = (
            self.move_id.wms_alternative_return_origin_move_id or self.move_id
        )
        # A sibling proposal cannot erase this physical count by being created
        # after the scanner card was reset. Read only existence, within the
        # exact native move lineage, package and company.
        if self.sudo().search_count([
            ("id", "!=", self.id),
            ("company_id", "=", self.company_id.id),
            ("original_package_id", "=", self.original_package_id.id),
            ("original_count_started", "=", True),
            "|", ("move_id", "=", root_move.id),
            ("move_id.wms_alternative_return_origin_move_id", "=", root_move.id),
        ]):
            return True
        moves = self._wms_current_original_moves()
        lines = moves.move_line_ids.filtered(
            lambda line: line.package_id == self.original_package_id
            and line.state not in ("done", "cancel")
        )
        uom = self.product_id.uom_id
        return any(
            uom.compare(
                line.uom_id._compute_quantity(
                    line.qty_picked, uom, round=False
                ), 0,
            ) > 0 for line in lines
        )

    def _wms_note_original_count(self):
        self.ensure_one()
        if (
            self.state in ("pending", "refused")
            and not self.original_count_started
            and self._wms_original_has_count()
        ):
            self.with_context(**{_WRITE_KEY: _WRITE_CAPABILITY}).write({
                "original_count_started": True,
            })

    def _wms_lock_return_proof(self):
        self.ensure_one()
        # Cancellation must conflict here, not only on the native move writes:
        # a count invalidating this proof updates the same row.
        self.env.cr.execute(
            "UPDATE wms_alternative_pallet_proposal "
            "SET write_date = write_date WHERE id = %s", [self.id],
        )
        self.env.invalidate_all()

    def _wms_archive_return_proof(self):
        self.ensure_one()
        # A positive count and a return scan must update the same row. Even
        # when this snapshot sees no proof and counting was already recorded,
        # PostgreSQL repeatable-read then retries a count raced by a newer scan.
        self.env.cr.execute(
            "UPDATE wms_alternative_pallet_proposal "
            "SET write_date = write_date WHERE id = %s", [self.id],
        )
        # A previously opened wizard belongs to an earlier observation. Clear
        # only this proposal's staged reads, including another operator's form.
        staged = self.env["wms.alternative.return.proof.wizard"].sudo().search([
            ("proposal_id", "=", self.id),
        ])
        if staged:
            staged.write({"pallet_barcode": False, "location_barcode": False})
        if not self.return_proved_datetime:
            return
        history = list(self.return_proof_history or [])
        history.append(self._wms_return_proof_entry())
        self.with_context(**{_WRITE_KEY: _WRITE_CAPABILITY}).write({
            "return_proof_history": history,
            "return_proof_package_id": False,
            "return_proof_location_id": False,
            "return_proof_package_barcode": False,
            "return_proof_location_barcode": False,
            "return_proved_by_id": False,
            "return_proved_datetime": False,
        })

    def _wms_return_scan_needed(self):
        self.ensure_one()
        counted = (
            self.original_count_started
            if self.state in ("approved", "superseded")
            else self._wms_original_has_count()
        )
        return self.physical_move_declaration == "needs_return" or (
            self.physical_move_declaration == "never_moved"
            and counted
        )

    def _wms_require_return_proof(self):
        self.ensure_one()
        if (
            self.state in ("approved", "superseded")
            and self.decided_datetime
            and not self.return_proof_required
        ):
            # The approval released its initial reservation before this field
            # existed. Keep that decided workflow without inventing a proof.
            return
        if (
            self.physical_move_declaration not in ("never_moved", "needs_return")
            or not self.return_declared_by_id
            or not self.return_declared_datetime
        ):
            raise UserError(_(
                "Declare whether the original pallet was moved before approval or departure."
            ))
        return_scan_needed = self._wms_return_scan_needed() or self.return_proved_datetime
        if return_scan_needed and not (
            self.return_proof_package_id == self.original_package_id
            and self.return_proof_location_id == self.original_location_id
            and self.return_proof_package_barcode
            and self.return_proof_location_barcode
            and self.return_proved_by_id
            and self.return_proved_datetime
        ):
            raise UserError(_(
                "Scan the returned original pallet and its reserved position "
                "before approval or departure."
            ))
        if not return_scan_needed and (
            self.return_proof_package_id or self.return_proof_location_id
            or self.return_proof_package_barcode
            or self.return_proof_location_barcode
            or self.return_proved_by_id or self.return_proved_datetime
        ):
            raise UserError(_("The original pallet return proof is inconsistent."))

    def _wms_validate_approved_for_scan(self):
        """The prior decision only covers its still-current reserved pallet."""
        self.ensure_one()
        move = self.move_id
        picking = move.picking_id
        origin = self.picking_id
        package = self.proposed_package_id
        lines = move.move_line_ids.filtered(
            lambda line: line.state not in ("done", "cancel")
            and line.package_id == package
        )
        quants = self._wms_stock_quants(package)
        owner = (picking.owner_id or picking.partner_id).commercial_partner_id
        pallet = package.wms_pallet_id
        if (
            self.state != "approved"
            or not (picking.picking_type_id.wms_alternative_approval
                    or move.wms_alternative_plan_snapshot)
            or picking.state in ("done", "cancel")
            or not (picking == origin or origin in picking._wms_backorder_parents())
            or move.state in ("done", "cancel")
            or not lines
            or move.product_id.uom_id.compare(
                sum(lines.mapped("quantity_product_uom")), self.quantity
            )
            or not pallet or pallet.company_id != picking.company_id
            or pallet.owner_id.commercial_partner_id != owner
            or pallet.state != "stored" or pallet.wms_quarantined
            or pallet.product_id != move.product_id
            or len(quants.location_id) != 1
            or not quants.location_id.parent_path.startswith(
                picking.location_id.parent_path
            )
            or any(q.product_id != move.product_id for q in quants)
            or any(q.owner_id and q.owner_id.commercial_partner_id != owner
                   for q in quants)
            or move.product_id.uom_id.compare(
                sum(quants.mapped("quantity")), self.quantity
            )
            or self._wms_snapshot(package) != self.proposed_stock_snapshot
        ):
            raise UserError(_(
                "The approved pallet or its reservation has changed; propose again."
            ))
        request_lines = origin.wms_outbound_request_id.line_ids.filtered(
            lambda line: line.move_id == move
        )
        if (
            picking.wms_picking_strategy == "palette_precise"
            or move.wms_restrict_pallet_id
            or any(line.pallet_id or (line.pallet_ref or "").strip()
                   for line in request_lines)
        ):
            raise UserError(_("A pallet named by the client cannot be replaced."))
        required_lots = move.restrict_lot_id | request_lines.lot_id
        if required_lots and quants.lot_id != required_lots:
            raise UserError(_("The approved pallet no longer has the required lot."))
        required_dates = set(filter(None, request_lines.mapped("expiry_date")))
        if required_dates and (
            not pallet.lot_line_ids
            or any(
                lot_line.expiry_date not in required_dates
                for lot_line in pallet.lot_line_ids
            )
        ):
            raise UserError(_("The approved pallet no longer has the required expiry."))

    def _wms_lock(self):
        self.env.cr.execute(
            # An update, rather than a plain lock, forces a stale REPEATABLE
            # READ transaction to retry against the other decision's state.
            "UPDATE stock_picking SET write_date = write_date WHERE id = %s",
            [self.picking_id.id],
        )
        self.env.invalidate_all()

    def action_approve(self):
        self.ensure_one()
        self._wms_decision_rights()
        (self.original_package_id | self.proposed_package_id)._wms_lock_alternative_packages()
        self._wms_lock()
        if self.state == "approved":
            self._wms_require_return_proof()
            return True
        if self.state != "pending":
            raise UserError(_("Only a pending pallet proposal can be approved."))
        self._wms_require_return_proof()
        competing_returns = self.search([
            ("move_id", "=", self.move_id.id),
            ("original_package_id", "=", self.original_package_id.id),
            ("state", "in", ("pending", "refused")),
            ("id", "!=", self.id),
        ])
        for competing_return in competing_returns:
            if competing_return._wms_return_scan_needed():
                competing_return._wms_require_return_proof()
        if self._wms_return_scan_needed():
            self._wms_validate_original_return_stock()
        reserved = self._wms_validate_current()
        move = self.move_id
        with self.env.cr.savepoint():
            untouched = move.move_line_ids - reserved
            untouched_quantities = {
                line.id: line.quantity_product_uom for line in untouched
            }
            with_alternative_reservation_guard(reserved, "swap").unlink()
            force_qty = move.product_id.uom_id._compute_quantity(
                self.quantity, move.uom_id, round=False
            )
            with_alternative_reservation_guard(move, "swap").with_context(**{
                RESERVE_PACKAGE_KEY: self.proposed_package_id.id
            })._wms_native_assign_by_owner({"force_qty": force_qty})
            new_lines = move.move_line_ids.filtered(
                lambda line: line.state not in ("done", "cancel")
                and line.package_id == self.proposed_package_id
            )
            if (
                not new_lines
                or move.product_id.uom_id.compare(
                    sum(new_lines.mapped("quantity_product_uom")), self.quantity
                )
                or any(
                    line.id not in move.move_line_ids.ids
                    or move.product_id.uom_id.compare(
                        line.quantity_product_uom, untouched_quantities[line.id]
                    )
                    for line in untouched
                )
            ):
                raise UserError(_("The alternative pallet could not be reserved in full."))
            self.env.invalidate_all()
            all_candidate_quants = self.env["stock.quant"].sudo().search([
                ("package_id", "=", self.proposed_package_id.id),
                ("product_id", "=", move.product_id.id),
            ])
            dimensions = {}
            for quant in all_candidate_quants:
                key = (
                    quant.product_id.id, quant.lot_id.id, quant.owner_id.id,
                    quant.location_id.id, quant.package_id.id,
                )
                physical, reserved_qty = dimensions.get(key, (0, 0))
                dimensions[key] = (
                    physical + quant.quantity,
                    reserved_qty + quant.reserved_quantity,
                )
            if any(
                move.product_id.uom_id.compare(reserved_qty, physical) > 0
                for physical, reserved_qty in dimensions.values()
            ):
                raise UserError(_(
                    "The alternative pallet has more reservations than physical stock."
                ))
            with_alternative_reservation_guard(move, "swap").write({
                "wms_alternative_plan_snapshot": move._wms_current_alternative_plan(),
            })
            self.with_context(**{_WRITE_KEY: _WRITE_CAPABILITY}).write({
                "state": "approved", "decided_by_id": self.env.user.id,
                "decided_datetime": fields.Datetime.now(),
                "return_proof_required": True,
            })
            competing = self.search([
                ("move_id", "=", move.id),
                ("original_package_id", "=", self.original_package_id.id),
                ("state", "=", "pending"), ("id", "!=", self.id),
            ])
            # Only a real decision writes a decider/timestamp. Superseding is
            # not a decision: a pending proposal was never decided, so both
            # fields stay empty rather than attributing a false decision.
            competing.with_context(**{_WRITE_KEY: _WRITE_CAPABILITY}).write({
                "state": "superseded",
            })
            # A later replacement of the same reserved slot retires the earlier
            # approved alternative: its proposed pallet is no longer reserved,
            # so it must not keep the finish guard waiting for its count. Keep
            # its original decided_by_id/decided_datetime: that decision is
            # history, not the new approver's, and the proposal is immutable.
            obsolete = self.search([
                ("move_id", "=", move.id),
                ("proposed_package_id", "=", self.original_package_id.id),
                ("state", "=", "approved"), ("id", "!=", self.id),
            ])
            obsolete.with_context(**{_WRITE_KEY: _WRITE_CAPABILITY}).write({
                "state": "superseded",
            })
        return True

    def action_refuse(self):
        self.ensure_one()
        self._wms_decision_rights()
        self._wms_lock()
        if self.state == "refused":
            return True
        if self.state != "pending":
            raise UserError(_("Only a pending pallet proposal can be refused."))
        self.with_context(**{_WRITE_KEY: _WRITE_CAPABILITY}).write({
            "state": "refused", "decided_by_id": self.env.user.id,
            "decided_datetime": fields.Datetime.now(),
        })
        return True
