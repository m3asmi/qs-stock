# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import UserError


class QsStockPalletize(models.TransientModel):
    _name = "qs.stock.palletize"
    _description = "Palletize a Transfer"

    picking_id = fields.Many2one("stock.picking", string="Transfer", required=True)
    company_id = fields.Many2one(related="picking_id.company_id")
    package_type_id = fields.Many2one(
        "stock.package.type",
        string="Pallet Type",
        required=True,
        domain="[('qs_is_pallet', '=', True), ('company_id', 'in', [company_id, False])]",
    )
    mode = fields.Selection(
        [("package", "Packages per pallet"), ("quantity", "Product quantity per pallet")],
        required=True,
        default="package",
        help="Packages: the selected packages go onto pallets, so many per pallet. "
        "Quantity: the selected unpacked quantities go onto pallets, as much per pallet as "
        "the unit of measure linked to the pallet type holds.",
    )
    packages_per_pallet = fields.Integer(
        string="Packages per Pallet",
        compute="_compute_packages_per_pallet",
        store=True,
        readonly=False,
    )
    package_ids = fields.Many2many(
        "stock.package",
        string="Packages",
        compute="_compute_candidates",
        store=True,
        readonly=False,
    )
    move_line_ids = fields.Many2many(
        "stock.move.line",
        string="Unpacked Quantities",
        compute="_compute_candidates",
        store=True,
        readonly=False,
    )
    sscc_warning = fields.Char(string="SSCC Warning", compute="_compute_sscc_warning")

    @api.depends("package_type_id")
    def _compute_packages_per_pallet(self):
        for wizard in self:
            wizard.packages_per_pallet = wizard.package_type_id.qs_packages_per_pallet

    @api.depends("picking_id")
    def _compute_candidates(self):
        for wizard in self:
            lines = wizard.picking_id.move_line_ids.filtered(
                lambda ml: ml.state not in ("done", "cancel")
                and ml.uom_id.compare(ml.quantity, 0.0) > 0
            )
            packages = self.env["stock.package"]
            for package in lines.result_package_id:
                outermost = package.outermost_package_id
                if not outermost._qs_top_pallet():
                    packages |= outermost
            wizard.package_ids = packages.sorted("name")
            wizard.move_line_ids = lines.filtered(lambda ml: not ml.result_package_id)

    @api.depends("package_type_id", "company_id")
    def _compute_sscc_warning(self):
        for wizard in self:
            company = wizard.package_type_id.company_id or wizard.company_id
            wizard.sscc_warning = False
            if wizard.package_type_id and not company.qs_gs1_company_prefix:
                wizard.sscc_warning = self.env._(
                    "%(company)s has no GS1 company prefix: the pallets will keep the native "
                    "package name instead of an SSCC.",
                    company=company.name,
                )

    def action_palletize(self):
        self.ensure_one()
        if self.picking_id.state in ("done", "cancel"):
            raise UserError(self.env._("A done or cancelled transfer cannot be palletized."))
        pallet_type = self.package_type_id
        if not pallet_type.qs_is_pallet or pallet_type.company_id not in (
            self.env["res.company"],
            self.picking_id.company_id,
        ):
            raise UserError(
                self.env._("Choose a pallet type of the transfer's company, or a shared one.")
            )
        wizard = self.with_company(self.picking_id.company_id)
        if self.mode == "package":
            pallets = wizard._palletize_packages()
        else:
            pallets = wizard._palletize_quantities()
        action = self.env["ir.actions.actions"]._for_xml_id("stock.action_package_view")
        action["domain"] = [("id", "in", pallets.ids)]
        action["context"] = {}
        return action

    def _palletize_packages(self):
        """Packages onto pallets, so many per pallet, the last one partial (native nesting)."""
        if self.packages_per_pallet <= 0:
            raise UserError(self.env._("Set the number of packages per pallet."))
        packages = self.package_ids.sorted("name")
        if not packages:
            raise UserError(self.env._("There is no package to palletize."))
        # The pallet a package goes on is the package's own: one also planned in another
        # open transfer would change pallet there too.
        if packages.filtered(lambda p: p.picking_ids != self.picking_id):
            raise UserError(
                self.env._(
                    "Only packages of this transfer, and of no other open transfer, can be "
                    "palletized."
                )
            )
        pallets = self.env["stock.package"]
        size = self.packages_per_pallet
        for start in range(0, len(packages), size):
            pallet = self.env["stock.package"].create({"package_type_id": self.package_type_id.id})
            packages[start : start + size].action_put_in_pack(package_id=pallet.id)
            pallets |= pallet
        return pallets

    def _palletize_quantities(self):
        """Unpacked quantities onto pallets by the pallet type's capacity (native split)."""
        lines = self.move_line_ids.filtered(
            lambda ml: ml.picking_id == self.picking_id
            and not ml.result_package_id
            and ml.state not in ("done", "cancel")
        )
        if not lines:
            raise UserError(self.env._("There is no unpacked quantity to palletize."))
        capacities = {}
        for product in lines.product_id:
            capacity = self.package_type_id._qs_pallet_capacity(product, product.uom_id)
            if capacity <= 0:
                raise UserError(
                    self.env._(
                        "The pallet type %(type)s has no capacity for %(product)s: link a unit "
                        "of measure (packaging) to the pallet type.",
                        type=self.package_type_id.name,
                        product=product.display_name,
                    )
                )
            capacities[product] = capacity
        pallets = self.env["stock.package"]
        # A pallet is filled across the lines of its product before the next one is started
        # (native split of a line onto a package); the last pallet of a product is partial.
        for product, capacity in capacities.items():
            pallet, room = self.env["stock.package"], 0.0
            for line in lines.filtered(lambda ml, p=product: ml.product_id == p):
                while line:
                    room_line = self._qs_room_in_line_unit(room, line)
                    if line.uom_id.compare(room_line, 0.0) <= 0:
                        # Less room than one rounding step of the line's unit: next pallet.
                        room = capacity
                        room_line = self._qs_room_in_line_unit(room, line)
                        if line.uom_id.compare(room_line, 0.0) <= 0:
                            raise UserError(
                                self.env._(
                                    "A pallet of type %(type)s holds less than the smallest "
                                    "quantity of %(product)s in %(unit)s: enter the quantity "
                                    "in a smaller unit.",
                                    type=self.package_type_id.name,
                                    product=product.display_name,
                                    unit=line.uom_id.name,
                                )
                            )
                        pallet = self.env["stock.package"].create(
                            {"package_type_id": self.package_type_id.id}
                        )
                        pallets |= pallet
                    packed = line
                    line = line._split(min(line.quantity, room_line), pallet.id)
                    line = line or self.env["stock.move.line"]
                    # The room left drops by the larger of what the packed line stores in the
                    # product unit (rounded) and what it holds exactly: neither the stored nor
                    # the physical content of a pallet exceeds its capacity.
                    exact = packed.uom_id._compute_quantity(
                        packed.quantity, product.uom_id, round=False
                    )
                    room -= max(packed.quantity_product_uom, exact)
        return pallets

    def _qs_room_in_line_unit(self, room, line):
        """The room left on a pallet (product unit) in the line's unit, rounded down."""
        room_line = line.product_id.uom_id._compute_quantity(room, line.uom_id, round=False)
        return line.uom_id.round(room_line, rounding_method="DOWN")
