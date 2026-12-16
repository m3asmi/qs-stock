# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Photo-first issue report for the pallet planned on an outbound scan."""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Command

from .wms_pallet_issue_report import create_pallet_issue_report


class WmsPalletIssueWizard(models.TransientModel):
    _name = "wms.pallet.issue.wizard"
    _description = "Report an Outbound Pallet Issue"

    picking_id = fields.Many2one("stock.picking", required=True, readonly=True)
    available_package_ids = fields.Many2many(
        "stock.package", compute="_compute_available_package_ids"
    )
    planned_package_id = fields.Many2one("stock.package", required=True)
    photo = fields.Image(required=True)
    physical_move_declaration = fields.Selection(
        [("never_moved", "Original Never Moved"),
         ("needs_return", "Original Needs Return")],
        required=True,
    )

    @api.depends(
        "picking_id.move_line_ids.package_id",
        "picking_id.move_line_ids.quantity",
        "picking_id.move_line_ids.qty_picked",
    )
    def _compute_available_package_ids(self):
        for wizard in self:
            lines = wizard.picking_id.move_line_ids.filtered(
                lambda line: line.state not in ("done", "cancel")
                and not line.uom_id.is_zero(line.quantity)
            )
            packages = lines.package_id
            reports = self.env["wms.pallet.issue.report"]
            for root in lines.package_id:
                active, approval, pending = reports._wms_active_chain(
                    wizard.picking_id, root
                )
                if approval and not pending:
                    packages |= active
            wizard.available_package_ids = packages

    def _wms_planned_lines(self, picking, package):
        """Reserved root lines, also for an approved uncounted successor."""
        lines = picking.move_line_ids.filtered(
            lambda line: line.package_id == package
            and line.state not in ("done", "cancel")
            and not line.uom_id.is_zero(line.quantity)
        )
        reports = self.env["wms.pallet.issue.report"]
        for root in picking.move_line_ids.package_id:
            active, approval, pending = reports._wms_active_chain(picking, root)
            if active == package and approval and not pending:
                root_lines = picking.move_line_ids.filtered(
                    lambda line: line.package_id == root
                    and line.state not in ("done", "cancel")
                    and not line.uom_id.is_zero(line.quantity)
                )
                return lines or root_lines, root
        if lines:
            return lines, package
        return picking.move_line_ids.browse(), self.env["stock.package"]

    def _wms_validate_picking(self):
        self.ensure_one()
        picking = self.picking_id
        picking.check_access("read")
        if picking.company_id not in self.env.companies:
            raise AccessError(_("This delivery belongs to another company."))
        if not self.env.user.has_group("stock.group_stock_user"):
            raise AccessError(
                _("Only a stock operator can report a pallet issue.")
            )
        if picking.user_id != self.env.user and not self.env.user.has_group(
            "stock.group_stock_manager"
        ):
            raise AccessError(
                _("Only the assigned operator can report this pallet.")
            )
        if picking.state not in ("assigned", "confirmed", "waiting") or not (
            picking.picking_type_id._wms_swap_approval_enforced()
        ):
            raise UserError(
                _("Pallet issue reporting is unavailable on this delivery.")
            )
        return picking

    def action_confirm(self):
        self.ensure_one()
        picking = self._wms_validate_picking()
        package = self.planned_package_id
        reports = self.env["wms.pallet.issue.report"]

        def report_allocations():
            origins = self.env["stock.package"]
            active_lines = picking.move_line_ids.filtered(
                lambda line: line.state not in ("done", "cancel")
                and (
                    not line.uom_id.is_zero(line.quantity)
                    or not line.uom_id.is_zero(line.qty_picked)
                    or line.barcode_scanned
                    or line.barcode_scan_state == "done_forced"
                )
            )
            for candidate in active_lines.filtered(
                lambda line: line.package_id == package
            ):
                audit = candidate.wms_issue_report_id
                if not audit:
                    origins |= candidate.package_id
                elif audit._wms_move_is_current(picking, candidate.move_id):
                    active, _approval, pending = reports._wms_active_chain(
                        picking, audit.root_package_id
                    )
                    if active == package and not pending:
                        origins |= audit.root_package_id
            possible_roots = (
                active_lines.package_id
                | active_lines.wms_issue_report_id.root_package_id
            )
            for root in possible_roots:
                active, approval, pending = reports._wms_active_chain(
                    picking, root
                )
                related_moves = active_lines.filtered(
                    lambda line: line.package_id == root
                    or line.wms_issue_report_id.root_package_id == root
                ).move_id
                if active == package and approval and not pending and any(
                    approval._wms_move_is_current(picking, move)
                    for move in related_moves
                ):
                    origins |= root
            allocations = []
            for origin in origins:
                audited = active_lines.filtered(
                    lambda line: line.package_id == package
                    and line.wms_issue_report_id.root_package_id == origin
                    and line.wms_issue_report_id._wms_move_is_current(
                        picking, line.move_id
                    )
                )
                reserved = active_lines.filtered(
                    lambda line: line.package_id == origin
                    and not line.wms_issue_report_id
                    and not line.uom_id.is_zero(line.quantity)
                )
                relevant = audited or reserved
                if not relevant or len(relevant.move_id) != 1:
                    raise UserError(_(
                        "Choose one pallet currently reserved on this delivery."
                    ))
                allocations.append((origin, relevant))
            if len(set(
                move.id for _origin, relevant in allocations
                for move in relevant.move_id
            )) > 1:
                raise UserError(_(
                    "This replacement pallet is assigned to multiple delivery "
                    "moves. Contact the coordinator before reporting this pallet."
                ))
            return allocations

        existing = reports.search(
            [("source_wizard_id", "=", self.id)], limit=1
        )
        if existing:
            return {"type": "ir.actions.act_window_close"}
        if reports._wms_pending_for_package(picking, package):
            raise UserError(_("This pallet already has a pending photo report."))
        lines, root = self._wms_planned_lines(picking, package)
        if not lines:
            raise UserError(
                _("Choose one pallet currently reserved on this delivery.")
            )
        report_allocations()
        reports._wms_serialize_packages(picking.move_line_ids.package_id | package)
        existing = reports.search(
            [("source_wizard_id", "=", self.id)], limit=1
        )
        if existing:
            return {"type": "ir.actions.act_window_close"}
        if reports._wms_pending_for_package(picking, package):
            raise UserError(_("This pallet already has a pending photo report."))
        lines, root = self._wms_planned_lines(picking, package)
        if not lines:
            raise UserError(
                _("Choose one pallet currently reserved on this delivery.")
            )
        allocations = report_allocations()
        if not self.photo:
            raise UserError(
                _("Take a photo of the pallet issue before reporting it.")
            )
        if not allocations:
            raise UserError(
                _("Choose one pallet currently reserved on this delivery.")
            )
        positions = package.quant_ids.filtered(
            lambda quant: quant.quantity > 0
            and quant.location_id.usage == "internal"
        ).location_id
        if len(positions) != 1 or any(
            origin == package and positions != relevant[0].location_id
            for origin, relevant in allocations
        ):
            raise UserError(_("The planned pallet has no unique stock position."))
        if picking.owner_id or picking.partner_id:
            expected = (
                picking.owner_id or picking.partner_id
            ).commercial_partner_id
            owners = (
                package.wms_pallet_id.owner_id
                | package.owner_id
                | package.quant_ids.owner_id
            ).commercial_partner_id
            if owners != expected:
                raise AccessError(_("This pallet belongs to another client."))
        if any(relevant[0].company_id != picking.company_id
               for origin, relevant in allocations) or (
            package.company_id and package.company_id != picking.company_id
        ):
            raise AccessError(_("This pallet belongs to another company."))
        if picking.move_line_ids.filtered(
            lambda candidate: candidate.wms_swap_replaced_package_id == package
            and candidate.wms_swap_approval_state == "pending"
        ):
            raise UserError(
                _(
                    "A pallet change for this planned pallet is "
                    "already pending."
                )
            )
        request = picking.wms_outbound_request_id
        request_lines = self.env["wms.outbound.request.line"]
        if request:
            request_lines = picking._wms_request_lines(request)
            line_moves = picking._wms_line_moves(request_lines)
        with self.env.cr.savepoint():
            for origin, relevant in allocations:
                line = relevant[0]
                request_line = request_lines.filtered(
                    lambda candidate: line.move_id in line_moves[candidate]
                ) if request else request_lines
                if request and len(request_line) != 1:
                    raise UserError(_(
                        "The planned pallet has no unique client request line."
                    ))
                create_pallet_issue_report(self.env, {
                    "picking_id": picking.id,
                    "move_id": line.move_id.id,
                    "request_line_id": request_line.id or False,
                    "planned_package_id": package.id,
                    "root_package_id": origin.id,
                    "original_location_id": positions.id,
                    "owner_id": (picking.owner_id or picking.partner_id).id
                    or False,
                    "company_id": picking.company_id.id,
                    "user_id": self.env.user.id,
                    "reported_at": fields.Datetime.now(),
                    "photo": self.photo,
                    "physical_move_declaration": self.physical_move_declaration,
                    "original_stock_snapshot": self.env[
                        "wms.pallet.issue.report"
                    ]._wms_stock_snapshot(package),
                    "planned_qty": sum(relevant.mapped("quantity_product_uom")),
                    "other_planned_package_ids": [Command.set(
                        (picking.move_line_ids.filtered(
                            lambda candidate: candidate.move_id == line.move_id
                            and candidate.package_id != origin
                            and candidate.package_id != package
                            and not candidate.wms_issue_report_id
                            and candidate.quantity > 0
                        ).package_id).ids
                    )],
                    "source_wizard_id": self.id,
                })
            # The scanner may keep a zero-reservation line bearing the old
            # scan mark. Reopen every line of this reported pallet on its move.
            affected_moves = self.env["stock.move"]
            for origin, relevant in allocations:
                affected_moves |= relevant.move_id
            reset_lines = picking.move_line_ids.filtered(
                lambda candidate: candidate.package_id == package
                and candidate.move_id in affected_moves
                and candidate.state not in ("done", "cancel")
            )
            counted = reset_lines.filtered(
                lambda candidate: not candidate.uom_id.is_zero(
                    candidate.qty_picked
                )
            )
            marked = reset_lines.filtered(
                lambda candidate: candidate.barcode_scanned
                or candidate.barcode_scan_state == "done_forced"
            )
            if counted or marked:
                (counted | marked).write({
                    "qty_picked": 0,
                    "barcode_scanned": False,
                    "barcode_scan_state": "pending",
                })
        return {"type": "ir.actions.act_window_close"}


class WmsPalletIssueRefusalWizard(models.TransientModel):
    _name = "wms.pallet.issue.refusal.wizard"
    _description = "Refuse an Outbound Pallet Replacement"

    report_id = fields.Many2one(
        "wms.pallet.issue.report", required=True, readonly=True
    )
    reason = fields.Text(required=True)
    original_usable = fields.Boolean(
        string="Original pallet is usable after inspection"
    )

    def action_confirm(self):
        self.ensure_one()
        self.report_id.action_wms_refuse(self.reason, self.original_usable)
        return {"type": "ir.actions.act_window_close"}


class WmsPalletIssueOriginalWizard(models.TransientModel):
    _name = "wms.pallet.issue.original.wizard"
    _description = "Allow the Original Pallet After Inspection"

    report_id = fields.Many2one(
        "wms.pallet.issue.report", required=True, readonly=True
    )
    reason = fields.Text(required=True)

    def action_confirm(self):
        self.ensure_one()
        self.report_id.action_wms_allow_original(self.reason)
        return {"type": "ir.actions.act_window_close"}


class WmsPalletIssueReturnWizard(models.TransientModel):
    _name = "wms.pallet.issue.return.wizard"
    _description = "Prove the Original Pallet Return"

    report_id = fields.Many2one(
        "wms.pallet.issue.report", required=True, readonly=True
    )
    pallet_barcode = fields.Text(required=True)
    location_barcode = fields.Char(required=True)

    def action_confirm(self):
        self.ensure_one()
        self.report_id.action_wms_record_return_scan(
            self.pallet_barcode, self.location_barcode
        )
        return {"type": "ir.actions.act_window_close"}


class WmsPalletIssuePartialWizard(models.TransientModel):
    _name = "wms.pallet.issue.partial.wizard"
    _description = "Record Customer Authorization for Partial Shipment"

    report_id = fields.Many2one(
        "wms.pallet.issue.report", required=True, readonly=True
    )
    available_picking_ids = fields.Many2many(
        "stock.picking", compute="_compute_available_picking_ids"
    )
    picking_id = fields.Many2one("stock.picking", required=True)
    reference = fields.Text(required=True)

    @api.depends("report_id")
    def _compute_available_picking_ids(self):
        for wizard in self:
            report = wizard.report_id
            wizard.available_picking_ids = (
                (report.picking_id | report.picking_id._wms_backorder_chain())
                .filtered(lambda picking: picking.state not in ("done", "cancel"))
                if report else self.env["stock.picking"]
            )

    def action_confirm(self):
        self.ensure_one()
        self.report_id.action_wms_authorize_partial(
            self.reference, picking=self.picking_id
        )
        return {"type": "ir.actions.act_window_close"}


class WmsPalletIssueApprovalWizard(models.TransientModel):
    _name = "wms.pallet.issue.approval.wizard"
    _description = "Approve an Alternative Pallet Before Scan"

    report_id = fields.Many2one(
        "wms.pallet.issue.report", required=True, readonly=True
    )
    available_package_ids = fields.Many2many(
        "stock.package", compute="_compute_available_package_ids"
    )
    replacement_package_id = fields.Many2one(
        "stock.package", required=True
    )
    reason = fields.Text(required=True)

    @api.depends("report_id")
    def _compute_available_package_ids(self):
        for wizard in self:
            wizard.available_package_ids = (
                wizard.report_id._wms_replacement_candidates()
                if wizard.report_id else self.env["stock.package"]
            )

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        report_id = values.get("report_id") or self.env.context.get(
            "default_report_id"
        )
        if "replacement_package_id" in fields_list and report_id:
            report = self.env["wms.pallet.issue.report"].browse(report_id)
            report.check_access("read")
            values["replacement_package_id"] = (
                report._wms_replacement_candidates()[:1].id or False
            )
        return values

    def action_confirm(self):
        self.ensure_one()
        self.report_id.action_wms_approve_replacement(
            self.replacement_package_id, self.reason
        )
        return {"type": "ir.actions.act_window_close"}
