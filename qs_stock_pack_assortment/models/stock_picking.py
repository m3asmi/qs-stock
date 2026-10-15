# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models
from odoo.exceptions import UserError

from .stock_package import format_quantity


def full_count(available, per_carton, uom):
    """Number of full cartons `available` makes at `per_carton` each, in `uom`'s precision."""
    count = int(available // per_carton)
    # A float division can fall one short (0.6 // 0.2 == 2.0): add back what still fits.
    while uom.compare((count + 1) * per_carton, available) <= 0:
        count += 1
    return count


def take(queue, quantity, carton, uom):
    """Move `quantity` from the head of `queue` ([move line, quantity left], in order) into
    `carton` ({move line: quantity}): a line that runs out hands over to the next one."""
    while queue and uom.compare(quantity, 0.0) > 0:
        entry = queue[0]
        taken = min(entry[1], quantity)
        carton[entry[0]] = carton.get(entry[0], 0.0) + taken
        entry[1] -= taken
        quantity -= taken
        if uom.compare(entry[1], 0.0) <= 0:
            queue.pop(0)


class StockPicking(models.Model):
    _inherit = "stock.picking"

    qs_carton_count = fields.Integer(string="Cartons", compute="_compute_qs_carton_info")
    qs_carton_warning = fields.Char(
        string="Carton Warning", compute="_compute_qs_carton_info"
    )

    def _compute_qs_carton_info(self):
        for picking in self:
            cartons = picking._qs_packing_list()["cartons"]
            picking.qs_carton_count = len(cartons)
            incomplete = [entry["carton"].name for entry in cartons if not entry["complete"]]
            picking.qs_carton_warning = (
                self.env._(
                    "Incomplete assortment cartons: %(cartons)s.", cartons=", ".join(incomplete)
                )
                if incomplete
                else False
            )

    def action_qs_pack_assortment(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "qs_stock_pack_assortment.qs_stock_assortment_pack_action"
        )
        action["context"] = {"default_picking_id": self.id}
        return action

    def action_qs_view_cartons(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "qs_stock_pack_assortment.action_carton_list"
        )
        action["domain"] = [("id", "in", [carton.id for carton in self._qs_carton_lines()])]
        action["context"] = {}
        return action

    # Cartons of the transfer, shared by the carton list, the label and the packing list

    def _qs_carton_lines(self):
        """{carton: its lines on the transfer}, cartons by id (their numbering order). A done
        line counts in the package of its history, the one it had at validation, as the
        native delivery slip; an open line in its destination package."""
        self.ensure_one()
        by_carton = {}
        for line in self.move_line_ids.filtered(lambda ml: ml.state != "cancel"):
            if line.state == "done" and line.package_history_id:
                package = line.package_history_id.package_id
            else:
                package = line.result_package_id
            if package.qs_assortment_id:
                by_carton[package] = by_carton.get(package, self.env["stock.move.line"]) | line
        return dict(sorted(by_carton.items(), key=lambda item: item[0].id))

    def _qs_packing_list(self):
        """The cartons of the transfer numbered n of total, each with its content per variant,
        lots, weights and dimensions (stock.package._qs_carton_entry), and their totals."""
        self.ensure_one()
        carton_lines = self._qs_carton_lines()
        cartons = [
            carton._qs_carton_entry(lines, number, len(carton_lines))
            for number, (carton, lines) in enumerate(carton_lines.items(), 1)
        ]
        quantity = sum(entry["quantity"] for entry in cartons)
        return {
            "cartons": cartons,
            "carton_count": len(cartons),
            "quantity": quantity,
            "quantity_text": format_quantity(quantity),
            "net_weight": sum(entry["net_weight"] for entry in cartons),
            "gross_weight": sum(entry["gross_weight"] for entry in cartons),
        }

    # Putting a transfer in assortment cartons

    def _qs_pack_assortment(self, assortment):
        """Form the cartons of `assortment` on the transfer and return them.

        Per group of values of the attributes the lines leave out: as many full cartons as the
        rarest variant allows, one native package each, then one incomplete carton for the
        rest. The cartons of a previous run that are not exactly one assortment are reopened
        first and their packages reused, so that a second run doubles nothing.
        """
        self.ensure_one()
        self._qs_check_pack_assortment(assortment)
        reopened = self._qs_reopen_cartons(assortment)
        groups = self._qs_assortment_candidates(assortment)
        if not groups and not reopened and not any(
            carton.qs_assortment_id == assortment for carton in self._qs_carton_lines()
        ):
            raise UserError(
                self.env._(
                    "There is no unpacked quantity of %(product)s on this transfer.",
                    product=assortment.product_tmpl_id.display_name,
                )
            )
        carton_vals = {
            "package_type_id": assortment.package_type_id.id,
            "qs_assortment_id": assortment.id,
        }
        for group, lines_by_line in groups.items():
            plan = self._qs_carton_plan(assortment, lines_by_line)
            pool = reopened.pop(group, self.env["stock.package"])
            packages = pool[: len(plan)] | self.env["stock.package"].create(
                [dict(carton_vals) for _index in range(len(plan) - len(pool))]
            )
            reopened[group] = pool[len(plan) :]
            self._qs_put_in_cartons(plan, packages)
        # A reopened package left without content is no carton any more.
        self.env["stock.package"].union(reopened.values()).qs_assortment_id = False
        cartons = self.env["stock.package"].union(self._qs_carton_lines())
        return cartons.filtered(lambda carton: carton.qs_assortment_id == assortment)

    def _qs_check_pack_assortment(self, assortment):
        if self.state in ("draft", "done", "cancel"):
            raise UserError(
                self.env._("A draft, done or cancelled transfer cannot be put in cartons.")
            )
        if assortment.company_id != self.company_id:
            raise UserError(self.env._("Choose an assortment of the transfer's company."))
        if not assortment.line_ids:
            raise UserError(
                self.env._(
                    "The assortment %(assortment)s has no line.",
                    assortment=assortment.display_name,
                )
            )

    def _qs_reopen_cartons(self, assortment):
        """Unpack the cartons of `assortment` formed on the transfer that are not exactly one
        assortment (the rest of a previous run, or a carton changed since); {group: their
        packages}, reused by the run. A carton already in stock is never reopened, nor one
        holding a line the run would leave out (unpicked while another line is picked)."""
        picked_only = any(self._qs_open_lines().mapped("picked"))
        reopened = {}
        for entry in self._qs_packing_list()["cartons"]:
            carton = entry["carton"]
            if carton.qs_assortment_id != assortment or entry["complete"] or carton.quant_ids:
                continue
            if picked_only and not all(entry["lines"].mapped("picked")):
                continue
            group = self._qs_carton_group(assortment, entry["lines"][:1])
            reopened[group] = reopened.get(group, self.env["stock.package"]) | carton
            entry["lines"].result_package_id = False
        return reopened

    def _qs_open_lines(self):
        """The transfer's open lines with a quantity, those the native Put in Pack weighs."""
        return self.move_line_ids.filtered(
            lambda ml: ml.state not in ("done", "cancel")
            and ml.uom_id.compare(ml.quantity, 0.0) > 0
        )

    def _qs_carton_group(self, assortment, move_line):
        """The group of cartons a move line goes to: its default destination (one carton has
        one destination) and the values of the attributes the assortment's lines leave out."""
        return (
            move_line._get_default_dest_location(),
            assortment._qs_split_key(move_line.product_id)[1],
        )

    def _qs_assortment_candidates(self, assortment):
        """{group: {assortment line: move lines}}: the unpacked quantities of the transfer's
        open lines of the assortment's variants. Once any open line of the transfer is picked,
        only the picked ones count, as the native Put in Pack does."""
        lines = self._qs_open_lines()
        if any(lines.mapped("picked")):
            lines = lines.filtered("picked")
        lines = lines.filtered(
            lambda ml: ml.product_id.product_tmpl_id == assortment.product_tmpl_id
            and not ml.result_package_id
        )
        keys = {product: assortment._qs_split_key(product)[0] for product in lines.product_id}
        groups = {}
        for move_line in lines.sorted("id"):
            line = keys[move_line.product_id]
            if not line:
                continue
            group = self._qs_carton_group(assortment, move_line)
            by_line = groups.setdefault(group, {})
            by_line[line] = by_line.get(line, self.env["stock.move.line"]) | move_line
        return groups

    def _qs_carton_plan(self, assortment, lines_by_line):
        """The cartons of one group, full ones first, then the rest; each a {move line:
        quantity in the product unit}. A variant's lines are taken in their order on the
        transfer (the reservation order), a carton going on with the next lot when one runs
        out."""
        uom = assortment.product_tmpl_id.uom_id
        queues = {
            line: [[move_line, move_line.quantity_product_uom] for move_line in move_lines]
            for line, move_lines in lines_by_line.items()
        }
        full = min(
            full_count(sum(entry[1] for entry in queues.get(line, [])), line.quantity, uom)
            for line in assortment.line_ids
        )
        plan = []
        for _index in range(full):
            carton = {}
            for line in assortment.line_ids:
                take(queues[line], line.quantity, carton, uom)
            plan.append(carton)
        rest = {}
        for queue in queues.values():
            for move_line, quantity in queue:
                if uom.compare(quantity, 0.0) > 0:
                    rest[move_line] = rest.get(move_line, 0.0) + quantity
        if rest:
            plan.append(rest)
        return plan

    def _qs_put_in_cartons(self, plan, packages):
        """Native packing of the plan: a move line keeps its first part and is copied for the
        next ones (the native split, its picked state kept), each part in its carton."""
        parts = {}
        for carton, package in zip(plan, packages, strict=True):
            for move_line, quantity in carton.items():
                parts.setdefault(move_line, []).append((package, quantity))
        vals_list = []
        for move_line, line_parts in parts.items():
            if len(line_parts) == 1:
                move_line.result_package_id = line_parts[0][0]
                continue
            product_uom = move_line.product_id.uom_id
            if move_line.uom_id != product_uom:
                # A part converted to another unit is rounded when stored: stock would be lost.
                raise UserError(
                    self.env._(
                        "A line of %(product)s is in %(unit)s: set it in %(product_unit)s, the "
                        "product's unit, before putting it in cartons.",
                        product=move_line.product_id.display_name,
                        unit=move_line.uom_id.name,
                        product_unit=product_uom.name,
                    )
                )
            quantities = self._qs_line_quantities(move_line, [qty for _pkg, qty in line_parts])
            move_line.write(
                {"quantity": quantities[0], "result_package_id": line_parts[0][0].id}
            )
            for (package, _qty), quantity in zip(line_parts[1:], quantities[1:], strict=True):
                vals_list += move_line.copy_data(
                    {
                        "quantity": quantity,
                        "result_package_id": package.id,
                        "picked": move_line.picked,
                    }
                )
        new_lines = self.env["stock.move.line"].create(vals_list)
        packed = self.env["stock.move.line"].concat(parts) | new_lines
        for package in packages:
            carton_lines = packed.filtered(lambda ml, p=package: ml.result_package_id == p)
            if carton_lines:
                carton_lines.location_dest_id = self._qs_carton_destination(package, carton_lines)
        # A move whose reservation is bypassed (a receipt) is not recomputed by the copies.
        packed.move_id._recompute_state()

    def _qs_carton_destination(self, package, carton_lines):
        """One destination for the whole carton: the lines' default one through the putaway
        strategy with the carton, as the native _put_in_pack does, evaluated for each variant
        of the carton; when the variants' rules disagree, one package cannot go to two bins and
        the default destination stays."""
        default = carton_lines[:1]._get_default_dest_location()
        destinations = {
            default._get_putaway_strategy(
                product,
                quantity=sum(
                    carton_lines.filtered(lambda ml, p=product: ml.product_id == p).mapped(
                        "quantity_product_uom"
                    )
                ),
                package=package,
            )
            for product in carton_lines.product_id
        }
        return destinations.pop() if len(destinations) == 1 else default

    def _qs_line_quantities(self, move_line, quantities):
        """`quantities` (the line's unit, which is the product's), the last one being what is
        left of the line, so that the parts add up to it exactly."""
        return quantities[:-1] + [move_line.quantity - sum(quantities[:-1])]
