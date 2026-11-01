# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'analyse des contrôles : des palettes qui s'additionnent, une température qui
n'est pas une mesure ; et la fiche mobile, avec sa feuille et son fil de discussion."""

from datetime import date, datetime

from lxml import etree

from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.wms_zone_constraint.tests.common import ActionAnalysis


@tagged("at_install", "-post_install")
class TestAnalysisViews(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client analyse"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Catégorie analyse", "code": "ANA_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article analyse",
                "default_code": "ANA-ART",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.chamber = cls.env["stock.location"].create(
            {
                "name": "Chambre analyse",
                "location_id": cls.env.ref("stock.stock_location_stock").id,
                "usage": "internal",
                "wms_zone_category_id": cls.category.id,
            }
        )

    def _control(self, day, pallets):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.warehouse0").in_type_id.id,
                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": self.env.ref("stock.stock_location_stock").id,
                "owner_id": self.owner.id,
            }
        )
        control = self.env["wms.reception.control"].create(
            {
                "picking_id": picking.id,
                "owner_id": self.owner.id,
                "arrival_datetime": datetime(2026, 5, day),
            }
        )
        for index in range(pallets):
            pallet = self.env["wms.pallet"].create(
                {
                    "owner_id": self.owner.id,
                    "product_id": self.product.id,
                    "sanitary_category_id": self.category.id,
                    "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "carton_qty": 10,
                    "declared_value": 100.0,
                }
            )
            lot = self.env["stock.lot"].create(
                {"name": "ANA-%s-%s" % (day, index), "product_id": self.product.id}
            )
            self.env["wms.reception.control.line"].create(
                {
                    "control_id": control.id,
                    "pallet_id": pallet.id,
                    "product_id": self.product.id,
                    "quantity": 10,
                    "uom_id": self.product.uom_id.id,
                    "carton_qty": 10,
                    "lot_id": lot.id,
                    "expiry_date": date(2027, 12, 31),
                    "validated_location_id": self.chamber.id,
                }
            )
        return control

    def test_pallets_add_up_and_the_temperature_is_no_measure(self):
        receptionist = new_test_user(
            self.env,
            login="analysis_receptionist",
            groups="base.group_user,stock.group_stock_user",
        )
        self._control(4, 2)
        self._control(12, 1)

        analysis = ActionAnalysis(
            self.env, "wms_reception_control.wms_reception_control_action", receptionist
        )

        self.assertEqual(analysis.modes, ["list", "form", "pivot", "graph"])
        # Ensemble exact : la température, Float écrit à 0 si absente, n'y est pas.
        self.assertEqual(
            analysis.measures("pivot"),
            {
                "announced_pallet_qty",
                "gap_pallet_qty",
                "received_pallet_qty",
            },
        )
        self.assertEqual(analysis.measures("graph"), analysis.measures("pivot"))
        domain = [("owner_id", "=", self.owner.id)]
        total = analysis.groups("pivot", domain)[3][0]
        self.assertEqual(total["__count"], 2)
        self.assertEqual(total["received_pallet_qty:sum"], 3)
        self.assertEqual(total["announced_pallet_qty:sum"], 0)
        self.assertEqual(total["gap_pallet_qty:sum"], -3)
        bar = analysis.groups("graph", domain)[0][0]
        self.assertEqual(bar["received_pallet_qty:sum"], 3)

    def test_the_mobile_form_has_its_sheet_and_its_thread(self):
        form = etree.fromstring(
            self.env.ref("wms_reception_control.wms_reception_control_mobile_form").arch
        )
        self.assertEqual(
            [node.tag for node in form.xpath("./*")], ["header", "sheet", "chatter"]
        )
        self.assertTrue(form.xpath("./sheet/field[@name='line_ids']"))
