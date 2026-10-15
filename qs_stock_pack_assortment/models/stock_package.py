# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


def format_quantity(quantity):
    """A quantity as printed on a carton: 2 rather than 2.0, 0.3 rather than a float sum's
    0.30000000000000004."""
    return ("%.6f" % quantity).rstrip("0").rstrip(".")


class StockPackage(models.Model):
    _inherit = "stock.package"

    qs_assortment_id = fields.Many2one(
        "qs.stock.pack.assortment",
        string="Assortment",
        readonly=True,
        copy=False,
        index="btree_not_null",
        ondelete="restrict",
        help="Set on the cartons formed by an assortment.",
    )
    # What a carton holds, as its transfer packs it: the open transfer that packs it, else the
    # last done one (see _qs_carton_values). Read by the carton list and its export.
    qs_carton_picking_id = fields.Many2one(
        "stock.picking", string="Carton Transfer", compute="_compute_qs_carton_values"
    )
    qs_carton_number = fields.Integer(string="Carton No.", compute="_compute_qs_carton_values")
    qs_carton_total = fields.Integer(string="Cartons", compute="_compute_qs_carton_values")
    qs_carton_content = fields.Char(string="Content", compute="_compute_qs_carton_values")
    qs_carton_lots = fields.Char(string="Lots", compute="_compute_qs_carton_values")
    qs_carton_quantity = fields.Float(
        string="Pieces", digits="Product Unit", compute="_compute_qs_carton_values"
    )
    qs_carton_net_weight = fields.Float(
        string="Net Weight", digits="Stock Weight", compute="_compute_qs_carton_values"
    )
    qs_carton_gross_weight = fields.Float(
        string="Gross Weight", digits="Stock Weight", compute="_compute_qs_carton_values"
    )
    qs_carton_dimensions = fields.Char(string="Dimensions", compute="_compute_qs_carton_values")
    qs_carton_complete = fields.Boolean(
        string="Complete",
        compute="_compute_qs_carton_values",
        help="The carton holds exactly one assortment: each line's quantity, of one group.",
    )
    qs_weight_uom_name = fields.Char(
        string="Weight Unit", related="package_type_id.weight_uom_name"
    )

    @api.constrains("qs_assortment_id", "company_id")
    def _check_qs_assortment_company(self):
        """An assortment of one of the user's companies, and of the carton's company once its
        content gives it one (the native company of a package comes from its quants)."""
        for package in self.filtered("qs_assortment_id"):
            company = package.qs_assortment_id.company_id
            if company not in self.env.companies or (
                package.company_id and package.company_id != company
            ):
                raise ValidationError(
                    self.env._(
                        "The carton %(carton)s cannot take an assortment of another company.",
                        carton=package.display_name,
                    )
                )

    def _compute_qs_carton_values(self):
        entries = self._qs_carton_values()
        for package in self:
            entry = entries.get(package)
            if not entry:
                package.update(
                    {
                        "qs_carton_picking_id": False,
                        "qs_carton_number": 0,
                        "qs_carton_total": 0,
                        "qs_carton_content": False,
                        "qs_carton_lots": False,
                        "qs_carton_quantity": 0.0,
                        "qs_carton_net_weight": 0.0,
                        "qs_carton_gross_weight": 0.0,
                        "qs_carton_dimensions": False,
                        "qs_carton_complete": False,
                    }
                )
                continue
            rows = entry["rows"]
            package.update(
                {
                    "qs_carton_picking_id": entry["picking"],
                    "qs_carton_number": entry["number"],
                    "qs_carton_total": entry["total"],
                    "qs_carton_content": ", ".join(
                        "%s × %s" % (row["product"].display_name, row["quantity_text"])
                        for row in rows
                    ),
                    "qs_carton_lots": ", ".join(row["lots"] for row in rows if row["lots"]),
                    "qs_carton_quantity": entry["quantity"],
                    "qs_carton_net_weight": entry["net_weight"],
                    "qs_carton_gross_weight": entry["gross_weight"],
                    "qs_carton_dimensions": entry["dimensions"],
                    "qs_carton_complete": entry["complete"],
                }
            )

    def _qs_carton_values(self):
        """{carton: its packing list entry}, numbered in the transfer that packs it: an open one
        when there is one (the carton being prepared), else the last done one."""
        cartons = self.filtered("qs_assortment_id")
        if not cartons:
            return {}
        lines = self.env["stock.move.line"].search(
            [
                ("result_package_id", "in", cartons.ids),
                ("state", "!=", "cancel"),
                ("picking_id", "!=", False),
            ]
        )
        pickings = {}
        for line in lines.sorted(lambda ml: (ml.state != "done", ml.date, ml.id)):
            pickings[line.result_package_id] = line.picking_id
        entries = {}
        for picking in set(pickings.values()):
            for entry in picking._qs_packing_list()["cartons"]:
                if pickings.get(entry["carton"]) == picking:
                    entries[entry["carton"]] = entry
        return entries

    def _qs_carton_entry(self, lines, number, total):
        """The packing list entry of the carton: its content per variant (lots, quantity in the
        product unit) from `lines`, its net weight (product weights), its gross weight (net plus
        the carton type's weight), its dimensions."""
        self.ensure_one()
        assortment = self.qs_assortment_id
        quantities, lots = {}, {}
        for line in lines:
            product = line.product_id
            quantities[product] = quantities.get(product, 0.0) + line.quantity_product_uom
            lot_name = line.lot_id.name or line.lot_name
            if lot_name:
                lots.setdefault(product, set()).add(lot_name)
        rows = [
            {
                "product": product,
                "lots": ", ".join(sorted(lots.get(product, []))),
                "quantity": quantity,
                "quantity_text": format_quantity(quantity),
            }
            for product, quantity in sorted(
                quantities.items(), key=lambda item: assortment._qs_sort_key(item[0])
            )
        ]
        net_weight = sum(quantity * product.weight for product, quantity in quantities.items())
        quantity = sum(quantities.values())
        return {
            "carton": self,
            "picking": lines.picking_id[:1],
            "lines": lines,
            "number": number,
            "total": total,
            "assortment": assortment,
            "rows": rows,
            "quantity": quantity,
            "quantity_text": format_quantity(quantity),
            "net_weight": net_weight,
            "gross_weight": self.package_type_id.base_weight + net_weight,
            "dimensions": self._qs_dimensions(),
            "complete": assortment._qs_is_full(quantities),
        }

    def _qs_dimensions(self):
        """Length × width × height of the carton type, in its length unit; False when unset."""
        self.ensure_one()
        package_type = self.package_type_id
        sizes = (package_type.packaging_length, package_type.width, package_type.height)
        if not any(sizes):
            return False
        return "%s %s" % (
            " × ".join(format_quantity(size) for size in sizes),
            package_type.length_uom_name,
        )

    def _qs_carton_label_values(self):
        """What each carton label shows, cartons of self only, in order; a `biz-*` module
        extends it for its own layout."""
        entries = self._qs_carton_values()
        if not entries:
            raise UserError(self.env._("Only the cartons of an assortment have a carton label."))
        values = []
        for carton in self.filtered(lambda package: package in entries):
            entry = entries[carton]
            picking = entry["picking"]
            values.append(
                {
                    **entry,
                    "number_text": self.env._(
                        "Carton %(number)s of %(total)s",
                        number=entry["number"],
                        total=entry["total"],
                    ),
                    # The customer of the transfer, else the one the assortment is made for.
                    "partner": picking.partner_id or carton.qs_assortment_id.partner_id,
                    "order": picking.origin,
                }
            )
        return values
