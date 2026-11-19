# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Immutable evidence of an issue with a planned outbound pallet."""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .wms_loading_discrepancy import ACCEPT_GROUP

_CREATE_KEY = "_wms_pallet_issue_create"
_CREATE_CAPABILITY = object()
_DECISION_KEY = "_wms_pallet_issue_decision"
_DECISION_CAPABILITY = object()
_RETURN_KEY = "_wms_pallet_issue_return"
_RETURN_CAPABILITY = object()
_RETURN_FIELDS = frozenset({
    "return_package_barcode", "return_location_barcode",
    "return_proved_by_id", "return_proved_at",
})
_AUTHORIZE_KEY = "_wms_pallet_issue_partial_authorize"
_AUTHORIZE_CAPABILITY = object()


class WmsPalletIssueReport(models.Model):
    _name = "wms.pallet.issue.report"
    _description = "Outbound Pallet Issue Report"
    _order = "reported_at desc, id desc"
    _check_company_auto = True

    picking_id = fields.Many2one(
        "stock.picking",
        required=True,
        ondelete="restrict",
        index=True,
        check_company=True,
    )
    move_id = fields.Many2one(
        "stock.move", required=True, ondelete="restrict", check_company=True
    )
    request_line_id = fields.Many2one(
        "wms.outbound.request.line", ondelete="restrict", check_company=True
    )
    planned_package_id = fields.Many2one(
        "stock.package", required=True, ondelete="restrict", check_company=True
    )
    root_package_id = fields.Many2one(
        "stock.package", string="Source pallet", required=True,
        ondelete="restrict", check_company=True
    )
    original_location_id = fields.Many2one(
        "stock.location",
        required=True,
        ondelete="restrict",
        check_company=True,
    )
    owner_id = fields.Many2one("res.partner", ondelete="restrict")
    company_id = fields.Many2one("res.company", required=True, index=True)
    user_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    reported_at = fields.Datetime(required=True)
    photo = fields.Image(required=True, attachment=False)
    source_wizard_id = fields.Integer(required=True, index=True)
    physical_move_declaration = fields.Selection(
        [("never_moved", "Original Never Moved"),
         ("needs_return", "Original Needs Return")],
        required=True,
    )
    original_stock_snapshot = fields.Json(required=True)
    planned_qty = fields.Float(
        string="Reported quantity", required=True,
        digits="Product Unit of Measure"
    )
    other_planned_package_ids = fields.Many2many(
        "stock.package", relation="wms_issue_other_planned_package_rel",
        column1="report_id", column2="package_id", readonly=True,
    )
    return_package_barcode = fields.Text(readonly=True)
    return_location_barcode = fields.Char(readonly=True)
    return_proved_by_id = fields.Many2one("res.users", readonly=True)
    return_proved_at = fields.Datetime(readonly=True)
    decision_ids = fields.One2many(
        "wms.pallet.issue.decision", "report_id", readonly=True
    )
    replacement_line_ids = fields.One2many(
        "stock.move.line", "wms_issue_report_id", readonly=True
    )
    authorization_ids = fields.One2many(
        "wms.pallet.issue.partial.authorization", "report_id", readonly=True
    )

    _source_wizard_unique = models.UniqueIndex(
        "(source_wizard_id, root_package_id)"
    )

    @api.model
    def _wms_stock_snapshot(self, package):
        return sorted([
            [quant.product_id.id, quant.lot_id.id or False,
             quant.owner_id.id or False, quant.location_id.id,
             quant.quantity, quant.reserved_quantity]
            for quant in package.quant_ids
            if quant.quantity > 0 and quant.location_id.usage == "internal"
        ])

    def _wms_candidate_physical_matches(self, picking, decision):
        """Credit audited shipments of this candidate in this native family."""
        self.ensure_one()
        expected = {tuple(row[:4]): row[4]
                    for row in decision.candidate_stock_snapshot}
        # A report made on a later backorder already snapshots shipments from
        # earlier parents. Start with the picking on which it was approved.
        lineage = self.picking_id | self.picking_id._wms_backorder_chain()
        ancestors = (lineage & picking._wms_backorder_parents()).filtered(
            lambda ancestor: ancestor.state == "done"
        )
        for line in ancestors.move_line_ids.filtered(
            lambda candidate: candidate.state == "done"
            and candidate.package_id == decision.replacement_package_id
            and candidate.wms_swap_approval_state == "approved"
        ):
            audit = line.wms_issue_report_id
            if not audit:
                continue
            audit_decision = audit.decision_ids.sorted("id")[-1:]
            if not (
                audit_decision.decision == "replacement_approved"
                and audit_decision.replacement_package_id
                == decision.replacement_package_id
                and self._wms_move_is_current(line.picking_id, line.move_id)
                and audit._wms_move_is_current(line.picking_id, line.move_id)
            ):
                continue
            key = (
                line.product_id.id, line.lot_id.id or False,
                line.owner_id.id or False, line.location_id.id,
            )
            if key not in expected:
                return False
            expected[key] -= line.quantity_product_uom
        uom = self.move_id.product_id.uom_id
        if any(uom.compare(qty, 0) < 0 for qty in expected.values()):
            return False
        expected = {
            key: qty for key, qty in expected.items()
            if uom.compare(qty, 0) > 0
        }
        current = {tuple(row[:4]): row[4] for row in self._wms_stock_snapshot(
            decision.replacement_package_id
        )}
        return expected.keys() == current.keys() and all(
            not uom.compare(qty, current[key])
            for key, qty in expected.items()
        )

    @api.model
    def _wms_serialize_packages(self, packages):
        """Version the same stable rows for reports and stock counts.

        An UPDATE, including a no-op, makes a stale repeatable-read snapshot
        fail with a serialization error after a concurrent commit. Merely
        locking with SELECT FOR UPDATE would leave the old snapshot readable.
        IDs are sorted to keep a single lock order for multi-pallet scans.
        """
        for package_id in sorted(set(packages.ids)):
            self.env.cr.execute(
                "UPDATE stock_package SET write_date = write_date WHERE id = %s",
                (package_id,),
            )

    @api.model
    def _wms_latest_for_package(self, picking, package, root=None):
        if not picking or not package:
            return self.browse()
        origin = picking | picking._wms_backorder_parents()
        domain = [
            ("picking_id", "in", origin.ids),
            ("planned_package_id", "=", package.id),
        ]
        if root:
            domain.append(("root_package_id", "=", root.id))
        return self.search(domain, order="reported_at desc, id desc", limit=1)

    @api.model
    def _wms_active_chain(self, picking, root):
        """Return the currently approved candidate and its exact report."""
        current = root
        approval = self.browse()
        predecessor = self.browse()
        seen = set()
        while current and current.id not in seen:
            seen.add(current.id)
            report = self._wms_latest_for_package(picking, current, root)
            if not report:
                return current, approval, False
            # A successor's older report belongs to a previous replacement
            # cycle. Only a report made after the decision leading here can
            # extend the current chain.
            if predecessor and (report.reported_at, report.id) <= (
                predecessor.reported_at, predecessor.id
            ):
                return current, approval, False
            decision = report.decision_ids.sorted("id")[-1:]
            if decision and decision.decision == "replacement_approved":
                approval = report
                predecessor = report
                current = decision.replacement_package_id
                continue
            if decision and decision.decision in (
                "original_usable", "replacement_refused_usable"
            ):
                return current, approval, False
            return current, report, True
        raise UserError(_("The pallet replacement chain is circular."))

    @api.model
    def _wms_audit_allows_count(self, picking, move, package, audit):
        """A counted audited line must still belong to its own active root."""
        if not audit or not audit._wms_move_is_current(picking, move):
            return False
        active, _approval, pending = self._wms_active_chain(
            picking, audit.root_package_id
        )
        return active == package and not pending

    @api.model
    def _wms_current_roots(self, picking):
        origins = picking | picking._wms_backorder_parents()
        return self.search([
            ("picking_id", "in", origins.ids),
        ]).root_package_id

    @api.model
    def _wms_pending_for_package(self, picking, package, move=None):
        """Only unresolved reports on a current chain for this physical pallet."""
        for root in self._wms_current_roots(picking) | package:
            active, report, pending = self._wms_active_chain(picking, root)
            if active == package and pending and report and not (
                report.decision_ids
            ) and (
                not move or report._wms_move_is_current(picking, move)
            ):
                return report
        return self.browse()

    @api.model
    def _wms_approved_for_scan(self, picking, move, scanned):
        """Latest report approval for a candidate, or an unresolved report."""
        if self._wms_pending_for_package(picking, scanned, move):
            return (
                self.browse(), self.env["wms.pallet.issue.decision"], True
            )
        reports_seen = False
        roots = (
            move.move_line_ids.filtered(
                lambda line: not line.wms_issue_report_id
            ).package_id
            | move.move_line_ids.wms_issue_report_id.root_package_id
        )
        allowed_original = False
        if picking.backorder_id:
            ancestors = picking._wms_backorder_parents()
            roots |= self.search([
                ("picking_id", "in", ancestors.ids),
            ]).filtered(
                lambda report: report._wms_move_is_current(picking, move)
            ).root_package_id
        for root in roots:
            latest = self._wms_latest_for_package(picking, root, root)
            if latest and latest._wms_move_is_current(picking, move):
                reports_seen = True
            active, report, pending = self._wms_active_chain(picking, root)
            if active == scanned and report and not pending and (
                report._wms_move_is_current(picking, move)
            ):
                decision = report.decision_ids.sorted("id")[-1:]
                if (
                    decision and decision.decision == "replacement_approved"
                    and report._wms_remaining_root_qty(picking, move) > 0
                ):
                    return report, decision, True
            if active == scanned and not report and latest and (
                latest._wms_move_is_current(picking, move)
            ):
                decision = latest.decision_ids.sorted("id")[-1:]
                allowed_original |= bool(decision and decision.decision in (
                    "original_usable", "replacement_refused_usable"
                ))
        return (
            self.browse(), self.env["wms.pallet.issue.decision"],
            reports_seen and not allowed_original,
        )

    @api.model
    def _wms_blocks_package(self, picking, package):
        if not package:
            return False
        if self._wms_pending_for_package(picking, package):
            return True
        if self._wms_outstanding_returns(picking, package):
            return True
        roots = self._wms_current_roots(picking)
        if not self._wms_latest_for_package(picking, package) or (
            picking.move_line_ids.filtered(
                lambda line: line.package_id == package
                and not line.wms_issue_report_id and line.quantity > 0
            )
        ):
            roots |= package
        for root in roots:
            active, _report, pending = self._wms_active_chain(picking, root)
            if active == package and not pending and not (
                self._wms_outstanding_chain_returns(picking, root)
            ):
                return False
        return True

    def _wms_require_return_before_release(self):
        for report in self:
            if report.physical_move_declaration == "needs_return" and not (
                report.return_proved_at
            ):
                raise UserError(_(
                    "Scan the original pallet and its reserved position "
                    "before releasing its reservation."
                ))

    @api.model
    def _wms_outstanding_returns(self, picking, package):
        origins = picking | picking._wms_backorder_parents()
        return self.search([
            ("picking_id", "in", origins.ids),
            ("planned_package_id", "=", package.id),
            ("physical_move_declaration", "=", "needs_return"),
            ("return_proved_at", "=", False),
        ])

    @api.model
    def _wms_outstanding_chain_returns(self, picking, root):
        origins = picking | picking._wms_backorder_parents()
        return self.search([
            ("picking_id", "in", origins.ids),
            ("root_package_id", "=", root.id),
            ("physical_move_declaration", "=", "needs_return"),
            ("return_proved_at", "=", False),
        ])

    @api.model
    def _wms_require_all_returns_before_release(self, picking, package):
        """A later report cannot erase proof owed for the same reservation."""
        self._wms_outstanding_returns(
            picking, package
        )._wms_require_return_before_release()

    def _wms_issue_short_on(self, picking):
        """Only the pallet quantity named in this report needs consent."""
        self.ensure_one()
        moves = picking.move_ids.filtered(
            lambda move: move.state != "cancel"
            and self._wms_move_is_current(picking, move)
        )
        native_due = sum(move.uom_id._compute_quantity(
            move.product_uom_qty, self.move_id.product_id.uom_id,
            round=False,
        ) for move in moves)
        report_lineage = self.picking_id | self.picking_id._wms_backorder_chain()

        def shipped_for_report(ancestor, candidate):
            if candidate.product_id != self.move_id.product_id:
                return False
            if candidate.wms_issue_report_id:
                return (
                    candidate.wms_issue_report_id.root_package_id
                    == self.root_package_id
                    and candidate.wms_issue_report_id._wms_move_is_current(
                        ancestor, candidate.move_id
                    )
                )
            return (
                candidate.package_id == self.root_package_id
                and self._wms_move_is_current(ancestor, candidate.move_id)
            )

        shipped = sum(line.quantity_product_uom for ancestor in (
            picking._wms_backorder_parents().filtered(
                lambda parent: parent.state == "done"
                and parent in report_lineage
            )
        ) for line in ancestor.move_line_ids.filtered(
            lambda candidate: shipped_for_report(ancestor, candidate)
        ))
        due = min(max(self.planned_qty - shipped, 0), native_due)

        def belongs_to_root(line):
            if not self._wms_move_is_current(picking, line.move_id):
                return False
            audit = line.wms_issue_report_id
            if audit:
                return (
                    audit.root_package_id == self.root_package_id
                    and audit._wms_move_is_current(picking, line.move_id)
                )
            return line.package_id == self.root_package_id

        prepared = sum(line.uom_id._compute_quantity(
            line.qty_picked, self.move_id.product_id.uom_id, round=False
        ) for line in picking.move_line_ids.filtered(
            belongs_to_root
        ))
        return self.move_id.product_id.uom_id.compare(
            prepared, due
        ) < 0

    def _wms_check_request_decider(self):
        self.ensure_one()
        request = self.picking_id.wms_outbound_request_id
        if (
            self.company_id not in self.env.companies
            or not (self.env.su or self.env.user.has_group(ACCEPT_GROUP))
            or (
                request
                and not self.env.su
                and self.env.user != request.user_id
                and not self.env.user.has_group(
                    "wms_security.group_responsable_logistique"
                )
            )
        ):
            raise AccessError(_(
                "Only the request handler may decide this pallet issue."
            ))
        self.check_access("read")

    def action_wms_record_return_scan(self, pallet_barcode, location_barcode):
        self.ensure_one()
        self.check_access("read")
        if (
            self.company_id not in self.env.companies
            or self.picking_id.state in ("done", "cancel")
            or not self.env.user.has_group("stock.group_stock_user")
            or (
                self.picking_id.user_id != self.env.user
                and not self.env.user.has_group("stock.group_stock_manager")
            )
        ):
            raise AccessError(_("Only the assigned stock operator may scan the return."))
        if self.physical_move_declaration != "needs_return":
            raise UserError(_("This pallet needs no physical return proof."))
        self._wms_serialize_packages(self.planned_package_id)
        if self.return_proved_at:
            raise UserError(_("The original pallet return is already proved."))
        package = self.planned_package_id
        expected = self.original_location_id
        scanned = self.env["stock.package"]._wms_label_qr_reference(
            (pallet_barcode or "").strip()
        )
        if (
            scanned != package.name
            or not expected.barcode
            or (location_barcode or "").strip() != expected.barcode
            # Other exits may reserve free units without moving this pallet.
            # The return scan proves physical contents and position only.
            or [row[:-1] for row in self._wms_stock_snapshot(package)]
            != [row[:-1] for row in self.original_stock_snapshot]
        ):
            raise UserError(_(
                "Scan the original pallet and its exact reserved position."
            ))
        shared = self.search([
            ("source_wizard_id", "=", self.source_wizard_id),
            ("picking_id", "=", self.picking_id.id),
            ("planned_package_id", "=", package.id),
            ("original_location_id", "=", expected.id),
            ("physical_move_declaration", "=", "needs_return"),
        ])
        if any(report.original_stock_snapshot != self.original_stock_snapshot
               for report in shared):
            raise UserError(_(
                "Scan the original pallet and its exact reserved position."
            ))
        shared.sudo().with_context(**{_RETURN_KEY: _RETURN_CAPABILITY}).write({
            "return_package_barcode": pallet_barcode,
            "return_location_barcode": expected.barcode,
            "return_proved_by_id": self.env.user.id,
            "return_proved_at": fields.Datetime.now(),
        })
        return True

    def action_wms_open_return_proof(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Prove original pallet return"),
            "res_model": "wms.pallet.issue.return.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_report_id": self.id},
        }

    def action_wms_authorize_partial(self, reference, picking=None):
        self.ensure_one()
        request = self.picking_id.wms_outbound_request_id
        picking = picking or self.picking_id
        if (
            not request
            or picking.wms_outbound_request_id != request
            or picking not in (
                self.picking_id | self.picking_id._wms_backorder_chain()
            )
            or picking.company_id != self.company_id
            or self.company_id not in self.env.companies
            or not (
                self.env.user == request.user_id
                or self.env.user.has_group("wms_security.group_responsable_logistique")
                or self.env.su
            )
        ):
            raise AccessError(_(
                "Only the request handler may record the customer's "
                "partial-shipment authorization."
            ))
        request.check_access("read")
        self._wms_serialize_packages(
            picking.move_line_ids.package_id | self.planned_package_id
        )
        if not (reference or "").strip():
            raise UserError(_("Record the customer's reference or instruction."))
        if self.authorization_ids.filtered(lambda auth: auth.picking_id == picking):
            raise UserError(_("This partial shipment is already authorized."))
        self.env["wms.pallet.issue.partial.authorization"]._wms_record(
            self, picking, reference.strip()
        )
        return True

    def action_wms_open_partial_authorization(self):
        self.ensure_one()
        eligible = (
            self.picking_id | self.picking_id._wms_backorder_chain()
        ).filtered(lambda picking: picking.state not in ("done", "cancel"))
        return {
            "type": "ir.actions.act_window",
            "name": _("Authorize partial shipment"),
            "res_model": "wms.pallet.issue.partial.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_report_id": self.id,
                "default_picking_id": eligible[:1].id or self.picking_id.id,
            },
        }

    def action_wms_allow_original(self, reason):
        self.ensure_one()
        self._wms_check_request_decider()
        if not (reason or "").strip():
            raise UserError(_("Explain why the original pallet is usable."))
        self._wms_serialize_packages(self.planned_package_id)
        latest = self._wms_latest_for_package(
            self.picking_id, self.planned_package_id, self.root_package_id
        )
        if latest != self or self.decision_ids:
            raise UserError(_("This pallet report has already been decided."))
        if self.picking_id.move_line_ids.filtered(
            lambda line: line.wms_issue_report_id == self
            and line.wms_swap_approval_state == "pending"
        ):
            raise UserError(_("Decide the pending replacement first."))
        self.env["wms.pallet.issue.decision"]._wms_record(
            self, "original_usable", reason.strip()
        )
        return True

    def _wms_move_is_current(self, picking, move):
        """Match the original move to a uniquely traceable native backorder."""
        self.ensure_one()
        if picking == self.picking_id:
            return move == self.move_id
        if (
            picking not in self.picking_id._wms_backorder_chain()
            or picking.company_id != self.company_id
            or picking.wms_outbound_request_id
            != self.picking_id.wms_outbound_request_id
        ):
            return False
        if not self.request_line_id:
            # Core splits a direct move through copy_data and does not store a
            # parent move ID. Require a unique copied stock identity on every
            # picking in the native backorder chain; ambiguity fails closed.
            def stock_identity(candidate):
                return (
                    candidate.company_id, candidate.product_id,
                    candidate.uom_id, candidate.location_id,
                    candidate.location_dest_id, candidate.restrict_lot_id,
                    candidate.restrict_partner_id,
                    candidate.wms_restrict_pallet_id, candidate.partner_id,
                    candidate.origin,
                )

            identity = stock_identity(self.move_id)
            current = picking
            while current and current != self.picking_id:
                matches = current.move_ids.filtered(
                    lambda candidate: stock_identity(candidate) == identity
                )
                if len(matches) != 1 or (current == picking and matches != move):
                    return False
                current = current.backorder_id
            originals = self.picking_id.move_ids.filtered(
                lambda candidate: stock_identity(candidate) == identity
            )
            return len(originals) == 1 and originals == self.move_id
        lines = picking._wms_request_lines(
            picking.wms_outbound_request_id
        )
        return move in picking._wms_line_moves(lines).get(
            self.request_line_id, self.env["stock.move"]
        )

    def _wms_remaining_root_qty(self, picking, move):
        """Unprepared quantity of this root on the exact live move."""
        self.ensure_one()
        root = self.root_package_id
        lines = move.move_line_ids.filtered(
            lambda line: line.state not in ("done", "cancel")
        )
        reserved = sum(lines.filtered(
            lambda line: line.package_id == root
            and (not line.wms_issue_report_id
                 or line.wms_issue_report_id.root_package_id == root)
        ).mapped("quantity_product_uom"))
        picked = sum(line.uom_id._compute_quantity(
            line.qty_picked, move.product_id.uom_id, round=False
        ) for line in lines.filtered(
            lambda line: (
                line.wms_issue_report_id.root_package_id == root
                and line.wms_issue_report_id._wms_move_is_current(
                    picking, line.move_id
                )
            ) or (line.package_id == root and not line.wms_issue_report_id)
        ))
        return reserved - picked

    def _wms_validate_candidate(self, package, picking=None, move=None):
        self.ensure_one()
        picking = picking or self.picking_id
        move = move or self.move_id
        if not self._wms_move_is_current(picking, move):
            raise UserError(_(
                "The photo approval does not belong to this delivery move."
            ))
        current = self.root_package_id
        ancestors = self.env["stock.package"]
        while current and current not in ancestors:
            ancestors |= current
            if current == self.planned_package_id:
                break
            prior = self._wms_latest_for_package(
                picking, current, self.root_package_id
            )
            decision = prior.decision_ids.sorted("id")[-1:]
            if not decision or decision.decision != "replacement_approved":
                break
            current = decision.replacement_package_id
        if package in ancestors:
            raise UserError(_(
                "A replacement pallet cannot repeat an earlier pallet "
                "in this issue."
            ))
        # The scanner treats an ordinary reservation anywhere on this picking
        # as a planned package. It cannot distinguish that planned count from
        # a photo-approved replacement for another root.
        if package and picking.move_line_ids.filtered(
            lambda line: line.package_id == package
            and line.state not in ("done", "cancel")
            and not line.wms_issue_report_id
            and line.product_id.uom_id.compare(
                line.quantity_product_uom, 0
            ) > 0
        ):
            raise UserError(_(
                "The alternative pallet is already planned on this delivery."
            ))
        pallet = package.wms_pallet_id
        owner = (picking.owner_id or picking.partner_id).commercial_partner_id
        quants = package.quant_ids.filtered(
            lambda quant: quant.quantity > 0
            and quant.location_id.usage == "internal"
        )
        if (
            not package or package == self.planned_package_id
            or package == self.root_package_id
            or not pallet or pallet.company_id != self.company_id
            or pallet.owner_id.commercial_partner_id != owner
            or pallet.state != "stored" or pallet.wms_quarantined
            or pallet.product_id != move.product_id
            or not quants or len(quants.location_id) != 1
            or not quants.location_id.parent_path.startswith(
                picking.location_id.parent_path
            )
            or any(quant.product_id != move.product_id for quant in quants)
            or any(
                quant.owner_id
                and quant.owner_id.commercial_partner_id != owner
                for quant in quants
            )
        ):
            raise UserError(_("The alternative pallet is not eligible."))
        request_line = self.request_line_id
        if (
            move.wms_restrict_pallet_id
            or picking.wms_picking_strategy == "palette_precise"
            or request_line.pallet_id
            or (request_line.pallet_ref or "").strip()
        ):
            raise UserError(_("A pallet imposed by the client cannot be replaced."))
        if (
            (request_line.lot_id and any(
                quant.lot_id != request_line.lot_id for quant in quants
            ))
            or (move.restrict_lot_id and any(
                quant.lot_id != move.restrict_lot_id for quant in quants
            ))
        ):
            raise UserError(_("The alternative pallet has the wrong lot."))
        if request_line.expiry_date and (
            not pallet.lot_line_ids or any(
                lot.expiry_date != request_line.expiry_date
                for lot in pallet.lot_line_ids
            )
        ):
            raise UserError(_("The alternative pallet has the wrong expiry date."))
        needed = self._wms_remaining_root_qty(picking, move)
        available = sum(
            quant.quantity - quant.reserved_quantity for quant in quants
        )
        # A counted candidate can retain its own reservation when a later
        # photo reopens it. Credit only this report's still unpicked quantity
        # at the same physical stock position; other exits' reservations stay
        # unavailable.
        candidate_lines = move.move_line_ids.filtered(
            lambda line: line.package_id == package
            and line.wms_issue_report_id.root_package_id == self.root_package_id
            and line.wms_issue_report_id._wms_move_is_current(
                picking, line.move_id
            )
            and line.state not in ("done", "cancel")
        )
        for quant in quants:
            own_reserved = sum(
                max(
                    line.quantity_product_uom - line.uom_id._compute_quantity(
                        line.qty_picked, move.product_id.uom_id, round=False
                    ),
                    0,
                )
                for line in candidate_lines
                if line.product_id == quant.product_id
                and line.lot_id == quant.lot_id
                and line.owner_id == quant.owner_id
                and line.location_id == quant.location_id
            )
            available += min(quant.reserved_quantity, own_reserved)
        if (
            move.product_id.uom_id.compare(needed, 0) <= 0
            or move.product_id.uom_id.compare(available, needed) < 0
        ):
            raise UserError(_("The alternative pallet has insufficient free stock."))

    def _wms_replacement_candidates(self):
        """Use the request's existing strategy, then validate live stock."""
        self.ensure_one()
        request = self.picking_id.wms_outbound_request_id
        if request and self.request_line_id:
            pallets = request._wms_line_candidates(self.request_line_id)
        else:
            owner = (self.picking_id.owner_id or self.picking_id.partner_id)
            pallets = self.env["wms.pallet"].search([
                ("product_id", "=", self.move_id.product_id.id),
                ("owner_id", "=", owner.id),
                ("company_id", "=", self.company_id.id),
                ("state", "=", "stored"),
            ])
        candidates = self.env["stock.package"]
        for pallet in pallets:
            package = pallet.package_id
            try:
                self._wms_validate_candidate(package)
            except UserError:
                continue
            candidates |= package
        return candidates

    def action_wms_approve_replacement(self, package, reason):
        self.ensure_one()
        self._wms_check_request_decider()
        if not (reason or "").strip():
            raise UserError(_("Explain the approved pallet replacement."))
        package = self.env["stock.package"].browse(
            package.id if isinstance(package, models.BaseModel) else package
        )
        self._wms_serialize_packages(
            self.picking_id.move_line_ids.package_id | package
        )
        latest = self._wms_latest_for_package(
            self.picking_id, self.planned_package_id, self.root_package_id
        )
        if latest != self or self.picking_id.state in ("done", "cancel"):
            raise UserError(_("This pallet report is no longer current."))
        if self.decision_ids:
            raise UserError(_("This pallet report has already been decided."))
        if [row[:-1] for row in self._wms_stock_snapshot(
            self.planned_package_id
        )] != [row[:-1] for row in self.original_stock_snapshot]:
            raise UserError(_("The planned pallet stock changed after its photo."))
        self._wms_validate_candidate(package)
        self.env["wms.pallet.issue.decision"]._wms_record(
            self, "replacement_approved", reason.strip(), package=package,
            snapshot=self._wms_stock_snapshot(package),
        )
        return True

    def action_wms_open_replacement_approval(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Approve replacement pallet"),
            "res_model": "wms.pallet.issue.approval.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_report_id": self.id},
        }

    def action_wms_open_original_decision(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Allow the original pallet"),
            "res_model": "wms.pallet.issue.original.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_report_id": self.id},
        }

    def action_wms_refuse(self, reason, original_usable):
        self.ensure_one()
        self._wms_check_request_decider()
        if not (reason or "").strip():
            raise UserError(_("Explain the refusal of this pallet issue."))
        self._wms_serialize_packages(self.picking_id.move_line_ids.package_id)
        latest = self._wms_latest_for_package(
            self.picking_id, self.planned_package_id, self.root_package_id
        )
        if latest != self or self.picking_id.state in ("done", "cancel"):
            raise UserError(_("This pallet report is no longer current."))
        if self.decision_ids:
            raise UserError(_("This pallet report has already been decided."))
        if self.replacement_line_ids.filtered(
            lambda line: line.qty_picked or line.barcode_scanned
        ):
            raise UserError(_("A counted replacement cannot be refused."))
        self.env["wms.pallet.issue.decision"]._wms_record(
            self,
            "replacement_refused_usable" if original_usable
            else "replacement_refused_unusable",
            reason.strip(),
        )
        return True

    def action_wms_open_refusal(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Refuse pallet issue"),
            "res_model": "wms.pallet.issue.refusal.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_report_id": self.id},
        }

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get(_CREATE_KEY) is not _CREATE_CAPABILITY:
            raise AccessError(
                _("A pallet issue is recorded by the scanner action.")
            )
        return super().create(vals_list)

    def write(self, vals):
        if vals and not (
            set(vals) <= _RETURN_FIELDS
            and self.env.context.get(_RETURN_KEY) is _RETURN_CAPABILITY
            and all(not report.return_proved_at for report in self)
        ):
            raise AccessError(_("A pallet issue report cannot be changed."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_immutable_report(self):
        raise AccessError(_("A pallet issue report cannot be deleted."))


def create_pallet_issue_report(env, vals):
    """The capability is a Python object; an RPC context cannot supply it."""
    return (
        env["wms.pallet.issue.report"]
        .sudo()
        .with_context(**{_CREATE_KEY: _CREATE_CAPABILITY})
        .create(vals)
    )


class WmsPalletIssueDecision(models.Model):
    _name = "wms.pallet.issue.decision"
    _description = "Pallet Issue Decision"
    _order = "id desc"
    _check_company_auto = True

    report_id = fields.Many2one(
        "wms.pallet.issue.report", required=True, ondelete="restrict",
        check_company=True, index=True,
    )
    company_id = fields.Many2one(
        "res.company", related="report_id.company_id", store=True, index=True
    )
    decision = fields.Selection(
        [
            ("original_usable", "Original Usable"),
            ("replacement_approved", "Replacement Approved"),
            ("replacement_refused_usable", "Replacement Refused; Original Usable"),
            ("replacement_refused_unusable", "Replacement Refused; Original Unusable"),
        ],
        required=True,
    )
    replacement_line_id = fields.Many2one(
        "stock.move.line", ondelete="set null", check_company=True
    )
    replacement_package_id = fields.Many2one(
        "stock.package", ondelete="restrict", check_company=True
    )
    candidate_stock_snapshot = fields.Json()
    reason = fields.Text(required=True)
    user_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    decided_at = fields.Datetime(required=True)

    @api.model
    def _wms_record(
        self, report, decision, reason, line=None, package=None, snapshot=None
    ):
        vals = {
            "report_id": report.id,
            "decision": decision,
            "replacement_line_id": line.id if line else False,
            "replacement_package_id": (
                package.id if package else line.package_id.id if line else False
            ),
            "candidate_stock_snapshot": snapshot or False,
            "reason": reason,
            "user_id": self.env.user.id,
            "decided_at": fields.Datetime.now(),
        }
        return self.sudo().with_context(
            **{_DECISION_KEY: _DECISION_CAPABILITY}
        ).create(vals)

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get(_DECISION_KEY) is not _DECISION_CAPABILITY:
            raise AccessError(_("A pallet issue decision is recorded by its action."))
        return super().create(vals_list)

    def write(self, vals):
        if vals:
            raise AccessError(_("A pallet issue decision cannot be changed."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_immutable_decision(self):
        raise AccessError(_("A pallet issue decision cannot be deleted."))


class WmsOutboundRequest(models.Model):
    _inherit = "wms.outbound.request"

    def action_wms_pallet_issue_reports(self):
        self.ensure_one()
        self.check_access("read")
        return {
            "type": "ir.actions.act_window",
            "name": _("Pallet issue reports"),
            "res_model": "wms.pallet.issue.report",
            "view_mode": "list,form",
            "domain": [("picking_id.wms_outbound_request_id", "=", self.id)],
            "context": {"create": False},
        }


class WmsPalletIssuePartialAuthorization(models.Model):
    _name = "wms.pallet.issue.partial.authorization"
    _description = "Customer Authorization for a Partial Pallet Issue Shipment"
    _check_company_auto = True

    report_id = fields.Many2one(
        "wms.pallet.issue.report", required=True, ondelete="restrict",
        check_company=True,
    )
    picking_id = fields.Many2one(
        "stock.picking", required=True, ondelete="restrict", check_company=True
    )
    company_id = fields.Many2one(
        "res.company", related="report_id.company_id", store=True, index=True
    )
    reference = fields.Text(required=True)
    user_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    authorized_at = fields.Datetime(required=True)

    _report_picking_unique = models.UniqueIndex("(report_id, picking_id)")

    @api.model
    def _wms_record(self, report, picking, reference):
        return self.sudo().with_context(
            **{_AUTHORIZE_KEY: _AUTHORIZE_CAPABILITY}
        ).create({
            "report_id": report.id,
            "picking_id": picking.id,
            "reference": reference,
            "user_id": self.env.user.id,
            "authorized_at": fields.Datetime.now(),
        })

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get(_AUTHORIZE_KEY) is not _AUTHORIZE_CAPABILITY:
            raise AccessError(_("Customer authorization is recorded by its action."))
        return super().create(vals_list)

    def write(self, vals):
        if vals:
            raise AccessError(_("Customer authorization cannot be changed."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_immutable_authorization(self):
        raise AccessError(_("Customer authorization cannot be deleted."))
