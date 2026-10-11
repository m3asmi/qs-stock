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
        """
        self.ensure_one()
        lines = self.move_line_ids.filtered(
            lambda ml: ml.result_package_id and ml.state != "cancel"
        )
        by_pallet = {}
        for line in lines:
            pallet = line.result_package_id._qs_top_pallet()
            if pallet:
                by_pallet.setdefault(pallet, self.env["stock.move.line"])
                by_pallet[pallet] |= line
        packing_lists = []
        for pallet in sorted(by_pallet, key=lambda p: p.name):
            pallet_lines = by_pallet[pallet]
            loose_lines = pallet_lines.filtered(lambda ml, p=pallet: ml.result_package_id == p)
            packages = []
            for package in (pallet_lines - loose_lines).result_package_id.sorted("name"):
                package_lines = pallet_lines.filtered(
                    lambda ml, p=package: ml.result_package_id == p
                )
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

    def _qs_lines_weight(self, move_lines):
        return sum(ml.quantity_product_uom * ml.product_id.weight for ml in move_lines)
