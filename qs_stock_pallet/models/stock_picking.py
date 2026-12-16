# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def action_qs_palletize(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "qs_stock_pallet.qs_stock_palletize_action"
        )
        action["context"] = {"default_picking_id": self.id}
        return action

    def _qs_pallet_packing_lists(self):
        """One packing list per pallet of the transfer.

        Each: the pallet, its packages (lines and weight of each), what is directly on the
        pallet, and the pallet's total weight. A weight measured on the package
        (`shipping_weight`) wins over the weight computed from the products.

        A done transfer lists each line in the package and on the pallet that held it at
        validation (the package history of its lines, as the native delivery slip), not in
        its current ones.
        """
        self.ensure_one()
        packed = self._qs_packed_lines()
        # A later history no longer lists a done transfer: the latest one of each package
        # is the one of this transfer's validation.
        histories = {
            history.package_id.id: history for history in self.package_history_ids.sorted("id")
        }
        by_pallet = {}
        for line, package in packed.items():
            if line.state == "done" and line.package_history_id:
                pallet = self._qs_history_top_pallet(line.package_history_id, histories)
            else:
                pallet = package._qs_top_pallet()
            if pallet:
                by_pallet.setdefault(pallet, self.env["stock.move.line"])
                by_pallet[pallet] |= line
        packing_lists = []
        for pallet in sorted(by_pallet, key=lambda p: p.name):
            pallet_lines = by_pallet[pallet]
            loose_lines = pallet_lines.filtered(lambda ml, p=pallet: packed[ml] == p)
            packages = []
            cartons = self.env["stock.package"].union(
                packed[ml] for ml in pallet_lines - loose_lines
            )
            for package in cartons.sorted("name"):
                package_lines = pallet_lines.filtered(lambda ml, p=package: packed[ml] == p)
                weight = package.shipping_weight or (
                    package.package_type_id.base_weight + self._qs_lines_weight(package_lines)
                )
                packages.append({"package": package, "lines": package_lines, "weight": weight})
            total = pallet.shipping_weight or (
                pallet.package_type_id.base_weight
                + sum(p["weight"] for p in packages)
                + self._qs_lines_weight(loose_lines)
            )
            packing_lists.append(
                {
                    "pallet": pallet,
                    "packages": packages,
                    "loose_lines": loose_lines,
                    "weight": total,
                }
            )
        return packing_lists

    def _qs_packed_lines(self):
        """{move line: its package} for the packed lines of the transfer, cancelled ones left
        out. A done line's package is the one its package history recorded at validation:
        its result package may be changed or cleared afterwards, not its history."""
        packed = {}
        for line in self.move_line_ids.filtered(lambda ml: ml.state != "cancel"):
            if line.state == "done" and line.package_history_id:
                packed[line] = line.package_history_id.package_id
            elif line.result_package_id:
                packed[line] = line.result_package_id
        return packed

    def _qs_history_top_pallet(self, history, histories):
        """Outermost pallet holding the package of `history` (itself included) when the
        transfer was validated: its destination containers then, through `histories` (this
        transfer's package histories by package id). An empty recordset when none."""
        pallet = self.env["stock.package"]
        seen = set()
        while history and history.id not in seen:
            seen.add(history.id)
            if history.package_id.qs_is_pallet:
                pallet = history.package_id
            history = histories.get(history.parent_dest_id.id)
        return pallet

    def _qs_lines_weight(self, move_lines):
        return sum(ml.quantity_product_uom * ml.product_id.weight for ml in move_lines)
