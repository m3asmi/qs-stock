# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Two barcode reads prove the original pallet's return without moving stock."""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from odoo.addons.wms_outbound_request.models.security import without_defaults


_RELATED_FIELDS = (
    "company_id", "original_package_id", "original_location_id",
    "physical_move_declaration", "return_scan_expected",
)


class WmsAlternativeReturnProofWizard(models.TransientModel):
    _name = "wms.alternative.return.proof.wizard"
    _description = "Original Pallet Physical Return Proof"

    proposal_id = fields.Many2one(
        "wms.alternative.pallet.proposal", required=True, readonly=True,
    )
    current_picking_id = fields.Many2one(
        "stock.picking", required=True, readonly=True,
    )
    company_id = fields.Many2one(
        related="proposal_id.company_id", store=True, compute_sudo=False,
        readonly=True,
    )
    original_package_id = fields.Many2one(
        related="proposal_id.original_package_id", compute_sudo=False,
        readonly=True,
    )
    original_location_id = fields.Many2one(
        related="proposal_id.original_location_id", compute_sudo=False,
        readonly=True,
    )
    physical_move_declaration = fields.Selection(
        related="proposal_id.physical_move_declaration", compute_sudo=False,
        readonly=True,
    )
    return_scan_expected = fields.Boolean(
        string="Return Scan Expected", compute="_compute_return_scan_expected",
        compute_sudo=False,
    )
    pallet_barcode = fields.Char(string="Original Pallet Barcode", copy=False)
    location_barcode = fields.Char(string="Original Position Barcode", copy=False)

    @api.depends(
        "proposal_id.physical_move_declaration",
        "proposal_id.original_count_started",
        "proposal_id.return_proved_datetime",
        "proposal_id.move_id.move_line_ids.qty_picked",
        "proposal_id.move_id.move_line_ids.package_id",
    )
    def _compute_return_scan_expected(self):
        for wizard in self:
            proposal = wizard.proposal_id
            wizard.return_scan_expected = bool(
                proposal and proposal._wms_return_scan_needed()
                and not proposal.return_proved_datetime
            )

    @api.model_create_multi
    def create(self, vals_list):
        default_proposal_id = self.default_get(["proposal_id"]).get("proposal_id")
        default_picking_id = self.default_get(["current_picking_id"]).get(
            "current_picking_id"
        )
        for vals in vals_list:
            if any(name in vals for name in _RELATED_FIELDS):
                raise AccessError(_("Return proof details are server-managed."))
            proposal_id = (
                vals["proposal_id"] if "proposal_id" in vals
                else default_proposal_id
            )
            proposal = self.env["wms.alternative.pallet.proposal"].browse(
                proposal_id
            ).exists()
            if not proposal:
                raise AccessError(_("Choose an accessible pallet proposal."))
            proposal.check_access("read")
            picking = self.env["stock.picking"].browse(
                vals.get("current_picking_id") or default_picking_id
            ).exists()
            if (vals.get("current_picking_id") or default_picking_id) and not picking:
                raise AccessError(_("Choose an accessible pallet proposal."))
            current_move = proposal._wms_return_operator_rights(picking=picking)
            vals["proposal_id"] = proposal.id
            vals["current_picking_id"] = current_move.picking_id.id
            # The opened wizard is already saved. A context or personal
            # default must never stand in for the subsequent barcode reads.
            vals["pallet_barcode"] = False
            vals["location_barcode"] = False
        safe = without_defaults(
            self, ("proposal_id", "current_picking_id", "pallet_barcode", "location_barcode")
            + _RELATED_FIELDS
        )
        return super(WmsAlternativeReturnProofWizard, safe).create(vals_list)

    def write(self, vals):
        if {"proposal_id", "current_picking_id", *_RELATED_FIELDS} & vals.keys():
            raise AccessError(_("Return proof details are server-managed."))
        return super().write(vals)

    def action_declare_never_moved(self):
        self.ensure_one()
        self.proposal_id._wms_declare_physical_move(
            "never_moved", picking=self.current_picking_id
        )
        return {"type": "ir.actions.act_window_close"}

    def action_declare_needs_return(self):
        self.ensure_one()
        self.proposal_id._wms_declare_physical_move(
            "needs_return", picking=self.current_picking_id
        )
        return {
            "type": "ir.actions.act_window", "res_model": self._name,
            "res_id": self.id, "view_mode": "form", "target": "new",
        }

    def action_confirm_return(self):
        self.ensure_one()
        self.proposal_id._wms_record_return_scan(
            self.pallet_barcode, self.location_barcode,
            picking=self.current_picking_id,
        )
        self.write({"pallet_barcode": False, "location_barcode": False})
        return {"type": "ir.actions.act_window_close"}
