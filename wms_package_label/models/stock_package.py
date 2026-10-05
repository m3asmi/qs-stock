# Copyright (C) 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).

import barcode as barcode_lib
from werkzeug.urls import url_encode

from odoo import api, fields, models

# CE-19 note: the model was renamed from stock.quant.package to stock.package
# in Odoo 19. The barcode/reference field on stock.package is 'name'
# (Package Reference). There is no separate 'barcode' or 'package_barcode' field.
# We override generate_barcode() to write the generated code into 'name' instead
# of 'self.barcode' (which the abstract mixin targets for generic consumers).


class StockPackage(models.Model):
    _name = "stock.package"
    _inherit = ["stock.package", "barcode.generate.mixin"]

    # barcode_rule_id and barcode_base are provided by barcode.generate.mixin.
    # generate_type is a related on barcode_rule_id.generate_type (from mixin).

    @api.onchange("barcode_rule_id")
    def onchange_barcode_rule_id(self):
        """Mirror pattern from barcodes_generator_product: update generate_type
        when the user selects a different rule."""
        for pkg in self:
            if pkg.barcode_rule_id:
                pkg.generate_type = pkg.barcode_rule_id.generate_type

    def generate_barcode(self):
        """Override mixin to write the generated barcode into 'name'
        (the Package Reference / barcode scan field on stock.package in CE 19)
        instead of the generic 'barcode' attribute used by the abstract mixin.

        The mixin pattern:
          barcode_class(custom_code).get_fullcode() → writes to item.barcode
        We redirect that write to self.name.
        """
        for item in self:
            padding = item.barcode_rule_id.padding
            str_base = str(item.barcode_base).rjust(padding, "0")
            custom_code = self._get_custom_barcode(item)
            if custom_code:
                custom_code = custom_code.replace("." * padding, str_base)
                barcode_class = barcode_lib.get_barcode_class(
                    item.barcode_rule_id.encoding
                )
                item.name = barcode_class(custom_code).get_fullcode()

    # -- TASK-079: logistics-block label content (INV-120) -----------------
    # These read only core `stock` fields (quant_ids/contained_quant_ids,
    # product_id, lot_id, product_uom_id) -- never wms.pallet, which this
    # module carries no manifest dependency on. The label's logistics block
    # must stay complete and scannable with wms_pallet absent, exactly as
    # the isolated wms_package_label-only install runs it.

    def _wms_label_lines(self):
        """One row per quant held in the package: article, lot, DLC and
        quantity. Always reflects the real stock, never wms.pallet fields.

        A missing lot or DLC renders as an empty cell rather than
        breaking the layout -- both are legitimate states, not errors.

        The DLC is read from `wms.pallet.lot`, scoped to THIS package, and
        never from `stock.lot.expiration_date`. In this model the pallet is
        the logistical unit and carries the date opposable to the client:
        `stock.lot.expiration_date` may be unset, or diverge from the pallet
        actually stored, and this label leaves the warehouse attached to the
        goods. `wms_reports._wms_lot_expiry` reads it the same way for
        the delivery note, for the same reason.

        `wms_pallet` is not a manifest dependency (the isolated
        wms_package_label-only install runs without it), so the
        source is reached through a model-presence guard. When it is absent
        the cell stays empty: an empty DLC is a legitimate rendering, a DLC
        taken from a source this project holds unreliable is not.
        """
        self.ensure_one()
        pallet_lots = (
            self.env["wms.pallet.lot"] if "wms.pallet.lot" in self.env else None
        )
        lines = []
        for quant in self.contained_quant_ids:
            expiry = False
            if pallet_lots is not None and quant.lot_id:
                expiry = (
                    pallet_lots.search(
                        [
                            ("lot_id", "=", quant.lot_id.id),
                            ("pallet_id.package_id", "=", self.id),
                            ("expiry_date", "!=", False),
                        ],
                        limit=1,
                        order="expiry_date",
                    ).expiry_date
                    or False
                )
            lines.append(
                {
                    "product": quant.product_id.display_name,
                    "uom": quant.product_uom_id.name,
                    "quantity": quant.quantity,
                    "lot": quant.lot_id.name if quant.lot_id else "",
                    "expiry": expiry,
                }
            )
        return lines

    # -- TASK-079: institutional-block resolution (INV-121) ----------------

    def _wms_get_label_template(self):
        """Resolve the `wms.label.template` applicable to this package's
        current context (flux, client, ONSSA category). Always returns
        exactly one record -- the protected default at worst."""
        self.ensure_one()
        return self.env["wms.label.template"]._wms_get_applicable_template(self)

    def _wms_label_qr_src(self):
        """Build the QR image URL from the company's QR URL (Decision 28).

        Returns False when the company has none configured, so the
        template renders no QR at all rather than one pointing at a blank
        page (Failure Modes)."""
        self.ensure_one()
        # The pallet's company, like the rest of the institutional block.
        url = (self.company_id or self.env.company).wms_label_qr_url
        if not url:
            return False
        return "/report/barcode/?%s" % url_encode(
            {"barcode_type": "QR", "value": url, "width": 120, "height": 120}
        )
