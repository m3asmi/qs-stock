# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.misc import clean_context

from ..models.stock_lot import OPERATION_KEY, cursor_marker, hold_elevated

PURPOSES = [
    ("quarantine", "Quarantine"),
    ("sample", "Sample"),
    ("destructive_analysis", "Destructive Analysis"),
    ("supplier_return", "Return to Supplier"),
    ("destruction", "Destruction"),
]
# Purpose: location type its destination must have (None: any but a view).
_DESTINATION_USAGE = {
    "quarantine": "internal",
    "sample": None,
    "destructive_analysis": None,
    "supplier_return": "supplier",
    "destruction": "inventory",
}


class QsStockLotHoldOperation(models.TransientModel):
    _name = "qs.stock.lot.hold.operation"
    _description = "Lot Hold Operation"

    lot_id = fields.Many2one("stock.lot", string="Lot", required=True)
    product_id = fields.Many2one(related="lot_id.product_id")
    uom_id = fields.Many2one(related="lot_id.product_id.uom_id")
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company
    )
    purpose = fields.Selection(PURPOSES, required=True, default="quarantine")
    quantity = fields.Float(digits="Product Unit", required=True)
    location_id = fields.Many2one(
        "stock.location",
        string="Source Location",
        required=True,
        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id)]",
    )
    location_dest_id = fields.Many2one(
        "stock.location",
        string="Destination Location",
        required=True,
        compute="_compute_location_dest_id",
        store=True,
        readonly=False,
        precompute=True,
        domain="[('usage', '!=', 'view')]",
    )

    @api.depends("purpose", "company_id")
    def _compute_location_dest_id(self):
        for wizard in self:
            if wizard.purpose == "destruction":
                wizard.location_dest_id = wizard.company_id.scrap_location_id
            elif wizard.purpose == "supplier_return":
                wizard.location_dest_id = self.env.ref("stock.stock_location_suppliers")
            else:
                wizard.location_dest_id = wizard.location_dest_id

    def action_confirm(self):
        self.ensure_one()
        self._check_operation()
        # The wizard's default_* keys must not reach the move it creates.
        move_vals = self._prepare_move_vals()
        line_vals = move_vals.pop("move_line_ids")
        move = (
            # A dict replaces the context: `**` would keep the keys clean_context removes.
            # pylint: disable-next=context-overridden
            self._qs_move_model()
            .with_context(clean_context(self.env.context))
            .create(move_vals)
        )
        # Only this move's lines are exempt from the guard: moves that a push
        # rule chains to it, and their reservations, stay guarded.
        exempt = (self.env.cr.cache.get(OPERATION_KEY) or frozenset()) | {move.id}
        with cursor_marker(self.env, OPERATION_KEY, exempt):
            move.write({"move_line_ids": line_vals})
            move._action_done()
        # Posted as the user; in sudo when the move is (no write right on the lot).
        self.lot_id.sudo(move.env.su).message_post(
            body=_(
                "%(purpose)s: %(quantity)s %(uom)s from %(source)s to %(destination)s.",
                purpose=dict(self._fields["purpose"]._description_selection(self.env))[
                    self.purpose
                ],
                quantity=self.quantity,
                uom=self.uom_id.name,
                source=self.location_id.display_name,
                destination=self.location_dest_id.display_name,
            )
        )
        return {"type": "ir.actions.act_window_close"}

    def _check_operation(self):
        user = self.env.user
        if not self.env.su and not user.has_group("qs_lot_hold.group_lot_hold"):
            raise AccessError(_("You are not allowed to run a lot hold operation."))
        # Whatever the purpose: out of internal stock (customer, supplier,
        # inventory, production, transit) only with the release right.
        if (
            self.location_dest_id.usage != "internal"
            and not self.env.su
            and not user.has_group("qs_lot_hold.group_lot_release")
        ):
            raise AccessError(
                _("Sending a held lot out of internal stock needs the lot release right.")
            )
        if self.location_id.usage != "internal":
            raise UserError(_("A lot hold operation starts from an internal location."))
        usage = _DESTINATION_USAGE[self.purpose]
        dest = self.location_dest_id
        if dest.usage == "view" or (usage and dest.usage != usage) or dest == self.location_id:
            raise UserError(
                _(
                    "%(destination)s is not a valid destination for this operation.",
                    destination=dest.display_name,
                )
            )
        if self.uom_id.compare(self.quantity, 0) <= 0:
            raise UserError(_("The quantity of a lot hold operation must be positive."))
        available = sum(
            quant.quantity - quant.reserved_quantity for quant in self._qs_source_quants()
        )
        if self.uom_id.compare(self.quantity, available) > 0:
            raise UserError(
                _(
                    "Only %(available)s %(uom)s of lot %(lot)s are available in %(location)s.",
                    available=available,
                    uom=self.uom_id.name,
                    lot=self.lot_id.display_name,
                    location=self.location_id.display_name,
                )
            )

    def _qs_move_model(self):
        """stock.move with the rights the operation needs, after _check_operation.

        A quality user (Lot hold without inventory rights) moves only a held lot
        (pending, blocked, or held by another module), in a company they work
        in, between locations and of a lot they read: then the move is created
        and done in sudo (hold_elevated).
        A user with inventory rights keeps theirs."""
        moves = self.env["stock.move"]
        elevated = hold_elevated(moves, "read")
        if not elevated.env.su or self.env.su:
            return elevated
        # Held as the guard sees it (another module may hold a lot otherwise,
        # through _qs_hold_guarded): a line of the lot from the source is refused.
        probe = self.env["stock.move.line"].new(
            {
                "product_id": self.product_id.id,
                "lot_id": self.lot_id.id,
                "location_id": self.location_id.id,
                "location_dest_id": self.location_dest_id.id,
            }
        )
        if not probe._qs_hold_guarded():
            raise AccessError(
                _(
                    "Without inventory rights, the dedicated operation moves a pending "
                    "or blocked lot only."
                )
            )
        if self.company_id not in self.env.companies:
            raise AccessError(_("You are not allowed to run a lot hold operation."))
        (self.location_id | self.location_dest_id).check_access("read")
        self.lot_id.check_access("read")
        return elevated

    def _prepare_move_vals(self):
        values = {
            "product_id": self.product_id.id,
            "uom_id": self.uom_id.id,
            "product_uom_qty": self.quantity,
            "company_id": self.company_id.id,
            "state": "confirmed",
            "location_id": self.location_id.id,
            "location_dest_id": self.location_dest_id.id,
            "origin": self.lot_id.name,
            "is_scrap": self.purpose == "destruction",
            "picked": True,
            "move_line_ids": self._prepare_line_vals(),
        }
        return values

    def _qs_source_quants(self):
        """Free quants of the lot in the source location, in a package or not,
        owned by a third party or not: the company's unpacked stock first, then
        the oldest."""
        quants = self.env["stock.quant"].search(
            [
                ("product_id", "=", self.product_id.id),
                ("lot_id", "=", self.lot_id.id),
                ("location_id", "=", self.location_id.id),
            ]
        )
        return quants.filtered(
            lambda q: self.uom_id.compare(q.quantity - q.reserved_quantity, 0) > 0
        ).sorted(lambda q: (bool(q.package_id or q.owner_id), q.in_date, q.id))

    def _prepare_line_vals(self):
        """One line per quant taken, with its package and owner: the owner
        stays the owner at the destination; the package goes along when the
        line takes all its content, otherwise the quantity leaves it."""
        lines = []
        remaining = self.quantity
        for quant in self._qs_source_quants():
            if self.uom_id.compare(remaining, 0) <= 0:
                break
            taken = min(remaining, quant.quantity - quant.reserved_quantity)
            remaining -= taken
            package = quant.package_id
            content = package.quant_ids.filtered(lambda q: not q.uom_id.is_zero(q.quantity))
            whole_package = (
                package
                and not package.child_package_ids
                and content == quant
                and self.uom_id.compare(taken, quant.quantity) == 0
            )
            lines.append(
                Command.create(
                    {
                        "product_id": self.product_id.id,
                        "uom_id": self.uom_id.id,
                        "quantity": taken,
                        "location_id": self.location_id.id,
                        "location_dest_id": self.location_dest_id.id,
                        "company_id": self.company_id.id,
                        "lot_id": self.lot_id.id,
                        "package_id": package.id,
                        "result_package_id": package.id if whole_package else False,
                        "owner_id": quant.owner_id.id,
                        "picked": True,
                    }
                )
            )
        return lines
