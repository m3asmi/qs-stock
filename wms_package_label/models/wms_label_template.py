# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Institutional label template, dissociated from the logistics zone
(TASK-079, INV-120/INV-121).

Decision 28 of the design snapshot: factual institutional content (logo,
address, phone, e-mail, website) is never duplicated here -- it is always
read live from ``res.company``. This model only carries display toggles, an
editable signature text, and the optional selection criteria (flux, client,
ONSSA category) that decide which template applies.

Decision 30: the ONSSA category criterion is stored as a plain ``Char``
(the category *code*, e.g. ``wms.zone.category.code``), never as a
``Many2one`` to ``wms.zone.category`` -- that model only exists once
``wms_onssa_ma`` is installed, and this module carries no manifest dependency
on it (Simplicity Budget). Resolution reads the product's category by an
optional-field guard, exactly like ``wms_chamber_id``/``wms_depth_position``
in stock_location.py (TASK-072).
"""

from odoo import api, fields, models
from odoo.exceptions import UserError


class WmsLabelTemplate(models.Model):
    _name = "wms.label.template"
    _description = "Pallet Label Template"
    _order = "sequence, id"

    name = fields.Char(required=True)
    sequence = fields.Integer(
        default=10,
        required=True,
        help="Explicit tie-break when two templates are equally specific for "
        "the same context. Lower resolves first. Never the record id or "
        "the order records were created in.",
    )
    active = fields.Boolean(default=True)
    is_default = fields.Boolean(
        readonly=True,
        copy=False,
        help="Marks the protected default template shipped as data. It carries "
        "no selection criterion and always matches; it can neither be "
        "archived nor deleted.",
    )

    # -- Optional selection criteria: unset means "any" (Decision 29) -----
    partner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client",
        help="Leave empty to apply regardless of the pallet's owner.",
    )
    onssa_category_code = fields.Char(
        string="ONSSA Category Code",
        help="Code of the wms.zone.category (wms_onssa_ma) the pallet's article "
        "must belong to. Leave empty to apply regardless of category. "
        "Free-text on purpose: wms_onssa_ma is not a manifest dependency of "
        "this module.",
    )
    flow_type = fields.Selection(
        selection=[
            ("incoming", "Réception"),
            ("outgoing", "Expédition"),
            ("internal", "Mouvement interne"),
        ],
        string="Flux",
        help="Leave empty to apply regardless of the flow that brought "
        "the pallet to its current location.",
    )

    # -- Institutional display toggles (Decision 28) -----------------------
    show_logo = fields.Boolean(string="Show logo", default=True)
    show_signature = fields.Boolean(string="Show signature", default=True)
    show_address = fields.Boolean(string="Show address", default=True)
    show_contact = fields.Boolean(string="Show contact", default=True)
    show_qr = fields.Boolean(string="Show QR code", default=True)
    signature_text = fields.Char(
        string="Signature",
        help="Texte de signature de l'étiquette. Vide, l'étiquette signe "
        "« Stocké et géré par » suivi du nom de la société.",
    )

    def write(self, vals):
        if "active" in vals and not vals["active"]:
            protected = self.filtered("is_default")
            if protected:
                raise UserError(
                    self.env._(
                        "The default label template cannot be archived: "
                        "a pallet label must always resolve a template "
                        "(INV-121)."
                    )
                )
        return super().write(vals)

    def unlink(self):
        protected = self.filtered("is_default")
        if protected:
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise UserError(
                self.env._(
                    "The default label template cannot be deleted: a "
                    "pallet label must always resolve a template (INV-121)."
                )
            )
        return super().unlink()

    @api.model
    def _wms_resolve_flow_type(self, package):
        """Flow = the operation type of the last done move that brought
        `package` to its current location (Decision 30). Read natively off
        `stock.move.line` -- core `stock`, no optional-module guard needed."""
        if not package:
            return False
        move_line = self.env["stock.move.line"].search(
            [("result_package_id", "=", package.id), ("state", "=", "done")],
            order="date desc, id desc",
            limit=1,
        )
        return move_line.picking_type_id.code if move_line else False

    @api.model
    def _wms_resolve_onssa_category_code(self, package):
        """ONSSA category code of the products the package holds."""
        if not package:
            return False
        return self._wms_onssa_category_code_of(
            package.contained_quant_ids.product_id.product_tmpl_id
        )

    @api.model
    def _wms_onssa_category_code_of(self, product_templates):
        """ONSSA category code, by optional-field guard (Decision 30):
        never a manifest dependency on wms_onssa_ma. Degrades to "unset"
        whenever the field is absent, there is no product, or the products
        disagree on category -- it never raises."""
        if "wms_zone_category_id" not in product_templates._fields:
            return False
        categories = product_templates.mapped("wms_zone_category_id")
        if len(categories) != 1:
            return False
        return categories.code or False

    @api.model
    def _wms_get_applicable_template(self, package):
        """INV-121: a template always resolves. Decision 29's priority is
        flux > client > catégorie > défaut, ties broken by `sequence`,
        never by id or search/insertion order. The package says what the
        criteria are worth (`stock.package._wms_label_template_criteria`)."""
        if package:
            criteria = package._wms_label_template_criteria()
            flow_type = criteria["flow_type"]
            partner = criteria["partner"]
            category_code = criteria["category_code"]
        else:
            flow_type, partner, category_code = False, self.env["res.partner"], False

        templates = self.search([])
        candidates = templates.filtered(
            lambda tmpl: (
                (not tmpl.flow_type or tmpl.flow_type == flow_type)
                and (not tmpl.partner_id or tmpl.partner_id == partner)
                and (
                    not tmpl.onssa_category_code
                    or tmpl.onssa_category_code == category_code
                )
            )
        )
        if not candidates:
            # Defensive only: the protected default has no criterion set
            # and therefore always matches -- this should never trigger.
            candidates = templates.filtered("is_default")

        def _specificity(tmpl):
            return (
                bool(tmpl.flow_type),
                bool(tmpl.partner_id),
                bool(tmpl.onssa_category_code),
            )

        best = max((_specificity(t) for t in candidates), default=(False, False, False))
        top = candidates.filtered(lambda t: _specificity(t) == best)
        return top.sorted("sequence")[:1]
