# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import re

from odoo import api, fields, models
from odoo.tools.barcode import check_barcode_encoding
from odoo.tools.image import image_data_uri

# FNC1 of a GS1-128 symbol: first character, then separator after a variable-length element
# string that is not the last one (reportlab's Code128 encodes "\xf1" as FNC1).
GS1_FNC1 = "\xf1"
GS1_CSET82_LOT = re.compile(r"[A-Za-z0-9!\"%&'()*+,\-./:;<=>?_]{1,20}")


class StockPackage(models.Model):
    _inherit = "stock.package"

    qs_sscc_company_id = fields.Many2one(
        "res.company",
        string="SSCC Company",
        readonly=True,
        copy=False,
        index="btree_not_null",
        help="Company whose GS1 prefix and sequence gave this package its SSCC.",
    )
    qs_is_pallet = fields.Boolean(related="package_type_id.qs_is_pallet", string="Pallet")
    qs_sscc_warning = fields.Char(string="SSCC Warning", compute="_compute_qs_sscc_warning")

    _qs_sscc_company_uniq = models.Constraint(
        "unique(qs_sscc_company_id, name)",
        "An SSCC can only be used once per company.",
    )

    @api.depends("name", "package_type_id.qs_is_pallet")
    @api.depends_context("company")
    def _compute_qs_sscc_warning(self):
        for package in self:
            package.qs_sscc_warning = False
            if not package.qs_is_pallet or package.valid_sscc:
                continue
            company = package.package_type_id.company_id or self.env.company
            if not company.qs_gs1_company_prefix:
                package.qs_sscc_warning = self.env._(
                    "This pallet has no SSCC: %(company)s has no GS1 company prefix "
                    "(Inventory > Configuration > SSCC Settings).",
                    company=company.name,
                )
            else:
                package.qs_sscc_warning = self.env._(
                    "This pallet's name is not a valid SSCC."
                )

    @api.model_create_multi
    def create(self, vals_list):
        package_types = self.env["stock.package.type"].browse(
            [vals["package_type_id"] for vals in vals_list if vals.get("package_type_id")]
        )
        pallet_type_ids = set(package_types.filtered("qs_is_pallet").ids)
        for vals in vals_list:
            # The SSCC company is set by the server alone, as in write(): a value given by the
            # caller (or a context default) is replaced, and is empty unless an SSCC is set below.
            vals["qs_sscc_company_id"] = False
            if vals.get("package_type_id") not in pallet_type_ids:
                continue
            package_type = self.env["stock.package.type"].browse(vals["package_type_id"])
            company = package_type.company_id or self.env.company
            # An explicit name wins, as in the native create; an SSCC given so is unique too.
            name = vals.get("name") or vals.get("complete_name")
            if name:
                if check_barcode_encoding(name, "sscc"):
                    vals["qs_sscc_company_id"] = company.id
                continue
            sscc = company._qs_next_sscc()
            if sscc:
                vals.update(name=sscc, qs_sscc_company_id=company.id)
        return super().create(vals_list)

    def write(self, vals):
        companies = {package: package.qs_sscc_company_id for package in self}
        res = super().write(vals)
        if {"name", "package_type_id", "qs_sscc_company_id"}.intersection(vals):
            # A pallet renamed with an SSCC, or to another name, keeps the uniqueness right;
            # the SSCC company follows the pallet, never a value written to it.
            for package in self:
                company = (
                    package.package_type_id.company_id
                    or companies[package]
                    or self.env.company
                )
                sscc_company = (
                    company
                    if package.qs_is_pallet and package.valid_sscc
                    else self.env["res.company"]
                )
                if package.qs_sscc_company_id != sscc_company:
                    super(StockPackage, package).write({"qs_sscc_company_id": sscc_company.id})
        return res

    # Pallet content, shared by the label and the packing list

    def _qs_container(self):
        """Container of the package: the planned one in an ongoing transfer, else the actual."""
        self.ensure_one()
        return self.package_dest_id or self.parent_package_id

    def _qs_top_pallet(self):
        """Outermost pallet holding the package (itself included), or an empty recordset."""
        self.ensure_one()
        pallet = self.browse()
        package, seen = self, set()
        while package and package.id not in seen:
            seen.add(package.id)
            if package.qs_is_pallet:
                pallet = package
            package = package._qs_container()
        return pallet

    def _qs_pallet_packages(self):
        """Packages directly on the pallet: planned ones while the transfer is ongoing."""
        self.ensure_one()
        return (self.child_package_dest_ids | self.child_package_ids).sorted("name")

    def _qs_pallet_move_lines(self):
        """Move lines whose packed content is on the pallet, at any depth."""
        self.ensure_one()
        planned_ids = list(self._get_all_children_package_dest_ids()[1])
        return self.env["stock.move.line"].search(
            [
                ("state", "!=", "cancel"),
                "|",
                ("result_package_id", "child_of", self.id),
                ("result_package_id", "in", planned_ids),
            ],
            order="id",
        )

    def _qs_pallet_picking(self):
        """Transfer the pallet goes out (or came in) with: the latest one of its lines."""
        self.ensure_one()
        return self._qs_pallet_move_lines().sorted(lambda ml: (ml.date, ml.id)).picking_id[-1:]

    def _qs_pallet_contents(self):
        """(product, lot, quantity in the product unit) of what is on the pallet.

        The quants once the pallet is in stock; the move lines while it is being prepared.
        """
        self.ensure_one()
        contents = {}
        quants = self.contained_quant_ids.filtered(lambda q: q.quantity > 0)
        if quants:
            for quant in quants:
                key = (quant.product_id, quant.lot_id)
                contents[key] = contents.get(key, 0.0) + quant.quantity
        else:
            for line in self._qs_pallet_move_lines().filtered(lambda ml: ml.state != "done"):
                key = (line.product_id, line.lot_id)
                contents[key] = contents.get(key, 0.0) + line.quantity_product_uom
        return [(product, lot, qty) for (product, lot), qty in contents.items()]

    # GS1-128 label

    @api.model
    def _qs_gtin14(self, product):
        """GTIN-14 of the product barcode, or False when it is not a GTIN."""
        barcode = product.barcode or ""
        for encoding in ("gtin14", "ean13", "upca", "ean8"):
            if check_barcode_encoding(barcode, encoding):
                return barcode.zfill(14)
        return False

    @api.model
    def _qs_net_weight_element(self, weight):
        """AI 310n (net weight in kg) with the most decimals its six digits allow."""
        for decimals in (2, 1, 0):
            value = round(weight * 10**decimals)
            if value < 10**6:
                return "310%d" % decimals, "%06d" % value
        return False

    def _qs_net_weight_kg(self, contents):
        kg = self.env.ref("uom.product_uom_kgm")
        weight_uom = self.env["product.template"]._get_weight_uom_id_from_ir_config_parameter()
        weight = sum(qty * product.weight for product, _lot, qty in contents)
        return weight_uom._compute_quantity(weight, kg, round=False)

    def _qs_pallet_label_elements(self):
        """GS1 element strings of the label, grouped by barcode: a list of [(ai, data)].

        (00) SSCC; (02) GTIN of the content with (37) its count and (10) the lot, only when
        the pallet holds one product (and one lot for (10)); (13) packing date; (310n) net
        weight. GS1 requires (37) beside (02).
        """
        self.ensure_one()
        contents = self._qs_pallet_contents()
        groups = []
        products = {product for product, _lot, _qty in contents}
        if len(products) == 1:
            product = products.pop()
            gtin = self._qs_gtin14(product)
            count = sum(qty for _product, _lot, qty in contents)
            lots = {lot for _product, lot, _qty in contents}
            if gtin and count and float(count).is_integer():
                group = [("02", gtin), ("37", "%d" % count)]
                lot = next(iter(lots)) if len(lots) == 1 else False
                # (10) holds up to 20 characters of GS1's set 82: another lot name would be
                # encoded wrong, so it is left out of the barcode.
                if lot and GS1_CSET82_LOT.fullmatch(lot.name):
                    group.append(("10", lot.name))
                groups.append(group)
        group = []
        if self.pack_date:
            group.append(("13", self.pack_date.strftime("%y%m%d")))
        weight = self._qs_net_weight_kg(contents)
        weight_element = weight > 0 and self._qs_net_weight_element(weight)
        if weight_element:
            group.append(weight_element)
        if group:
            groups.append(group)
        if self.valid_sscc:
            groups.append([("00", self.name)])
        return groups

    @api.model
    def _qs_gs1_barcode_value(self, elements):
        """Data of a GS1-128 symbol: FNC1 first, FNC1 after each variable-length element."""
        fixed_length = {"00", "02", "13"} | {"310%d" % d for d in range(10)}
        value = GS1_FNC1
        for index, (ai, data) in enumerate(elements):
            value += ai + data
            if ai not in fixed_length and index < len(elements) - 1:
                value += GS1_FNC1
        return value

    @api.model
    def _qs_gs1_human_readable(self, elements):
        return " ".join("(%s) %s" % (ai, data) for ai, data in elements)

    @api.model
    def _qs_gs1_barcode_src(self, elements):
        """The GS1-128 symbol as an image embedded in the report.

        Drawn here rather than by the QWeb barcode widget, which renders a non-ASCII value
        (the FNC1 character) as text.
        """
        png = self.env["ir.actions.report"].barcode(
            "Code128", self._qs_gs1_barcode_value(elements), width=1200, height=250
        )
        return image_data_uri(png)

    def _qs_pallet_label_values(self):
        """Everything the pallet label shows; a `biz-*` module extends it for its layout."""
        self.ensure_one()
        picking = self._qs_pallet_picking()
        carrier = picking["carrier_id"] if "carrier_id" in picking._fields else False
        packages = self._qs_pallet_packages()
        return {
            "pallet": self,
            "picking": picking,
            # Ship to: the customer of a delivery, else the warehouse the goods go to.
            "partner": picking.partner_id
            if picking.picking_type_code == "outgoing"
            else picking.location_dest_id.warehouse_id.partner_id,
            "carrier": carrier,
            "packages": packages,
            "package_count": len(packages),
            "contents": self._qs_pallet_contents(),
            "barcodes": [
                {
                    "elements": elements,
                    "text": self._qs_gs1_human_readable(elements),
                    "src": self._qs_gs1_barcode_src(elements),
                }
                for elements in self._qs_pallet_label_elements()
            ],
        }
