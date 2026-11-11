# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .qs_stock_commitment import (
    COMMITMENT_STATES,
    HANDOVER_SPLIT_KEY,
    check_commitment_state_change,
    check_commitment_write_rights,
    reset_workflow_defaults,
)

# What a commitment reserves: frozen once it leaves draft (to change it,
# release the commitment and commit again).
_LOCKED_FIELDS = {
    "commitment_id",
    "product_id",
    "lot_id",
    "location_id",
    "quantity",
    "uom_id",
}
_SYSTEM_FIELDS = {"reservation_id", "handover_move_id"}


class QsStockCommitmentLine(models.Model):
    _name = "qs.stock.commitment.line"
    _description = "Stock Commitment Line"
    _order = "commitment_id, id"
    _rec_name = "product_id"
    _check_company_auto = True

    commitment_id = fields.Many2one(
        "qs.stock.commitment",
        string="Commitment",
        required=True,
        index=True,
        ondelete="cascade",
    )
    company_id = fields.Many2one(
        related="commitment_id.company_id", store=True, index=True, precompute=True
    )
    product_id = fields.Many2one(
        "product.product",
        string="Product",
        required=True,
        index=True,
        check_company=True,
        domain="[('is_storable', '=', True)]",
    )
    lot_id = fields.Many2one(
        "stock.lot",
        string="Lot",
        index=True,
        check_company=True,
        domain="[('product_id', '=', product_id)]",
        help="Without a lot, the line commits a quantity of the product.",
    )
    location_id = fields.Many2one(
        "stock.location",
        string="Location",
        required=True,
        check_company=True,
        domain="[('usage', '=', 'internal')]",
        help="Stock location the quantity is reserved from.",
    )
    quantity = fields.Float(digits="Product Unit", required=True)
    uom_id = fields.Many2one(
        "uom.uom",
        string="Unit",
        required=True,
        compute="_compute_uom_id",
        store=True,
        readonly=False,
        precompute=True,
    )
    reservation_id = fields.Many2one(
        "stock.reservation",
        string="Reservation",
        readonly=True,
        copy=False,
        check_company=True,
        index="btree_not_null",
        ondelete="set null",
    )
    handover_move_id = fields.Many2one(
        "stock.move",
        string="Handover Move",
        readonly=True,
        copy=False,
        check_company=True,
        index="btree_not_null",
        ondelete="set null",
        help="Stock move that took the commitment over.",
    )
    state = fields.Selection(
        COMMITMENT_STATES, required=True, readonly=True, copy=False, default="draft"
    )
    reserved_quantity = fields.Float(
        string="Reserved",
        digits="Product Unit",
        compute="_compute_reserved_quantity",
        help="Quantity the reservation of a committed line holds now, in the line's "
        "unit: below the committed quantity when Odoo freed part of it.",
    )

    @api.depends("product_id")
    def _compute_uom_id(self):
        for line in self:
            line.uom_id = line.product_id.uom_id

    @api.depends("state", "reservation_id.quantity")
    def _compute_reserved_quantity(self):
        for line in self:
            # The reservation's unit is the line's (_prepare_reservation_vals).
            line.reserved_quantity = (
                line.reservation_id.quantity if line.state == "committed" else 0.0
            )

    @api.constrains("quantity")
    def _check_quantity(self):
        for line in self:
            if line.quantity <= 0:
                raise ValidationError(
                    _("The committed quantity of %(product)s must be positive.",
                      product=line.product_id.display_name)
                )

    @api.constrains("lot_id", "product_id")
    def _check_lot_product(self):
        for line in self:
            if line.lot_id and line.lot_id.product_id != line.product_id:
                raise ValidationError(
                    _(
                        "Lot %(lot)s belongs to %(lot_product)s, not to %(product)s.",
                        lot=line.lot_id.name,
                        lot_product=line.lot_id.product_id.display_name,
                        product=line.product_id.display_name,
                    )
                )

    @api.constrains("product_id")
    def _check_product_storable(self):
        for line in self:
            if not line.product_id.is_storable:
                raise ValidationError(
                    _(
                        "%(product)s is not tracked in stock: it cannot be committed.",
                        product=line.product_id.display_name,
                    )
                )

    @api.constrains("location_id")
    def _check_location_internal(self):
        for line in self:
            if line.location_id.usage != "internal":
                raise ValidationError(
                    _(
                        "%(location)s is not an internal stock location: stock is "
                        "committed from an internal location only.",
                        location=line.location_id.display_name,
                    )
                )

    @api.model
    def default_get(self, fields):
        defaults = super().default_get(fields)
        return reset_workflow_defaults(
            self, defaults, (_SYSTEM_FIELDS | {"state"}) & set(fields)
        )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("state", "draft") != "draft":
                raise UserError(_("A stock commitment line is created in draft."))
            self._check_system_fields(vals)
        commitments = self.env["qs.stock.commitment"].browse(
            {vals["commitment_id"] for vals in vals_list if vals.get("commitment_id")}
        )
        commitments._check_lines_editable()
        return super().create(vals_list)

    def write(self, vals):
        check_commitment_write_rights(self, vals)
        self._check_system_fields(vals)
        if _LOCKED_FIELDS.intersection(vals):
            self.commitment_id._check_lines_editable()
            if vals.get("commitment_id"):
                self.env["qs.stock.commitment"].browse(
                    vals["commitment_id"]
                )._check_lines_editable()
        if "state" in vals:
            changing = self.filtered(lambda line: line.state != vals["state"])
            changing._check_follows_header(vals["state"])
            check_commitment_state_change(changing, vals["state"])
            if vals["state"] == "handed_over" and "handover_move_id" not in vals:
                missing = changing.filtered(lambda line: not line.handover_move_id)
            elif vals["state"] == "handed_over" and not vals["handover_move_id"]:
                missing = changing
            else:
                missing = self.browse()
            if missing:
                raise UserError(
                    _(
                        "A line of %(name)s is handed over only with the stock move "
                        "that took it over.",
                        name=missing[0].commitment_id.name,
                    )
                )
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_only_draft(self):
        self.commitment_id._check_lines_editable()

    @api.model
    def _check_system_fields(self, vals):
        # Filled by the reservation and the handover (next tasks), in sudo.
        if not self.env.su and _SYSTEM_FIELDS.intersection(vals):
            raise AccessError(
                _(
                    "The reservation and the handover move of a commitment line "
                    "are set by the system only."
                )
            )

    def _qs_split_off(self, quantity):
        """Split ``quantity`` (in the line's unit) off this committed line, as
        the superuser only: the new line carries it, committed like this one
        (without a reservation of its own), on the same product, lot and
        location; this line keeps the rest. The caller hands the new line over
        and reserves the rest again."""
        self.ensure_one()
        if not self.env.su:
            raise AccessError(_("A commitment line is split by its handover only."))
        lines = self.with_context(**{HANDOVER_SPLIT_KEY: True})
        part = lines.create(
            {
                "commitment_id": self.commitment_id.id,
                "product_id": self.product_id.id,
                "lot_id": self.lot_id.id,
                "location_id": self.location_id.id,
                "quantity": quantity,
                "uom_id": self.uom_id.id,
            }
        )
        # Created in draft (create's rule), then committed like its line: a
        # line is handed over from committed only.
        part.write({"state": "committed"})
        lines.write({"quantity": self.quantity - quantity})
        return part.with_env(self.env)

    def _prepare_reservation_vals(self):
        self.ensure_one()
        # No date_validity: the OCA cron would release the reservation; a
        # commitment is released only by hand.
        return {
            "product_id": self.product_id.id,
            "product_uom_qty": self.quantity,
            "uom_id": self.uom_id.id,
            "location_id": self.location_id.id,
            "restrict_lot_id": self.lot_id.id,
            "company_id": self.company_id.id,
            # Explicit: the OCA default takes a delivery type of the
            # current company, maybe not the line's.
            "picking_type_id": self.location_id.warehouse_id.out_type_id.id,
            "origin": self.commitment_id.name,
        }

    def _qs_notify_freed_reservation(self, reason=None):
        """Odoo freed part of the reservation of these committed lines (a
        forced validation or an inventory count elsewhere), or another module
        did for `reason`: each commitment still short of stock posts what it
        holds now and asks its author, once while the activity is open, to
        look at it. The commitment stays committed: releasing it is the
        author's decision."""
        short = self.filtered(
            lambda line: line.state == "committed"
            and line.uom_id.compare(line.reserved_quantity, line.quantity) < 0
        )
        if not short:
            return
        activity_type = self.env.ref(
            "qs_stock_reservation.mail_activity_type_commitment_shortage"
        )
        # sudo: whoever validates the other operation may only read the
        # commitment; the notice is the system's, not theirs.
        commitments = short.commitment_id.sudo()
        open_alerts = self.env["mail.activity"].sudo().search(
            [
                ("res_model", "=", "qs.stock.commitment"),
                ("res_id", "in", commitments.ids),
                ("activity_type_id", "=", activity_type.id),
            ]
        )
        alerted = set(open_alerts.mapped("res_id"))
        if reason:
            intro = _(
                "Part of the stock reserved by this commitment was freed: %(reason)s",
                reason=reason,
            )
        else:
            intro = _(
                "Odoo freed part of the stock reserved by this commitment, "
                "which the stock no longer covers:"
            )
        for commitment in commitments:
            details = [
                _(
                    "%(product)s, lot %(lot)s: %(reserved)s %(uom)s reserved of "
                    "%(committed)s %(uom)s committed.",
                    product=line.product_id.display_name,
                    lot=line.lot_id.name or _("any"),
                    reserved=line.reserved_quantity,
                    committed=line.quantity,
                    uom=line.uom_id.name,
                )
                for line in short.filtered(lambda line: line.commitment_id == commitment)
            ]
            commitment.message_post(
                body=Markup("<p>%s</p><ul>%s</ul>")
                % (
                    intro,
                    Markup().join(Markup("<li>%s</li>") % detail for detail in details),
                )
            )
            if commitment.id not in alerted:
                commitment.activity_schedule(
                    "qs_stock_reservation.mail_activity_type_commitment_shortage",
                    summary=_("Short of stock"),
                    note=_(
                        "Part of the stock reserved by this commitment was freed: "
                        "release it and commit again, or keep what it still holds."
                    ),
                    user_id=commitment.user_id.id,
                )

    def _check_follows_header(self, new_state):
        # A line follows its commitment, except the handover of one line
        # (superuser only): the commitment is handed over once all its lines are.
        if new_state == "handed_over" and self.env.su:
            return
        for line in self:
            if new_state != line.commitment_id.state:
                raise UserError(
                    _(
                        "A line of %(name)s follows the state of its commitment.",
                        name=line.commitment_id.name,
                    )
                )
