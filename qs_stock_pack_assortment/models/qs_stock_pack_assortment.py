# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class QsStockPackAssortment(models.Model):
    _name = "qs.stock.pack.assortment"
    _description = "Carton Assortment"
    _order = "code, id"
    _rec_names_search = ["code", "name"]
    _check_company_auto = True

    code = fields.Char(required=True, index=True, help="Printed on the carton labels.")
    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        "res.company", required=True, index=True, default=lambda self: self.env.company
    )
    product_tmpl_id = fields.Many2one(
        "product.template",
        string="Product",
        required=True,
        index=True,
        ondelete="restrict",
        check_company=True,
        domain="[('type', '=', 'consu')]",
    )
    partner_id = fields.Many2one(
        "res.partner",
        string="Customer",
        check_company=True,
        help="Customer or principal the assortment is made for; empty for any.",
    )
    package_type_id = fields.Many2one(
        "stock.package.type",
        string="Carton Type",
        required=True,
        ondelete="restrict",
        check_company=True,
        help="Native package type of the cartons: its dimensions and its own weight (tare) "
        "go on the label and the packing list.",
    )
    line_ids = fields.One2many(
        "qs.stock.pack.assortment.line", "assortment_id", string="Lines", copy=True
    )
    pieces_per_carton = fields.Float(
        string="Pieces per Carton",
        compute="_compute_pieces_per_carton",
        store=True,
        digits="Product Unit",
    )
    repeat_attribute_ids = fields.Many2many(
        "product.attribute",
        string="Repeated for Each",
        compute="_compute_repeat_attribute_ids",
        help="Attributes of the product that the lines leave out: the assortment is formed "
        "for each of their values (for instance color by color when the lines give sizes).",
    )

    _code_company_uniq = models.Constraint(
        "unique(company_id, code)",
        "An assortment code can only be used once per company.",
    )

    @api.depends("code", "name")
    def _compute_display_name(self):
        for assortment in self:
            code = assortment.code and "[%s]" % assortment.code
            assortment.display_name = " ".join(filter(None, [code, assortment.name]))

    @api.depends("line_ids.quantity")
    def _compute_pieces_per_carton(self):
        for assortment in self:
            assortment.pieces_per_carton = sum(assortment.line_ids.mapped("quantity"))

    @api.depends("product_tmpl_id", "line_ids.value_ids")
    def _compute_repeat_attribute_ids(self):
        for assortment in self:
            attribute_lines = assortment.product_tmpl_id.attribute_line_ids.filtered(
                lambda ptal: ptal.value_count > 1
                and ptal.attribute_id.create_variant != "no_variant"
            )
            assortment.repeat_attribute_ids = (
                attribute_lines.attribute_id - assortment.line_ids.value_ids.attribute_id
            )

    @api.constrains("product_tmpl_id")
    def _check_qs_lines(self):
        self._qs_check_lines()

    def copy_data(self, default=None):
        vals_list = super().copy_data(default=default)
        if default and "code" in default:
            return vals_list
        for assortment, vals in zip(self, vals_list, strict=True):
            vals["code"] = self.env._("%(code)s (copy)", code=assortment.code)
        return vals_list

    def _qs_check_lines(self):
        """The lines of an assortment give values of its product, one per attribute, of the
        same attributes on every line, never twice the same values, and a positive quantity."""
        for assortment in self:
            lines = assortment.line_ids
            values = lines.value_ids
            if values.product_tmpl_id - assortment.product_tmpl_id:
                raise ValidationError(
                    self.env._(
                        "The values of an assortment's lines must be values of its product."
                    )
                )
            if values.attribute_id.filtered(lambda a: a.create_variant == "no_variant"):
                raise ValidationError(
                    self.env._("An assortment's lines only use attributes that create variants.")
                )
            attributes = lines[:1].value_ids.attribute_id
            combinations = set()
            for line in lines:
                if len(line.value_ids.attribute_id) < len(line.value_ids):
                    raise ValidationError(
                        self.env._("A line of an assortment gives one value per attribute.")
                    )
                if line.value_ids.attribute_id != attributes:
                    raise ValidationError(
                        self.env._(
                            "All the lines of an assortment give values of the same attributes."
                        )
                    )
                combination = frozenset(line.value_ids.ids)
                if combination in combinations:
                    raise ValidationError(
                        self.env._("Two lines of an assortment cannot have the same values.")
                    )
                combinations.add(combination)
                if line.quantity <= 0:
                    raise ValidationError(self.env._("The quantity per carton must be positive."))

    def _qs_split_key(self, product):
        """(assortment line, group) of a variant: the line whose values the variant has, or an
        empty recordset, and the variant's values of the attributes the lines leave out, the
        group the assortment is repeated for."""
        self.ensure_one()
        values = product.product_template_attribute_value_ids
        if product.product_tmpl_id != self.product_tmpl_id:
            return self.line_ids.browse(), frozenset(values.ids)
        line_values = values.filtered(
            lambda v: v.attribute_id in self.line_ids.value_ids.attribute_id
        )
        line = self.line_ids.filtered(lambda al: al.value_ids == line_values)[:1]
        return line, frozenset((values - line_values).ids)

    def _qs_is_full(self, quantities):
        """Whether `quantities` ({variant: quantity in its unit}) is exactly one carton of the
        assortment: each line's quantity of its variant, all of one group, nothing else."""
        self.ensure_one()
        if not self.line_ids or not quantities:
            return False
        lines, groups = set(), set()
        for product, quantity in quantities.items():
            line, group = self._qs_split_key(product)
            if not line or line in lines or product.uom_id.compare(quantity, line.quantity):
                return False
            lines.add(line)
            groups.add(group)
        return len(lines) == len(self.line_ids) and len(groups) == 1

    def _qs_sort_key(self, product):
        """Order of a variant in a carton's content: the order of the assortment's lines."""
        line = self._qs_split_key(product)[0]
        return (0, line.sequence, line.id, product.id) if line else (1, 0, 0, product.id)


class QsStockPackAssortmentLine(models.Model):
    _name = "qs.stock.pack.assortment.line"
    _description = "Carton Assortment Line"
    _order = "assortment_id, sequence, id"

    assortment_id = fields.Many2one(
        "qs.stock.pack.assortment", required=True, index=True, ondelete="cascade"
    )
    sequence = fields.Integer(default=10)
    product_tmpl_id = fields.Many2one(related="assortment_id.product_tmpl_id")
    value_ids = fields.Many2many(
        "product.template.attribute.value",
        relation="qs_stock_pack_assortment_line_value_rel",
        column1="line_id",
        column2="value_id",
        string="Attribute Values",
        domain="[('product_tmpl_id', '=', product_tmpl_id), "
        "('attribute_id.create_variant', '!=', 'no_variant'), ('ptav_active', '=', True)]",
        help="The variant of each carton: its values for the attributes the lines give.",
    )
    quantity = fields.Float(
        string="Quantity per Carton", required=True, default=1.0, digits="Product Unit"
    )
    uom_id = fields.Many2one(related="assortment_id.product_tmpl_id.uom_id")

    @api.constrains("assortment_id", "value_ids", "quantity")
    def _check_qs_assortment(self):
        self.assortment_id._qs_check_lines()
