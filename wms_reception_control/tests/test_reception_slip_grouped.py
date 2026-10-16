# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le bon d'entrée regroupé (task receipt-slip-grouped, 15 octobre 2026).

Comme le papier du client : une ligne par article, lot, DLC et nombre de
cartons par palette, avec le nombre de palettes et le code article client ;
l'en-tête porte le total colis / palettes et le volume total en m³.
"""

from datetime import date

from odoo.tests import TransactionCase, tagged

REPORT = "wms_reception_control.action_report_wms_reception_slip"


@tagged("post_install", "-at_install")
class TestReceptionSlipGrouped(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.in_type = cls.env.ref("stock.warehouse0").in_type_id
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "Grouped Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Grouped Category", "code": "GRP_CAT"}
        )
        cls.sardines = cls._product("Grouped Sardines", "GRP-SARD")
        cls.anchovies = cls._product("Grouped Anchovies", "GRP-ANCH")
        cls.euro = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.cube = cls.env["wms.pallet.dimension"].create(
            {
                "name": "Grouped 1 x 1 x 1.5",
                "length_mm": 1000,
                "width_mm": 1000,
                "height_mm": 1500,
            }
        )
        cls.expiry = date(2027, 12, 31)

    @classmethod
    def _product(cls, name, code):
        return cls.env["product.product"].create(
            {
                "name": name,
                "default_code": code,
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": cls.category.id,
            }
        )

    def setUp(self):
        super().setUp()
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
                "owner_id": self.owner.id,
            }
        )
        self.control = self.env["wms.reception.control"].create(
            {"picking_id": picking.id, "owner_id": self.owner.id}
        )
        self.lots = {}

    def _lot(self, product, name):
        key = (product, name)
        if key not in self.lots:
            self.lots[key] = self.env["stock.lot"].create(
                {"name": name, "product_id": product.id}
            )
        return self.lots[key]

    def _pallet(self, product, lot_name, cartons, code=False, dimension=None):
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": product.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": (dimension or self.euro).id,
                "carton_qty": cartons,
                "declared_value": 100.0,
                "client_product_code": code,
            }
        )
        self.env["wms.reception.control.line"].create(
            {
                "control_id": self.control.id,
                "pallet_id": pallet.id,
                "product_id": product.id,
                "quantity": cartons,
                "uom_id": product.uom_id.id,
                "carton_qty": cartons,
                "lot_id": self._lot(product, lot_name).id,
                "expiry_date": self.expiry,
            }
        )
        return pallet

    def _row(self, groups, product, cartons_per_pallet):
        rows = [
            group
            for group in groups
            if group["product"] == product
            and group["cartons_per_pallet"] == cartons_per_pallet
        ]
        self.assertEqual(len(rows), 1, rows)
        return rows[0]

    # ------------------------------------------------------------------
    # Le regroupement des lignes
    # ------------------------------------------------------------------

    def test_full_pallets_of_one_article_and_lot_make_one_row(self):
        self._pallet(self.sardines, "GRP-LOT-1", 40, code="CLI-SARD")
        self._pallet(self.sardines, "GRP-LOT-1", 40, code="CLI-SARD")
        groups = self.control._wms_slip_groups()
        self.assertEqual(len(groups), 1)
        row = groups[0]
        self.assertEqual(row["product"], self.sardines)
        self.assertEqual(row["lot"], self._lot(self.sardines, "GRP-LOT-1"))
        self.assertEqual(row["expiry_date"], self.expiry)
        self.assertEqual(row["carton_qty"], 80)
        self.assertEqual(row["pallet_count"], 2)
        self.assertEqual(row["client_product_code"], "CLI-SARD")

    def test_partial_pallet_is_its_own_row(self):
        self._pallet(self.sardines, "GRP-LOT-1", 40)
        self._pallet(self.sardines, "GRP-LOT-1", 40)
        self._pallet(self.sardines, "GRP-LOT-1", 25)
        groups = self.control._wms_slip_groups()
        self.assertEqual(len(groups), 2)
        full = self._row(groups, self.sardines, 40)
        partial = self._row(groups, self.sardines, 25)
        self.assertEqual((full["carton_qty"], full["pallet_count"]), (80, 2))
        self.assertEqual((partial["carton_qty"], partial["pallet_count"]), (25, 1))
        # Les cartons décroissants : la palette pleine avant l'entamée.
        self.assertEqual(groups, [full, partial])

    def test_rows_ordered_by_product_lot_then_cartons_descending(self):
        self._pallet(self.sardines, "GRP-LOT-2", 30)
        self._pallet(self.sardines, "GRP-LOT-1", 10)
        self._pallet(self.sardines, "GRP-LOT-1", 40)
        self._pallet(self.anchovies, "GRP-LOT-9", 5)
        groups = self.control._wms_slip_groups()
        self.assertEqual(
            [
                (group["product"], group["lot"].name, group["cartons_per_pallet"])
                for group in groups
            ],
            [
                (self.anchovies, "GRP-LOT-9", 5),
                (self.sardines, "GRP-LOT-1", 40),
                (self.sardines, "GRP-LOT-1", 10),
                (self.sardines, "GRP-LOT-2", 30),
            ],
        )

    def test_client_codes_split_rows(self):
        """Deux codes article client ne se fondent jamais dans une ligne."""
        self._pallet(self.sardines, "GRP-LOT-1", 40, code="CLI-02")
        self._pallet(self.sardines, "GRP-LOT-1", 40, code="CLI-01")
        self._pallet(self.sardines, "GRP-LOT-1", 40, code="CLI-02")
        self._pallet(self.sardines, "GRP-LOT-1", 40)
        self._pallet(self.anchovies, "GRP-LOT-9", 5)
        groups = self.control._wms_slip_groups()
        self.assertEqual(
            [
                (
                    group["product"],
                    group["client_product_code"],
                    group["pallet_count"],
                    group["carton_qty"],
                )
                for group in groups
            ],
            [
                (self.anchovies, "", 1, 5),
                (self.sardines, "", 1, 40),
                (self.sardines, "CLI-01", 1, 40),
                (self.sardines, "CLI-02", 2, 80),
            ],
        )

    def test_no_line_gives_no_row_and_no_volume(self):
        self.assertEqual(self.control._wms_slip_groups(), [])
        self.assertEqual(self.control._wms_slip_total_volume(), 0.0)

    # ------------------------------------------------------------------
    # Le volume total
    # ------------------------------------------------------------------

    def test_total_volume_sums_pallet_dimensions_in_cubic_metres(self):
        # Euro : 1,2 × 0,8 × 1,8 = 1,728 m³ ; cube : 1 × 1 × 1,5 = 1,5 m³.
        self._pallet(self.sardines, "GRP-LOT-1", 40)
        self._pallet(self.sardines, "GRP-LOT-1", 40, dimension=self.cube)
        self.assertEqual(self.control._wms_slip_total_volume(), 3.23)
        self._pallet(self.anchovies, "GRP-LOT-9", 5)
        self.assertEqual(self.control._wms_slip_total_volume(), 4.96)

    # ------------------------------------------------------------------
    # Le rendu
    # ------------------------------------------------------------------

    def _render(self, lang):
        if lang != "en_US":
            self.env["res.lang"]._activate_lang(lang)
            self.env["ir.module.module"]._load_module_terms(
                ["wms_reception_control"], [lang], overwrite=True
            )
        html, _type = (
            self.env["ir.actions.report"]
            .with_context(lang=lang)
            ._render_qweb_html(REPORT, self.control.ids)
        )
        return html.decode() if isinstance(html, bytes) else html

    def test_slip_renders_grouped_rows_and_volume(self):
        first = self._pallet(self.sardines, "GRP-LOT-1", 40, code="CLI-SARD")
        second = self._pallet(self.sardines, "GRP-LOT-1", 40, code="CLI-SARD")
        partial = self._pallet(self.sardines, "GRP-LOT-1", 25)
        html = self._render("en_US")
        for expected in (
            "Total cartons / pallets:",
            "105 / 3",
            "Total volume:",
            "5.18 m³",
            "Code",
            "Cartons/pallet",
            # Cartons par palette : 40 n'est ni un total ni un compte.
            ">40<",
            "[GRP-SARD] Grouped Sardines",
            "GRP-LOT-1",
            "CLI-SARD",
            "12/31/2027",
            ">80<",
            ">25<",
        ):
            self.assertIn(expected, html, expected)
        # Deux lignes regroupées, et non trois lignes par palette.
        self.assertEqual(html.count("[GRP-SARD] Grouped Sardines"), 2)
        for pallet in first | second | partial:
            self.assertNotIn(pallet.name, html, "les palettes restent dans Odoo")

    def test_slip_header_in_french(self):
        self._pallet(self.sardines, "GRP-LOT-1", 40)
        html = self._render("fr_FR")
        for expected in (
            "Nombre total colis / palettes :",
            "Volume total :",
            "Colis / palette",
        ):
            self.assertIn(expected, html, expected)
        self.assertNotIn("Total volume:", html)
