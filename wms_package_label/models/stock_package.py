# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).

import re

from reportlab.graphics.barcode import createBarcodeDrawing
from reportlab.graphics.barcode.qrencoder import QR8bitByte, QRECI

from odoo import _, api, fields, models
from odoo.tools.image import image_data_uri

from .mail_message import _WMS_LABEL_PRINT_TOKEN

# The package reference ('name') is the pallet number: qs_stock_pallet gives
# a package of a pallet type its SSCC; this module adds no numbering.

# The label QR code (decision of 8 October 2026): the package name on the first
# line, then one "Name: value" line per detail. The names are the words of the
# decision and are never translated: a scanner set up as a keyboard sends each
# line of the code as a scan of its own, and the scan screen must recognise a
# detail line whatever the language the label was printed in
# (`_wms_label_qr_reference`).
WMS_LABEL_QR_DETAILS = ("Client", "Article", "Lot", "DLC", "Cartons")
_WMS_LABEL_QR_DETAIL = re.compile("(?:%s): " % "|".join(WMS_LABEL_QR_DETAILS))
# What ends a scan in Odoo's barcode reader (line break, tab, "|" and ";",
# barcodes/static/src/barcode_plugin.js): a detail value never carries one, so
# each detail stays one line.
_WMS_LABEL_QR_BREAKS = re.compile(r"[\r\n\t|;]")
# Pixel size of the QR image; the label prints it about 30 mm wide.
WMS_LABEL_QR_PIXELS = 300
# ECI designator 26: the bytes that follow are UTF-8. Without it a reader may
# take an accented detail for another character set (zbar read each "é" of
# "Société" as a Chinese character); a plain ASCII code goes without.
_WMS_LABEL_QR_ECI_UTF8 = 26


class _WmsQrEci(QRECI):
    """The ECI designator, counted when the QR version is chosen.

    reportlab's `QRECI` declares no bits, so `QRCode.calculate_version`
    counts its mode but not the 8 bits of its value, which `QRECI.write`
    then adds: a payload whose UTF-8 bytes fill the last byte of a version
    raised "code length overflow". A designator up to 127 takes one byte.
    """

    @property
    def bitlength(self):
        return 8


def _wms_qr_value(value):
    """A detail value on one line, without a character that ends a scan."""
    return " ".join(_WMS_LABEL_QR_BREAKS.sub(" ", str(value)).split())


def _wms_qr_quantity(quantity):
    """Cartons as counted: 40, not 40.0."""
    return str(int(quantity)) if float(quantity).is_integer() else str(quantity)


class StockPackage(models.Model):
    _inherit = "stock.package"

    # -- TASK-079: logistics-block label content (INV-120) -----------------
    # These read only core `stock` fields (quant_ids/contained_quant_ids,
    # product_id, lot_id, uom_id) -- never wms.pallet, which this
    # module carries no manifest dependency on. The label's logistics block
    # must stay complete and scannable with wms_pallet absent, exactly as
    # the isolated wms_package_label-only install runs it. A module that
    # knows the pallet completes these hooks for a package that holds no
    # stock yet (wms_reception_listing, labels printed before the truck).

    def _wms_label_owner(self):
        """The client the label names: the owner of the stock in the package."""
        self.ensure_one()
        return self.owner_id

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
                    "uom": quant.uom_id.name,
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

    def _wms_label_template_criteria(self):
        """What selects the label template (Decision 29): the flow of the last
        done move into the package, the owner and the ONSSA category of the
        stock it holds. A module that knows the pallet completes it for a
        package that holds no stock yet, like the client and the rows."""
        self.ensure_one()
        templates = self.env["wms.label.template"]
        return {
            "flow_type": templates._wms_resolve_flow_type(self),
            "partner": self.owner_id,
            "category_code": templates._wms_resolve_onssa_category_code(self),
        }

    # -- Label QR code (decision of 8 October 2026, replaces decision 28) ---

    def _wms_label_qr_payload(self):
        """Text of the label QR code: the pallet reference, then its details.

        The first line is the package name, exactly what the barcode encodes:
        the pallet reference, since a listing names each package after its
        pallet. Scanning either code therefore finds the same pallet. Then the
        client and, for each row of the label, its article, lot, DLC and
        cartons (in this warehouse one unit is one carton). No location, as on
        the label (decision 20).
        """
        self.ensure_one()
        details = []
        owner = self._wms_label_owner()
        if owner:
            details.append(("Client", owner.display_name))
        for row in self._wms_label_lines():
            details.append(("Article", row["product"]))
            if row["lot"]:
                details.append(("Lot", row["lot"]))
            if row["expiry"]:
                details.append(("DLC", fields.Date.to_string(row["expiry"])))
            details.append(("Cartons", _wms_qr_quantity(row["quantity"])))
        return "\n".join(
            [self.name]
            + ["%s: %s" % (key, _wms_qr_value(value)) for key, value in details]
        )

    def _wms_label_qr_src(self):
        """The label QR code, as an image embedded in the report.

        Drawn here rather than by the QWeb barcode widget, which in Odoo 20
        prints a non-ASCII value as text (`ir.qweb.field.barcode`), and
        rather than by `ir.actions.report.barcode`, which cannot announce
        UTF-8: client and article names carry accents. Embedded, the image
        needs no request back to the server while the PDF is built.
        """
        self.ensure_one()
        payload = self._wms_label_qr_payload()
        value = payload
        if not payload.isascii():
            value = [_WmsQrEci(_WMS_LABEL_QR_ECI_UTF8), QR8bitByte(payload.encode("utf-8"))]
        drawing = createBarcodeDrawing(
            "QR",
            value=value,
            format="png",
            width=WMS_LABEL_QR_PIXELS,
            height=WMS_LABEL_QR_PIXELS,
            barBorder=4,
        )
        return image_data_uri(drawing.asString("png"))

    @api.model
    def _wms_label_qr_reference(self, scanned):
        """What a scan reads when it may be the label QR code.

        The whole code, as a camera reads it, reads as its first line: the
        pallet reference, the barcode value. A scanner set up as a keyboard
        turns each line break into Enter, and Odoo's barcode reader then
        delivers each line as a scan of its own: a detail line read alone
        reads as nothing, rather than as a code that is not found. Any other
        scan is returned unchanged.
        """
        lines = scanned.splitlines()
        if len(lines) > 1 and all(_WMS_LABEL_QR_DETAIL.match(line) for line in lines[1:]):
            return lines[0].rstrip()
        if len(lines) == 1 and _WMS_LABEL_QR_DETAIL.match(lines[0]):
            return ""
        return scanned

    # -- Printing ------------------------------------------------------------

    def _wms_action_print_labels(self):
        """Print the labels of these packages as one batch, in the depth order
        of the batch print wizard (§28): the pallet bound for the back of the
        rack first.

        No wizard is saved: printing asks for nothing but reading the packages
        and their destinations.
        """
        if not self:
            return False
        return self.env["wms.package.label.print.wizard"]._print_action(self)


class IrActionsReport(models.Model):
    _inherit = "ir.actions.report"

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        result = super()._render_qweb_pdf(report_ref, res_ids=res_ids, data=data)
        report = self._get_report(report_ref)
        if (
            result[1] != "pdf"
            or report != self.env.ref("wms_package_label.action_report_package_pallet_label")
            or not res_ids
            or "wms.pallet" not in self.env
        ):
            return result

        package_ids = [res_ids] if isinstance(res_ids, int) else res_ids
        pallets = self.env["wms.pallet"].search(
            [("package_id", "in", package_ids)], order="id"
        )
        if not pallets:
            return result

        # Lock the pallet rows in stable order, then write a new row version
        # without changing any field value. Under REPEATABLE READ, a second
        # request with an older snapshot must retry before it reads the note;
        # a lock alone would let both classify the PDF as a first print.
        # Odoo's try_lock_for_update uses SKIP LOCKED and would lose a note.
        pallets.flush_recordset(["package_id"])
        self.env.cr.execute(
            "SELECT id FROM wms_pallet WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
            [pallets.ids],
        )
        self.env.cr.execute(
            "UPDATE wms_pallet SET id = id WHERE id = ANY(%s)",
            [pallets.ids],
        )
        pallets.invalidate_recordset(flush=False)
        subtype = self.env.ref("wms_package_label.mt_pallet_label_print_audit")
        first_prints = self.env["mail.message"].search([
            ("model", "=", "wms.pallet"),
            ("res_id", "in", pallets.ids),
            ("subtype_id", "=", subtype.id),
        ]).mapped("res_id")
        first_print_ids = set(first_prints)
        for pallet in pallets:
            pallet.with_context(wms_package_label_print_token=_WMS_LABEL_PRINT_TOKEN).message_post(
                subject=_("Pallet Label PDF"),
                body=(
                    _("Pallet label reprinted.")
                    if pallet.id in first_print_ids
                    else _("Pallet label first printed.")
                ),
                author_id=self.env.user.partner_id.id,
                subtype_xmlid="wms_package_label.mt_pallet_label_print_audit",
            )
        return result
