# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from datetime import date, datetime

from odoo.tests import Form, TransactionCase, tagged

FNC1 = "\x1d"
# GTIN-14 of the EAN-13 5901234123457, 4006381333931, 7612345678900 and 5901234123464.
GTIN_FLOUR = "05901234123457"
GTIN_SALT = "04006381333931"
GTIN_VIAL = "07612345678900"
GTIN_BUTTER = "05901234123464"


@tagged("post_install", "-at_install")
class TestStockBarcodesGs1(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids = [(4, cls.env.ref("stock.group_production_lot").id)]
        cls.env.company.nomenclature_id = cls.env.ref(
            "barcodes_gs1_nomenclature.default_gs1_nomenclature"
        )
        product = cls.env["product.product"]
        cls.flour = product.create(
            {
                "name": "Flour",
                "is_storable": True,
                "tracking": "lot",
                "use_expiration_date": True,
                "barcode": "5901234123457",
            }
        )
        cls.salt = product.create(
            {
                "name": "Salt",
                "is_storable": True,
                "uom_id": cls.env.ref("uom.product_uom_gram").id,
                "barcode": "4006381333931",
            }
        )
        # An ordinary EAN-13 that the GS1 nomenclature alone would read as the lot 12345678907.
        cls.sugar = product.create(
            {"name": "Sugar", "is_storable": True, "barcode": "1012345678907"}
        )
        cls.vial = product.create(
            {
                "name": "Vial",
                "is_storable": True,
                "tracking": "serial",
                "barcode": "7612345678900",
            }
        )
        cls.butter = product.create(
            {
                "name": "Butter",
                "is_storable": True,
                "uom_id": cls.env.ref("uom.product_uom_kgm").id,
                "barcode": "5901234123464",
            }
        )
        option_group = cls.env["stock.barcodes.option.group"].create(
            {
                "name": "Receipt with GS1 labels",
                "create_lot": True,
                "option_ids": [
                    cls._option(1, "Location", "location_id", filled_default=True),
                    cls._option(2, "Product", "product_id", to_scan=True),
                    cls._option(2, "Lot", "lot_id", to_scan=True),
                    cls._option(3, "Location Dest", "location_dest_id", filled_default=True),
                    cls._option(4, "Quantity", "product_qty"),
                ],
            }
        )
        picking_type = cls.env.ref("stock.picking_type_in")
        picking_type.barcode_option_group_id = option_group
        supplier = cls.env.ref("stock.stock_location_suppliers")
        stock = picking_type.default_location_dest_id
        cls.receipt = cls.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": supplier.id,
                "location_dest_id": stock.id,
                "move_ids": [
                    (0, 0, cls._move(cls.flour, 50, supplier, stock)),
                    (0, 0, cls._move(cls.salt, 20000, supplier, stock)),
                    (0, 0, cls._move(cls.sugar, 5, supplier, stock)),
                    (0, 0, cls._move(cls.vial, 3, supplier, stock)),
                    (0, 0, cls._move(cls.butter, 50, supplier, stock)),
                ],
            }
        )
        cls.receipt.action_confirm()

    @classmethod
    def _option(cls, step, name, field_name, to_scan=False, filled_default=False):
        return (
            0,
            0,
            {
                "step": step,
                "name": name,
                "field_name": field_name,
                "to_scan": to_scan,
                "filled_default": filled_default,
                "required": True,
                "clean_after_done": field_name in ("product_id", "product_qty"),
            },
        )

    @classmethod
    def _move(cls, product, quantity, source, destination):
        return {
            "product_id": product.id,
            "product_uom_qty": quantity,
            "uom_id": product.uom_id.id,
            "location_id": source.id,
            "location_dest_id": destination.id,
        }

    def _wizard(self, tz="UTC"):
        action = self.receipt.action_barcode_scan()
        wizard = self.env["wiz.stock.barcodes.read.picking"].browse(action["res_id"])
        return wizard.with_context(tz=tz)

    def _scan(self, wizard, code):
        wizard._barcode_scanned = code
        wizard._on_barcode_scanned()
        wizard.dummy_on_barcode_scanned()

    def _lines(self, product):
        return self.receipt.move_line_ids.filtered(
            lambda line: line.product_id == product and line.barcode_scanned
        )

    def _lot_named(self, name):
        return self.env["stock.lot"].search([("name", "=", name)])

    def _manual_confirm(self):
        self.receipt.picking_type_id.barcode_option_group_id.is_manual_confirm = True

    def test_label_fills_product_lot_expiry_and_quantity(self):
        """CM-6: the four elements of the label land on the receipt line."""
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}1726123110L123{FNC1}3012")
        line = self._lines(self.flour)
        self.assertEqual(len(line), 1)
        self.assertEqual(line.lot_id.name, "L123")
        self.assertEqual(line.qty_picked, 12)
        self.assertEqual(line.lot_id.expiration_date, datetime(2026, 12, 31))
        self.assertEqual(line.expiration_date, datetime(2026, 12, 31))

    def test_lot_and_expiry_after_the_product(self):
        """GPA-7.1.1: (17)261231(10)L123 read after the product fills lot L123 and its expiry."""
        wizard = self._wizard()
        self._scan(wizard, "5901234123457")
        self.assertEqual(wizard.product_id, self.flour)
        self.assertFalse(self._lines(self.flour))
        self._scan(wizard, "1726123110L123")
        line = self._lines(self.flour)
        self.assertEqual(line.lot_id.name, "L123")
        self.assertEqual(line.lot_id.expiration_date.date(), date(2026, 12, 31))
        self.assertEqual(line.qty_picked, 1)

    def test_ordinary_code_reads_as_before(self):
        """An EAN-13 starting with 10 is the product it names, not a lot."""
        wizard = self._wizard()
        self._scan(wizard, "1012345678907")
        self.assertEqual(self._lines(self.sugar).qty_picked, 1)

    def test_without_gs1_nomenclature_nothing_changes(self):
        self.env.company.nomenclature_id = self.env.ref("barcodes.default_barcode_nomenclature")
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}1726123110L123")
        self.assertFalse(wizard.product_id)
        self.assertFalse(self.env["stock.lot"].search([("name", "=", "L123")]))

    def test_label_quantity_converted_to_the_product_unit(self):
        """(3102)001250 is 12.50 kg: 12,500 g for a product kept in grams."""
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_SALT}3102001250")
        self.assertEqual(self._lines(self.salt).qty_picked, 12500)

    def test_label_quantity_in_another_kind_of_unit_is_refused(self):
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}10L9{FNC1}3102001250")
        self.assertEqual(wizard.message_type, "more_match")
        self.assertFalse(self._lines(self.flour))
        self.assertFalse(self.env["stock.lot"].search([("name", "=", "L9")]))

    def test_existing_lot_with_another_expiry_is_refused(self):
        lot = self.env["stock.lot"].create(
            {
                "name": "L777",
                "product_id": self.flour.id,
                "expiration_date": datetime(2026, 11, 30),
            }
        )
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}1726123110L777")
        self.assertEqual(wizard.message_type, "more_match")
        self.assertFalse(self._lines(self.flour))
        self.assertEqual(lot.expiration_date, datetime(2026, 11, 30))

    def test_existing_lot_without_expiry_is_refused(self):
        """The label date cannot reach an existing lot that has none: the scan stops, the lot
        unchanged, and nothing is received by confirming the screen as it is."""
        lot = self.env["stock.lot"].create({"name": "L778", "product_id": self.flour.id})
        lot.expiration_date = False
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}1726123110L778{FNC1}3012")
        self.assertEqual(wizard.message_type, "more_match")
        self.assertFalse(wizard.action_confirm())
        self.assertFalse(self._lines(self.flour))
        self.assertFalse(lot.expiration_date)

    def test_refused_label_leaves_no_quantity_to_confirm(self):
        """A label refused after its product leaves the screen in manual entry without a
        quantity: confirming receives nothing until a quantity is typed in."""
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}10L9{FNC1}3102001250")
        self.assertEqual(wizard.message_type, "more_match")
        self.assertEqual(wizard.product_id, self.flour)
        self.assertFalse(wizard.product_qty)
        self.assertTrue(wizard.manual_entry)
        self.assertFalse(wizard.action_confirm())
        self.assertFalse(self._lines(self.flour))
        self.assertFalse(self._lot_named("L9"))
        wizard.product_qty = 4
        self.assertTrue(wizard.action_confirm())
        line = self._lines(self.flour)
        self.assertEqual(line.qty_picked, 4)
        self.assertEqual(line.lot_id.name, "L9")

    def test_label_cleared_after_each_confirmation(self):
        """The label date and lot go with the confirmation of the line, also when the screen
        keeps its values for a line still pending."""
        self.receipt.picking_type_id.barcode_option_group_id.write(
            {"barcode_guided_mode": "guided", "keep_screen_values": True}
        )
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}1726123110L300{FNC1}3012")
        line = self._lines(self.flour)
        self.assertEqual(line.lot_id.name, "L300")
        self.assertEqual(line.lot_id.expiration_date, datetime(2026, 12, 31))
        self.assertFalse(wizard.qs_gs1_expiration_date)
        self.assertFalse(wizard.qs_gs1_lot_name)

    def test_label_quantity_of_zero_is_refused(self):
        """A zero on the label stops the scan: stock_barcodes would confirm one unit."""
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}10L50{FNC1}300")
        self.assertEqual(wizard.message_type, "more_match")
        self.assertFalse(self._lines(self.flour))
        self.assertFalse(self._lot_named("L50"))

    def test_existing_lot_scanned_after_the_label_is_checked_at_confirmation(self):
        """Before a manual confirmation, an existing lot scanned after a label without lot is
        refused when it expires on another day than the label."""
        self._manual_confirm()
        lot = self.env["stock.lot"].create(
            {
                "name": "L777",
                "product_id": self.flour.id,
                "expiration_date": datetime(2026, 11, 30),
            }
        )
        wizard = self._wizard()
        self._scan(wizard, "5901234123457")
        self._scan(wizard, "172612313012")
        self.assertEqual(wizard.qs_gs1_expiration_date, date(2026, 12, 31))
        self._scan(wizard, "L777")
        self.assertEqual(wizard.lot_id, lot)
        self.assertFalse(wizard.action_confirm())
        self.assertEqual(wizard.message_type, "more_match")
        self.assertFalse(self._lines(self.flour))
        self.assertEqual(lot.expiration_date, datetime(2026, 11, 30))

    def test_existing_lot_typed_by_name_after_the_label_is_checked_at_confirmation(self):
        """The date check bears on the lot the confirmation keeps: an existing lot typed by its
        name, which stock_barcodes finds by name, is refused when it expires on another day
        than the label (cycle-1 finding of task 287)."""
        self._manual_confirm()
        lot = self.env["stock.lot"].create(
            {
                "name": "L83",
                "product_id": self.flour.id,
                "expiration_date": datetime(2026, 11, 30),
            }
        )
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}172612313012")
        self.assertEqual(wizard.qs_gs1_expiration_date, date(2026, 12, 31))
        wizard.lot_id = False
        wizard.lot_name = "L83"
        self.assertFalse(wizard.action_confirm())
        self.assertEqual(wizard.message_type, "more_match")
        self.assertFalse(self._lines(self.flour))
        self.assertEqual(lot.expiration_date, datetime(2026, 11, 30))

    def test_label_refused_on_its_product_leaves_the_screen_as_it_was(self):
        """A label refused on its product changes nothing on the screen: the date, lot and
        quantity of the label before stay, and its lot still guards the confirmation (cycle-1
        finding of task 287; pilot decision of 30/10)."""
        self._manual_confirm()
        self.receipt.picking_type_id.barcode_option_group_id.ignore_filled_fields = True
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}1726123110L81{FNC1}3012")
        self.assertEqual(wizard.qs_gs1_lot_name, "L81")
        self._scan(wizard, f"01{GTIN_FLOUR}10L82{FNC1}3013")
        self.assertEqual(wizard.message_type, "not_found")
        self.assertEqual(wizard.qs_gs1_lot_name, "L81")
        self.assertEqual(wizard.qs_gs1_expiration_date, date(2026, 12, 31))
        self.assertEqual(wizard.lot_id.name or wizard.lot_name, "L81")
        self.assertEqual(wizard.product_qty, 12)
        wizard.lot_id = False
        wizard.lot_name = "L82"
        self.assertFalse(wizard.action_confirm())
        self.assertEqual(wizard.message_type, "more_match")
        self.assertFalse(self._lines(self.flour))
        self.assertFalse(self._lot_named("L82"))

    def test_another_lot_than_the_label_is_refused_at_confirmation(self):
        """The label date belongs to the label's lot: another lot entered before a manual
        confirmation is refused; the label's lot is created with the label date."""
        self._manual_confirm()
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}1726123110L200{FNC1}3012")
        self.assertFalse(self._lines(self.flour))
        wizard.lot_name = "L201"
        self.assertFalse(wizard.action_confirm())
        self.assertEqual(wizard.message_type, "more_match")
        self.assertFalse(self._lot_named("L201"))
        wizard.lot_name = "L200"
        self.assertTrue(wizard.action_confirm())
        line = self._lines(self.flour)
        self.assertEqual(line.lot_id.name, "L200")
        self.assertEqual(line.lot_id.expiration_date, datetime(2026, 12, 31))

    def test_label_date_leaves_with_its_product(self):
        """The label's date and lot never reach another product, chosen by hand after the
        Clean product button or in its place: the screen drops them (reviews of tasks 269 and
        276)."""
        self._manual_confirm()
        self.vial.use_expiration_date = True
        for clean in (True, False):
            wizard = self._wizard()
            self._scan(wizard, f"01{GTIN_FLOUR}1726123110SN{clean}{FNC1}3012")
            self.assertEqual(wizard.qs_gs1_expiration_date, date(2026, 12, 31), clean)
            self.assertEqual(wizard.lot_name, f"SN{clean}", clean)
            if clean:
                wizard.action_clean_product()
                self.assertFalse(wizard.qs_gs1_expiration_date, clean)
                self.assertFalse(wizard.lot_name, clean)
            wizard.product_id = self.vial
            self.assertFalse(wizard.qs_gs1_expiration_date, clean)
            self.assertFalse(wizard.qs_gs1_lot_name, clean)
            self.assertFalse(wizard.lot_name, clean)
            wizard.lot_name = f"V{clean}"
            wizard.product_qty = 1
            self.assertTrue(wizard.action_confirm(), clean)
            self.assertFalse(self._lot_named(f"SN{clean}"), clean)
            lot = self._lot_named(f"V{clean}")
            self.assertEqual(lot.product_id, self.vial, clean)
            self.assertNotEqual(lot.expiration_date, datetime(2026, 12, 31), clean)

    def test_product_chosen_in_the_form_drops_the_label(self):
        """A product chosen by hand drops the label's date and lot at once, before the screen
        is written (review of task 276)."""
        self._manual_confirm()
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}1726123110L65{FNC1}3012")
        wizard.action_add_scan_manual()
        form = Form(wizard)
        self.assertEqual(form.qs_gs1_expiration_date, "2026-12-31")
        self.assertEqual(form.lot_name, "L65")
        form.product_id = self.vial
        self.assertFalse(form.qs_gs1_expiration_date)
        self.assertFalse(form.lot_name)

    def test_label_passes_the_screen_gates(self):
        """The product and the lot of a label pass the gates of a single scan of their field: a
        field the screen does not scan, or a required field with a value when the screen
        ignores filled fields, stops the label (review of task 276)."""
        group = self.receipt.picking_type_id.barcode_option_group_id
        options = {option.field_name: option for option in group.option_ids}
        options["product_id"].to_scan = False
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}10L66{FNC1}3012")
        self.assertEqual(wizard.message_type, "not_found")
        self.assertFalse(wizard.product_id)
        options["product_id"].to_scan = True
        options["lot_id"].to_scan = False
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}10L67{FNC1}3012")
        self.assertEqual(wizard.message_type, "not_found")
        self.assertFalse(wizard.product_qty)
        self.assertTrue(wizard.manual_entry)
        options["lot_id"].to_scan = True
        self._manual_confirm()
        group.ignore_filled_fields = True
        wizard = self._wizard()
        self._scan(wizard, "1012345678907")
        self.assertEqual(wizard.product_id, self.sugar)
        self._scan(wizard, f"01{GTIN_FLOUR}10L68{FNC1}3012")
        self.assertEqual(wizard.message_type, "not_found")
        self.assertEqual(wizard.product_id, self.sugar)
        self.assertFalse(self._lines(self.flour))
        for name in ("L66", "L67", "L68"):
            self.assertFalse(self._lot_named(name), name)

    def test_two_values_of_one_element_are_refused(self):
        """Two quantities, or two expiry dates, that differ on one label stop the scan."""
        for code, lot_name in (
            (f"01{GTIN_FLOUR}10L60{FNC1}3012{FNC1}3013", "L60"),
            (f"01{GTIN_FLOUR}172612311726113010L61", "L61"),
        ):
            wizard = self._wizard()
            self._scan(wizard, code)
            self.assertEqual(wizard.message_type, "more_match", code)
            self.assertFalse(self._lines(self.flour), code)
            self.assertFalse(self._lot_named(lot_name), code)

    def test_label_with_two_counts_holds_the_screen_quantity(self):
        """A label refused for two values of one element leaves the screen in manual entry
        without a quantity: the unit of the product scanned before is not received (review of
        task 276)."""
        self._manual_confirm()
        wizard = self._wizard()
        self._scan(wizard, "1012345678907")
        self.assertEqual(wizard.product_id, self.sugar)
        self.assertEqual(wizard.product_qty, 1)
        self._scan(wizard, f"01{GTIN_FLOUR}3012{FNC1}3013")
        self.assertEqual(wizard.message_type, "more_match")
        self.assertFalse(wizard.product_qty)
        self.assertTrue(wizard.manual_entry)
        self.assertFalse(wizard.action_confirm())
        self.assertFalse(self._lines(self.sugar))

    def test_label_given_again_with_another_product_is_dropped(self):
        """A write that changes the product drops the label's date and lot, even when it gives
        them again (review of task 276)."""
        self._manual_confirm()
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}1726123110L64{FNC1}3012")
        self.assertEqual(wizard.qs_gs1_lot_name, "L64")
        wizard.write(
            {
                "product_id": self.vial.id,
                "qs_gs1_expiration_date": wizard.qs_gs1_expiration_date,
                "qs_gs1_lot_name": wizard.qs_gs1_lot_name,
            }
        )
        self.assertEqual(wizard.product_id, self.vial)
        self.assertFalse(wizard.qs_gs1_expiration_date)
        self.assertFalse(wizard.qs_gs1_lot_name)

    def test_lot_element_chosen_for_the_product(self):
        """A label may carry a batch and a serial number: the product's tracking chooses."""
        self._scan(self._wizard(), f"01{GTIN_VIAL}10B1{FNC1}21SN1")
        self.assertEqual(self._lines(self.vial).lot_id.name, "SN1")
        self._scan(self._wizard(), f"01{GTIN_FLOUR}10L70{FNC1}21SN9{FNC1}3012")
        line = self._lines(self.flour)
        self.assertEqual(line.lot_id.name, "L70")
        self.assertEqual(line.qty_picked, 12)

    def test_label_lot_replaces_another_lot_of_the_screen(self):
        """The label's lot wins over a different lot on the screen, with or without expiry
        dates: the confirmation creates it, or takes the existing one, and the lot of the screen
        is left unchanged (review of task 276, cycle 3)."""
        self.flour.use_expiration_date = False
        self._manual_confirm()
        lot_pa = self.env["stock.lot"].create({"name": "PA", "product_id": self.flour.id})
        lot_pc = self.env["stock.lot"].create({"name": "PC", "product_id": self.flour.id})
        for label_lot in ("PB", "PC"):
            wizard = self._wizard()
            self._scan(wizard, "5901234123457")
            wizard.lot_id = lot_pa
            self._scan(wizard, f"01{GTIN_FLOUR}10{label_lot}{FNC1}3012")
            self.assertNotEqual(wizard.lot_id, lot_pa, label_lot)
            self.assertTrue(wizard.action_confirm(), (label_lot, wizard.message, wizard.lot_name))
            lines = self._lines(self.flour).filtered(
                lambda move_line, name=label_lot: move_line.lot_id.name == name
            )
            self.assertEqual(lines.qty_picked, 12, label_lot)
        self.assertEqual(self._lot_named("PC"), lot_pc)
        self.assertFalse(
            self.receipt.move_line_ids.filtered(lambda move_line: move_line.lot_id == lot_pa)
        )

    def test_lot_chosen_after_the_label_is_refused_without_dates(self):
        """The label's lot wins also for a product without expiry dates: another lot chosen
        after the label is refused at a manual confirmation, and the label's lot is received
        once it is back on the screen (review of task 283, cycle 1)."""
        self.flour.use_expiration_date = False
        self._manual_confirm()
        lot_pa = self.env["stock.lot"].create({"name": "PA", "product_id": self.flour.id})
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}10PB{FNC1}3012")
        wizard.lot_id = lot_pa
        self.assertFalse(wizard.action_confirm())
        self.assertEqual(wizard.message_type, "more_match")
        self.assertFalse(self._lines(self.flour))
        wizard.lot_id = False
        wizard.lot_name = "PB"
        self.assertTrue(wizard.action_confirm(), wizard.message)
        line = self._lines(self.flour)
        self.assertEqual(line.lot_id.name, "PB")
        self.assertEqual(line.qty_picked, 12)

    def test_label_quantities_are_compared_exactly_in_one_unit(self):
        """Two quantities of one label agree only in one unit and exactly as read, digits and
        decimal position: 1.0000 kg and 1.00001 kg differ. A weight in kilograms and in pounds
        is refused whatever its values, 4.54 kg with 10.00 lb as 45,674.9 kg with 100,696 lb
        (cycle-4 finding of task 283); its quantity is entered by hand. 1.0000 kg and 1.00 kg
        agree (pilot decision of 30/10 at 15 h 29)."""
        for code, units in (
            (f"01{GTIN_BUTTER}31040100003105100001", False),
            (f"01{GTIN_BUTTER}31020004543202001000", True),
            (f"01{GTIN_BUTTER}31014567493200100696", True),
        ):
            wizard = self._wizard()
            self._scan(wizard, code)
            self.assertEqual(wizard.message_type, "more_match", code)
            self.assertEqual("several units (kg, lb)" in wizard.message, units, code)
            self.assertFalse(wizard.product_qty, code)
            self.assertTrue(wizard.manual_entry, code)
            self.assertFalse(self._lines(self.butter), code)
        self._scan(self._wizard(), f"01{GTIN_BUTTER}31040100003102000100")
        self.assertEqual(self._lines(self.butter).qty_picked, 1)

    def test_expiry_starts_the_label_day_in_the_user_timezone(self):
        wizard = self._wizard(tz="Asia/Tokyo")
        self._scan(wizard, f"01{GTIN_FLOUR}1726123110L124{FNC1}302")
        lot = self._lines(self.flour).lot_id
        self.assertEqual(lot.expiration_date, datetime(2026, 12, 30, 15, 0))

    def test_inventory_settings_choose_the_company_nomenclature(self):
        default = self.env.ref("barcodes.default_barcode_nomenclature")
        settings = self.env["res.config.settings"].create(
            {"qs_barcode_nomenclature_id": default.id}
        )
        settings.execute()
        self.assertEqual(self.env.company.nomenclature_id, default)

    # Invariant 8 (restart of task 250): day 00 is the last day of the month, and an
    # impossible date never raises out of the scan.

    def test_label_day_00_is_the_last_day_of_the_month(self):
        self._scan(self._wizard(), f"01{GTIN_FLOUR}1726020010L400{FNC1}3012")
        line = self._lines(self.flour)
        self.assertEqual(line.lot_id.name, "L400")
        self.assertEqual(line.lot_id.expiration_date, datetime(2026, 2, 28))

    def test_label_with_an_impossible_month_reads_as_an_ordinary_code(self):
        """(17)261300: month 13 with day 00, which Odoo parses outside its own error handler
        (ValueError, not ValidationError)."""
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_FLOUR}1726130010L401{FNC1}3012")
        self.assertEqual(wizard.message_type, "not_found")
        self.assertFalse(self._lines(self.flour))
        self.assertFalse(self._lot_named("L401"))

    # Invariant 9 (restart of task 250): a label quantity that converts to nothing is refused.

    def test_label_quantity_without_a_unit_is_refused(self):
        """A quantity rule without a unit: 12 is not taken as 12 g of salt. The screen waits
        in manual entry, without a quantity."""
        self.env.ref("barcodes_gs1_nomenclature.barcode_rule_gs1_30").associated_uom_id = False
        wizard = self._wizard()
        self._scan(wizard, f"01{GTIN_SALT}3012")
        self.assertEqual(wizard.message_type, "more_match")
        self.assertEqual(wizard.product_id, self.salt)
        self.assertFalse(wizard.product_qty)
        self.assertTrue(wizard.manual_entry)
        self.assertFalse(wizard.action_confirm())
        self.assertFalse(self._lines(self.salt))

    def test_label_with_a_count_and_a_weight_is_refused(self):
        """(30)12 and (3102)001250 on salt kept in grams: a count and a weight are two units,
        so the label stops although its weight would convert; a count rule without a unit
        stops it alike. The screen waits in manual entry, without a quantity (review of task
        269)."""
        rule_30 = self.env.ref("barcodes_gs1_nomenclature.barcode_rule_gs1_30")
        for rule_unit in (rule_30.associated_uom_id, False):
            rule_30.associated_uom_id = rule_unit
            wizard = self._wizard()
            self._scan(wizard, f"01{GTIN_SALT}3012{FNC1}3102001250")
            self.assertEqual(wizard.message_type, "more_match", rule_unit)
            self.assertEqual(wizard.product_id, self.salt, rule_unit)
            self.assertFalse(wizard.product_qty, rule_unit)
            self.assertTrue(wizard.manual_entry, rule_unit)
            self.assertFalse(wizard.action_confirm(), rule_unit)
            self.assertFalse(self._lines(self.salt), rule_unit)
