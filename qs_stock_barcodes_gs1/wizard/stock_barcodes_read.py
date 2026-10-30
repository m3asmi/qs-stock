# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from datetime import datetime, time, timezone
from decimal import Decimal

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import format_date

# The element types of a GS1-128 code that the read fills, in the order it fills them: the
# product first, since reading a product resets the lot and the quantity of the screen.
GS1_READ_TYPES = ("product", "lot", "quantity", "expiration_date")
# One product and one expiry date per label, whatever their identifiers (01 or 02).
GS1_SINGLE_TYPES = ("product", "expiration_date")
# Of a batch (10) and a serial number (21) on one label, a product tracked by serial number
# takes the serial number, any other product the batch.
GS1_SERIAL_AI = "21"
GS1_BATCH_AI = "10"


class WizStockBarcodesRead(models.AbstractModel):
    _inherit = "wiz.stock.barcodes.read"

    qs_gs1_expiration_date = fields.Date(
        string="Label Expiry Date",
        readonly=True,
        help="Expiry date read on a GS1-128 label: the lot created when the read is confirmed "
        "takes it, for a product that uses expiration dates.",
    )
    qs_gs1_lot_name = fields.Char(
        string="Label Lot",
        readonly=True,
        help="Lot read on the same GS1-128 label as the expiry date: that date belongs to this "
        "lot only.",
    )

    def process_barcode(self, barcode):
        if not self:
            return super().process_barcode(barcode)
        elements = self._qs_gs1_elements(barcode)
        if elements is None:
            return super().process_barcode(barcode)
        return self._qs_gs1_read(elements)

    def _qs_gs1_elements(self, barcode):
        """Return the elements of a GS1-128 code as lists by type, or None for an ordinary code.

        A code is GS1 when the company reads GS1 codes and the native nomenclature decomposes
        all of it into a product, or into two elements or more, one of them read here. A single
        element other than a product stays an ordinary code (an EAN-13 starting with 10 would
        read as a lot), as does a code with an impossible date.
        """
        nomenclature = self.env.company.nomenclature_id
        if not nomenclature.is_gs1_nomenclature:
            return None
        try:
            elements = nomenclature.gs1_decompose_extended(barcode)
        except (ValidationError, ValueError):
            # An impossible date: Odoo raises ValueError for day 00 of an impossible month,
            # outside its own handler (barcodes_gs1_nomenclature, gs1_date_to_date).
            return None
        if not elements:
            return None
        by_type = {}
        for element in elements:
            by_type.setdefault(element["type"], []).append(element)
        if not set(by_type).intersection(GS1_READ_TYPES):
            return None
        if len(elements) < 2 and "product" not in by_type:
            return None
        return by_type

    def _qs_gs1_read(self, elements):
        """Read the elements of a GS1-128 code as if they had been scanned one after the other,
        then confirm as stock_barcodes does after an ordinary read."""
        self._set_messagge_info("success", _("OK"))
        if not self._qs_gs1_check_repeated(elements):
            self._qs_gs1_hold_quantity()
            self.play_sounds(False)
            return False
        readers = {
            "product": self._qs_gs1_read_product,
            "lot": self._qs_gs1_read_lot,
            "quantity": self._qs_gs1_read_quantity,
            "expiration_date": self._qs_gs1_read_expiration_date,
        }
        for element_type in GS1_READ_TYPES:
            found = elements.get(element_type)
            if found and not readers[element_type](found):
                if self.message_type == "success":
                    self._set_messagge_info(
                        "not_found", _("%s not found", found[0]["string_value"])
                    )
                if element_type != "product":
                    self._qs_gs1_hold_quantity()
                self.play_sounds(False)
                return False
            if element_type == "product":
                # The label's product passed (or it names none): only now does the label
                # replace the one before, whose date and lot stop guarding the screen. A label
                # refused before this point leaves the screen as it was, guards included.
                self.qs_gs1_expiration_date = False
                self.qs_gs1_lot_name = False
        self.play_sounds(True)
        if not self.check_option_required():
            return False
        if self.is_manual_confirm or self.manual_entry:
            self._set_messagge_info("info", _("Review and confirm"))
            return False
        return self.action_confirm()

    def _qs_gs1_hold_quantity(self):
        """A label refused after its product, or for two values of one element, leaves the
        screen without a quantity and in manual entry: stock_barcodes, which puts one unit on
        the screen at each scan and confirms one unit for an empty quantity out of manual
        entry, receives nothing until a quantity is typed in."""
        self.product_qty = 0.0
        self.action_add_scan_manual()

    def _qs_gs1_check_repeated(self, elements):
        """Two values of one identifier, or two products or expiry dates, that differ make a
        wrong label: the read stops rather than keep one of them."""
        values = {}
        for element_type in GS1_READ_TYPES:
            for element in elements.get(element_type, []):
                key = element_type if element_type in GS1_SINGLE_TYPES else element["ai"]
                values.setdefault(key, set()).add(element["string_value"])
        for found in values.values():
            if len(found) > 1:
                self._set_messagge_info(
                    "more_match",
                    _(
                        "The label holds different values for one element (%(values)s): "
                        "enter them by hand.",
                        values=", ".join(sorted(found)),
                    ),
                )
                return False
        return True

    def _qs_gs1_read_field(self, reader, value):
        """Run a field reader of stock_barcodes on one element of the code."""
        barcode = self.barcode
        self.barcode = value
        try:
            return reader()
        finally:
            self.barcode = barcode

    def _qs_gs1_check_gate(self, field_name):
        """The gates of a single scan of this field in stock_barcodes (`process_barcode`): an
        option of the screen scans it and, when the screen ignores filled fields, it is not a
        required field that has a value. The step is not one: a label fills the fields of
        several steps at once."""
        group = self.option_group_id
        options = group.option_ids.filtered(
            lambda option: option.field_name == field_name and option.to_scan
        )
        if group.ignore_filled_fields and self[field_name]:
            options = options.filtered(lambda option: not option.required)
        if options:
            return True
        self._set_messagge_info(
            "not_found",
            _("Barcode not found or field already filled")
            if group.ignore_filled_fields
            else _("Barcode not found with this screen values"),
        )
        return False

    def _qs_gs1_read_product(self, found):
        if not self._qs_gs1_check_gate("product_id"):
            return False
        gtin = found[0]["value"]
        # An EAN-13, a UPC-A or an EAN-8 is a GTIN-14 without its leading zeros.
        forms = [gtin[i:] for i in range(len(gtin)) if not gtin[:i].strip("0")]
        products = self.env["product.product"].search([("barcode", "in", forms)])
        if len(products) > 1:
            self._set_messagge_info("more_match", _("More than one product found"))
            return False
        if not products:
            return False
        return self._qs_gs1_read_field(self.process_barcode_product_id, products.barcode)

    def _qs_gs1_read_lot(self, found):
        if self.product_id and not self.product_id.tracking:
            # The label of a product kept without lots: its lot is not kept either.
            return True
        if not self._qs_gs1_check_gate("lot_id"):
            return False
        wanted = GS1_SERIAL_AI if self.product_id.tracking == "serial" else GS1_BATCH_AI
        element = next((element for element in found if element["ai"] == wanted), found[0])
        label_lot = element["value"]
        if not self._qs_gs1_read_field(self.process_barcode_lot_id, label_lot):
            return False
        # The label's lot wins: a lot of the screen that differs from it leaves, so the
        # confirmation creates the label's lot or takes the existing one (stock_barcodes keeps
        # the lot of the screen beside the name of a new lot, and confirms into that lot). Its
        # lot_name follows lot_id: both go in one write.
        if self.lot_id and self.lot_id.name != label_lot:
            self.write({"lot_id": False, "lot_name": label_lot})
        self.qs_gs1_lot_name = label_lot
        return True

    def _qs_gs1_read_quantity(self, found):
        """The quantity of the label in the product's unit. Its quantities (a count, a
        weight...) share one unit and agree exactly as read, with no tolerance and no conversion
        between them (pilot decision of 30/10 at 15 h 29): one measure in two units is refused.
        The one quantity then converts to the product's unit, and is not zero (stock_barcodes
        would confirm one unit)."""
        product_uom = self.product_uom_id or self.product_id.uom_id
        label_uoms = [element["rule"].associated_uom_id for element in found]
        if not (product_uom and all(label_uoms)):
            message = _(
                "The label quantity has no unit, or no product unit to convert it to: "
                "enter the quantity."
            )
        elif len({uom.id for uom in label_uoms}) > 1:
            message = _(
                "The label gives its quantity in several units (%(units)s): enter the quantity.",
                units=", ".join(dict.fromkeys(uom.name for uom in label_uoms)),
            )
        elif len({self._qs_gs1_exact_value(element) for element in found}) > 1:
            message = _("The label quantities differ: enter the quantity.")
        else:
            quantity = self._qs_gs1_quantity(found[0], product_uom)
            if quantity is None:
                message = _(
                    "The label quantity is in %(label)s, which does not convert to "
                    "%(product)s: enter the quantity.",
                    label=label_uoms[0].name,
                    product=product_uom.name,
                )
            elif product_uom.is_zero(quantity):
                message = _("The label quantity is zero: enter the quantity.")
            else:
                self.product_qty = product_uom.round(quantity)
                return True
        self._set_messagge_info("more_match", message)
        return False

    def _qs_gs1_exact_value(self, element):
        """The value of a quantity element exactly as read: its digits, and the decimal position
        the last digit of its identifier gives when its rule uses decimals (310n: n decimals;
        barcodes_gs1_nomenclature, parse_gs1_rule_pattern). 1.0000 and 1.00 are equal."""
        position = int(element["ai"][-1]) if element["rule"].gs1_decimal_usage else 0
        return Decimal(element["string_value"]).scaleb(-position)

    def _qs_gs1_quantity(self, element, product_uom):
        """The quantity of the label's one element in the product's unit, unrounded, None when
        its unit does not convert to the product's."""
        quantity = element["value"]
        label_uom = element["rule"].associated_uom_id
        if label_uom == product_uom:
            return quantity
        if not label_uom._has_common_reference(product_uom):
            return None
        return label_uom._compute_quantity(quantity, product_uom, round=False)

    def _qs_gs1_read_expiration_date(self, found):
        label_date = found[0]["value"]
        if not self._qs_gs1_check_lot_date(label_date):
            return False
        self.qs_gs1_expiration_date = label_date
        return True

    def _qs_gs1_check_lot_date(self, label_date):
        """An existing lot on the screen expires on the label day (user's timezone). The label
        date never changes an existing lot: one without a date, for a product using expiration
        dates, is refused too."""
        lot_datetime = self.lot_id.expiration_date
        if not lot_datetime:
            if not self.lot_id.use_expiration_date:
                return True
            self._set_messagge_info(
                "more_match",
                _(
                    "Lot %(lot)s has no expiry date, the label says %(label_date)s: give the "
                    "lot its date first.",
                    lot=self.lot_id.name,
                    label_date=format_date(self.env, label_date),
                ),
            )
            return False
        lot_date = lot_datetime.replace(tzinfo=timezone.utc).astimezone(self.env.tz).date()
        if lot_date == label_date:
            return True
        self._set_messagge_info(
            "more_match",
            _(
                "Lot %(lot)s expires on %(lot_date)s, the label says %(label_date)s.",
                lot=self.lot_id.name,
                lot_date=format_date(self.env, lot_date),
                label_date=format_date(self.env, label_date),
            ),
        )
        return False

    def check_done_conditions(self):
        return super().check_done_conditions() and self._qs_gs1_check_label_lot()

    def action_done(self):
        # stock_barcodes settles the lot the confirmation keeps in process_lot_before_done:
        # the lot chosen, or the one found (else created) by the name typed. The label date is
        # checked on that lot, whichever way it came, before the screen writes any line; a lot
        # created there takes the label date (_prepare_lot_vals).
        if not super().action_done():
            return False
        if not self.qs_gs1_expiration_date or not self.product_id.use_expiration_date:
            return True
        return self._qs_gs1_check_lot_date(self.qs_gs1_expiration_date)

    def _qs_gs1_check_label_lot(self):
        """At confirmation, whatever was scanned or chosen since the label, the lot on the
        screen is still the label's own lot when it had one, with or without expiry dates.
        The label date is checked once the lot is settled (action_done)."""
        lot_name = self.lot_id.name or self.lot_name
        if self.qs_gs1_lot_name and lot_name and lot_name != self.qs_gs1_lot_name:
            self._set_messagge_info(
                "more_match",
                _(
                    "The label is that of lot %(label)s, not %(lot)s: scan the label of lot "
                    "%(lot)s, or clear the screen.",
                    label=self.qs_gs1_lot_name,
                    lot=lot_name,
                ),
            )
            return False
        return True

    @api.onchange("product_id")
    def _onchange_product_id_qs_gs1(self):
        # A product chosen by hand in the form drops the label at once; write drops it again.
        self.update(self._qs_gs1_drop_label({}))

    def write(self, vals):
        # The label's date and lot belong to the label's product: any other product on the
        # screen (scanned, chosen by hand, or cleared by its button) drops them, also when the
        # same write gives them again.
        if "product_id" not in vals:
            return super().write(vals)
        changed = self.filtered(lambda wizard: wizard.product_id.id != vals["product_id"])
        for wizard in changed:
            super(WizStockBarcodesRead, wizard).write(wizard._qs_gs1_drop_label(vals))
        return super(WizStockBarcodesRead, self - changed).write(vals)

    def _qs_gs1_drop_label(self, vals):
        """`vals` without the label: its date, its lot, and the lot of the screen when it is the
        label's lot, also when `vals` gives them again."""
        vals = dict(vals, qs_gs1_expiration_date=False, qs_gs1_lot_name=False)
        label_lot = self.qs_gs1_lot_name
        if label_lot:
            if vals.get("lot_name", self.lot_name) == label_lot:
                vals["lot_name"] = False
            lot = self.lot_id.browse(vals["lot_id"]) if "lot_id" in vals else self.lot_id
            if lot.name == label_lot:
                vals["lot_id"] = False
        return vals

    def action_clean_values(self):
        res = super().action_clean_values()
        self.qs_gs1_expiration_date = False
        self.qs_gs1_lot_name = False
        return res

    def _prepare_lot_vals(self):
        vals = super()._prepare_lot_vals()
        if self.qs_gs1_expiration_date and self.product_id.use_expiration_date:
            # The start of the label day, in the user's timezone.
            start = datetime.combine(self.qs_gs1_expiration_date, time.min, tzinfo=self.env.tz)
            vals["expiration_date"] = start.astimezone(timezone.utc).replace(tzinfo=None)
        return vals
