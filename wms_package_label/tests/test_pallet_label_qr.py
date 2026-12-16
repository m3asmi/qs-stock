# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""The pallet label QR code (Rachid's decision of 8 October 2026).

The QR code carries the pallet reference on its first line, then the pallet's
details (client, article, lot, DLC, cartons), instead of the company URL of
decision 28 (TASK-079). Its first line is exactly what the barcode encodes, so
scanning either code finds the same pallet.
"""

from lxml import html as lxml_html
from reportlab.graphics.barcode import createBarcodeDrawing
from reportlab.graphics.barcode.qrencoder import (
    QR8bitByte,
    QRECI,
    QRErrorCorrectLevel,
    QRRSBlock,
)

from odoo.fields import Command
from odoo.tests.common import TransactionCase, tagged
from odoo.tools.image import image_data_uri

from odoo.addons.wms_package_label.models.stock_package import WMS_LABEL_QR_PIXELS


@tagged("at_install", "-post_install")
class TestPalletLabelQrCode(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Package = cls.env["stock.package"]
        cls.stock_loc = cls.env.ref("stock.stock_location_stock")
        cls.report = cls.env.ref("wms_package_label.action_report_package_pallet_label")
        cls.owner = cls.env["res.partner"].create({"name": "QR label client"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "QR label article",
                "default_code": "QR-A",
                "is_storable": True,
                "tracking": "lot",
            }
        )
        cls.lot_1 = cls.env["stock.lot"].create(
            {"name": "QR-LOT-1", "product_id": cls.product.id}
        )
        cls.lot_2 = cls.env["stock.lot"].create(
            {"name": "QR-LOT-2", "product_id": cls.product.id}
        )

    def _package(self, name, contents, owner=None):
        """A package holding `contents`: a list of (product, quantity, lot)."""
        package = self.Package.create({"name": name})
        for product, quantity, lot in contents:
            self.env["stock.quant"].create(
                {
                    "product_id": product.id,
                    "location_id": self.stock_loc.id,
                    "quantity": quantity,
                    "package_id": package.id,
                    "owner_id": (owner or self.owner).id,
                    "lot_id": lot.id if lot else False,
                }
            )
        return package

    def _render(self, package):
        html, _report_type = self.report._render_qweb_html(
            self.report.report_name, package.ids
        )
        return html.decode() if isinstance(html, bytes) else html

    def test_first_line_is_the_barcode_value_then_the_details(self):
        package = self._package(
            "PAL-QR-001", [(self.product, 12.0, self.lot_1), (self.product, 7.5, self.lot_2)]
        )
        self.assertEqual(
            package._wms_label_qr_payload().split("\n"),
            [
                "PAL-QR-001",
                "Client: QR label client",
                "Article: [QR-A] QR label article",
                "Lot: QR-LOT-1",
                "Cartons: 12",
                "Article: [QR-A] QR label article",
                "Lot: QR-LOT-2",
                "Cartons: 7.5",
            ],
            "the reference first, exactly as the barcode encodes it, then the "
            "details of each row of the label",
        )

    def test_a_value_never_breaks_a_detail_line(self):
        """Line breaks, tabs, '|' and ';' end a scan in Odoo's barcode reader:
        a value carrying one would split its line in two, and the second half
        would be read as a code of its own."""
        product = self.env["product.product"].create(
            {
                "name": "Orange juice; 1 L | organic\tbox",
                "default_code": "QR-B",
                "is_storable": True,
            }
        )
        package = self._package("PAL-QR-002", [(product, 3.0, None)])
        lines = package._wms_label_qr_payload().split("\n")
        self.assertIn("Article: [QR-B] Orange juice 1 L organic box", lines)
        self.assertEqual(len(lines), 4, "reference, client, article, cartons")

    def test_label_prints_the_qr_code_of_its_payload(self):
        package = self._package("PAL-QR-003", [(self.product, 5.0, self.lot_1)])
        expected = image_data_uri(
            self.env["ir.actions.report"].barcode(
                "QR",
                package._wms_label_qr_payload(),
                width=WMS_LABEL_QR_PIXELS,
                height=WMS_LABEL_QR_PIXELS,
            )
        )
        self.assertEqual(package._wms_label_qr_src(), expected)
        self.assertIn(expected, self._render(package))

    def test_accented_details_are_announced_as_utf8(self):
        """Odoo 20's QWeb barcode widget prints a non-ASCII value as text, and
        UTF-8 bytes without their ECI designator read as another character set
        in some readers: an accented code carries ECI 26, then its UTF-8."""
        owner = self.env["res.partner"].create({"name": "Société Générale des Pêches"})
        product = self.env["product.product"].create(
            {"name": "Crème fraîche", "default_code": "QR-C", "is_storable": True}
        )
        package = self._package("PAL-QR-004", [(product, 2.0, None)], owner=owner)
        payload = package._wms_label_qr_payload()
        self.assertIn("Client: Société Générale des Pêches", payload)
        expected = image_data_uri(
            createBarcodeDrawing(
                "QR",
                value=[QRECI(26), QR8bitByte(payload.encode("utf-8"))],
                format="png",
                width=WMS_LABEL_QR_PIXELS,
                height=WMS_LABEL_QR_PIXELS,
                barBorder=4,
            ).asString("png")
        )
        self.assertEqual(package._wms_label_qr_src(), expected)
        self.assertIn(expected, self._render(package))

    def test_accented_payload_filling_a_qr_version_prints(self):
        """An accented code whose UTF-8 bytes would fill a QR version but for
        the 8 bits of the ECI designator: reportlab chose that version without
        them and raised "code length overflow" (client sheets A.2, A.6)."""

        def bytes_filling(version):
            """Payload bytes that fill `version` at level L when only the
            modes (4 + 4 bits) and the byte count are counted, not the ECI
            designator's 8 bits: one byte more than the version holds."""
            capacity = 8 * sum(
                block.dataCount
                for block in QRRSBlock.getRSBlocks(version, QRErrorCorrectLevel.L)
            )
            length_bits = 8 if version < 10 else 16
            return (capacity - 4 - 4 - length_bits) // 8

        owner = self.env["res.partner"].create({"name": "Société des Pêches"})
        package = self._package("PAL-QR-008", [(self.product, 3.0, self.lot_1)], owner=owner)
        size = len(package._wms_label_qr_payload().encode("utf-8"))
        target = next(
            bytes_filling(version)
            for version in range(1, 40)
            if bytes_filling(version) >= size
        )
        owner.name += "e" * (target - size)
        payload = package._wms_label_qr_payload()
        self.assertFalse(payload.isascii())
        self.assertEqual(len(payload.encode("utf-8")), target, "the payload fills its version")
        src = package._wms_label_qr_src()
        self.assertTrue(src.startswith("data:image/png;base64,"))
        self.assertIn(src, self._render(package))

    def test_template_without_qr_prints_none(self):
        self.env["wms.label.template"].create(
            {"name": "No QR", "partner_id": self.owner.id, "show_qr": False}
        )
        package = self._package("PAL-QR-006", [(self.product, 1.0, self.lot_1)])
        self.assertNotIn(package._wms_label_qr_src(), self._render(package))

    def test_a_scan_of_the_qr_code_reads_the_pallet_reference(self):
        package = self._package("PAL-QR-007", [(self.product, 4.0, self.lot_1)])
        payload = package._wms_label_qr_payload()
        read = self.Package._wms_label_qr_reference
        self.assertEqual(read(payload), "PAL-QR-007", "the whole code, as a camera reads it")
        self.assertEqual(read(payload.replace("\n", "\r\n")), "PAL-QR-007")
        # A scanner set up as a keyboard sends each line as a scan of its own.
        self.assertEqual(read("PAL-QR-007"), "PAL-QR-007")
        for detail in payload.split("\n")[1:]:
            self.assertEqual(read(detail), "", "a detail line alone reads as nothing")

    def test_any_other_scan_reads_unchanged(self):
        read = self.Package._wms_label_qr_reference
        self.assertEqual(read("8411322222568"), "8411322222568")
        self.assertEqual(read("LOT: 12"), "LOT: 12", "only the label keys")
        self.assertEqual(
            read("first line\nsecond line"),
            "first line\nsecond line",
            "a code of several lines that is not a label QR code",
        )

    def test_print_action_follows_the_batch_wizard_order(self):
        packages = self.Package
        for name in ("PAL-QR-B", "PAL-QR-C", "PAL-QR-A"):
            packages |= self._package(name, [(self.product, 1.0, self.lot_1)])
        stock_user = self.env["res.users"].create(
            {
                "name": "QR label printer",
                "login": "qr_label_printer",
                "group_ids": [Command.set([self.env.ref("stock.group_stock_user").id])],
            }
        )
        wizards_before = self.env["wms.package.label.print.wizard"].search_count([])
        action = packages.with_user(stock_user)._wms_action_print_labels()
        expected = self.env["wms.package.label.print.wizard"].create(
            {"package_ids": [Command.set(packages.ids)]}
        )._sorted_package_ids()
        self.assertEqual(action["type"], "ir.actions.report")
        self.assertEqual(action["report_name"], self.report.report_name)
        self.assertEqual(action["context"]["active_ids"], expected)
        self.assertEqual(
            self.env["wms.package.label.print.wizard"].search_count([]),
            wizards_before + 1,
            "printing saves no wizard: only the expectation above created one",
        )
        self.assertFalse(self.Package._wms_action_print_labels(), "nothing to print")

    def test_no_row_stacks_full_width_columns(self):
        """wkhtmltopdf does not wrap a Bootstrap row: a second full-width column
        of the same row prints off the page. Replay of 1 November 2026: under
        the logo, the mention, the address and the QR code were missing from
        the PDF while the HTML carried them."""
        package = self._package("PAL-QR-007", [(self.product, 1.0, self.lot_1)])
        tree = lxml_html.fromstring(self._render(package))
        has_class = "contains(concat(' ', normalize-space(@class), ' '), ' %s ')"
        block = tree.xpath("//div[%s]" % (has_class % "wms_institutional_block"))
        self.assertEqual(len(block), 1, "the institutional block is rendered")
        self.assertIn("Stocké et géré par", block[0].text_content())
        self.assertTrue(
            block[0].xpath(".//img[@src=$src]", src=package._wms_label_qr_src()),
            "the QR code sits in the institutional block",
        )
        for row in tree.xpath("//div[%s]" % (has_class % "row")):
            full_width = row.xpath("./div[%s]" % (has_class % "col-12"))
            self.assertLessEqual(
                len(full_width),
                1,
                "a row holds at most one full-width column: wkhtmltopdf prints "
                "the next ones off the page",
            )


@tagged("post_install", "-at_install")
class TestPalletLabelQrScan(TransactionCase):
    """On the scan screen (`stock_barcodes`, extended by `wms_scan_enforce`),
    the QR code finds the same pallet as the barcode. Skipped when
    `wms_scan_enforce` is not installed in this registry."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.scan_available = bool(
            cls.env["ir.module.module"].search_count(
                [("name", "=", "wms_scan_enforce"), ("state", "=", "installed")]
            )
        )
        if not cls.scan_available:
            return
        cls.stock_loc = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "QR scan client"})
        product_vals = {
            "name": "QR scan article",
            "default_code": "QR-S",
            "is_storable": True,
            "tracking": "lot",
        }
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            # A storable article needs its sanitary category once wms_onssa_ma
            # is installed, as in production.
            product_vals["wms_zone_category_id"] = (
                cls.env["wms.zone.category"].create({"name": "QR scan", "code": "QR_SCAN"}).id
            )
        cls.product = cls.env["product.product"].create(product_vals)
        cls.lot = cls.env["stock.lot"].create(
            {"name": "QR-SCAN-LOT", "product_id": cls.product.id}
        )
        cls.package = cls.env["stock.package"].create({"name": "PAL-QR-SCAN"})
        cls.env["stock.quant"].create(
            {
                "product_id": cls.product.id,
                "location_id": cls.stock_loc.id,
                "quantity": 20.0,
                "package_id": cls.package.id,
                "owner_id": cls.owner.id,
                "lot_id": cls.lot.id,
            }
        )
        cls.picker = cls.env["res.users"].create(
            {
                "name": "QR scan picker",
                "login": "qr_scan_picker",
                "group_ids": [
                    Command.set(
                        [
                            cls.env.ref("stock.group_stock_user").id,
                            cls.env.ref("stock.group_tracking_lot").id,
                            cls.env.ref("stock.group_production_lot").id,
                        ]
                    )
                ],
            }
        )
        # The shipping screen, as wms_scan_enforce sets it on outgoing types.
        cls.option_group = cls.env.ref("stock_barcodes.stock_barcodes_option_group_picking_out")

    def setUp(self):
        super().setUp()
        if not self.scan_available:
            self.skipTest("wms_scan_enforce is not installed in this registry")

    def _scan(self, barcode):
        """Scan as the web client does: the onchange, then the hidden button."""
        wizard = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .create(
                {
                    "option_group_id": self.option_group.id,
                    "step": 1,
                    "location_id": self.stock_loc.id,
                }
            )
        )
        wizard._barcode_scanned = barcode
        wizard._on_barcode_scanned()
        wizard.dummy_on_barcode_scanned()
        return wizard

    def test_qr_code_finds_the_same_pallet_as_the_barcode(self):
        by_barcode = self._scan(self.package.name)
        self.assertEqual(by_barcode.package_id, self.package, "the barcode reads as before")
        by_qr = self._scan(self.package._wms_label_qr_payload())
        self.assertEqual(by_qr.package_id, self.package)
        self.assertEqual(by_qr.barcode, self.package.name)
        for field in ("product_id", "lot_id", "owner_id"):
            self.assertEqual(by_qr[field], by_barcode[field], field)

    def test_detail_lines_read_alone_are_left_unread(self):
        """A scanner set up as a keyboard sends the QR code line by line: the
        first line finds the pallet, the details neither fail nor fill."""
        for detail in self.package._wms_label_qr_payload().split("\n")[1:]:
            wizard = self._scan(detail)
            self.assertFalse(wizard.barcode, detail)
            self.assertNotEqual(wizard.message_type, "not_found", detail)
            self.assertFalse(wizard.package_id, detail)
            self.assertFalse(wizard.product_id, detail)
