# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""TASK-086 — FLOW-097 : the 24 filtering dimensions actually filter
or group (INV-138).

Every fixture below deliberately uses only fields declared by wms_dashboard's
own hard dependencies — none of them come from an optional module
(wms_reception_control, wms_location_engine, wms_onssa_ma are all absent from
this suite's install set) — proving the "cas limite" of the Test
Requirements (a dimension on a field the source module does not provide
must never crash the view/install) is met by construction rather than by a
guarded fallback: no dimension here depends on anything not already in the
manifest.
"""
from datetime import date, datetime

from odoo.tests.common import TransactionCase

from .common import wms_category_vals, wms_product_category_vals


class TestDashboardDimensionsBase(TransactionCase):
    """Shared fixture: two owners, one complete pallet each, one incomplete
    pallet, an incoming and an outgoing picking, one occupancy record, and
    one zone derogation."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env

        cls.owner_alpha = env["res.partner"].create({"name": "Dashboard Alpha"})
        cls.owner_gamma = env["res.partner"].create({"name": "Dashboard Gamma"})

        cls.category = env["wms.zone.category"].create(
            wms_category_vals(env, "Chambre Froide DB", "TEST_DB_CHAMBRE")
        )
        cls.product = env["product.product"].create(
            {
                "name": "Article Dashboard",
                "is_storable": True,
                **wms_product_category_vals(env, cls.category),
            }
        )
        cls.dimension = env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock_loc = env.ref("stock.stock_location_stock")

        cls.loc_a = env["stock.location"].create(
            {
                "name": "Chambre A - Rayon R1",
                "usage": "internal",
                "location_id": cls.stock_loc.location_id.id,
                "row": "R1",
                "corridor": "A",
            }
        )

        # ------------------------------------------------------------ #
        # Complete pallet (Alpha) : lot, DLC, location/row, not open.
        # ------------------------------------------------------------ #
        cls.package_complete = env["stock.package"].create({"name": "PACK-DB-COMPLETE"})
        env["stock.quant"].create(
            {
                "product_id": cls.product.id,
                "location_id": cls.loc_a.id,
                "quantity": 40.0,
                "package_id": cls.package_complete.id,
            }
        )
        cls.pallet_complete = env["wms.pallet"].create(
            {
                "owner_id": cls.owner_alpha.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": 40,
                "dimension_id": cls.dimension.id,
                "reception_datetime": datetime(2026, 8, 1, 8, 0, 0),
                "package_id": cls.package_complete.id,
                "state": "stored",
            }
        )
        cls.lot = env["stock.lot"].create({"name": "LOT-DB-1", "product_id": cls.product.id})
        env["wms.pallet.lot"].create(
            {
                "pallet_id": cls.pallet_complete.id,
                "lot_id": cls.lot.id,
                "expiry_date": date(2026, 12, 31),
                "carton_qty": 40,
            }
        )

        # ------------------------------------------------------------ #
        # Incomplete pallet (Alpha) : no lot line -> missing lot & DLC.
        # ------------------------------------------------------------ #
        cls.pallet_incomplete = env["wms.pallet"].create(
            {
                "owner_id": cls.owner_alpha.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": 20,
                "dimension_id": cls.dimension.id,
                "reception_datetime": datetime(2026, 8, 2, 8, 0, 0),
                "state": "draft",
            }
        )

        # ------------------------------------------------------------ #
        # Open pallet (Alpha).
        # ------------------------------------------------------------ #
        cls.pallet_open = env["wms.pallet"].create(
            {
                "owner_id": cls.owner_alpha.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": 10,
                "residual_carton_qty": 4,
                "is_open": True,
                "open_since": datetime(2026, 8, 3, 9, 0, 0),
                "opened_by_id": env.user.id,
                "dimension_id": cls.dimension.id,
                "reception_datetime": datetime(2026, 8, 3, 8, 0, 0),
                "state": "draft",
            }
        )

        # ------------------------------------------------------------ #
        # Gamma pallet — used only to prove cross-owner filters narrow.
        # ------------------------------------------------------------ #
        cls.pallet_gamma = env["wms.pallet"].create(
            {
                "owner_id": cls.owner_gamma.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": 5,
                "dimension_id": cls.dimension.id,
                "reception_datetime": datetime(2026, 8, 1, 8, 0, 0),
                "state": "draft",
            }
        )

        # ------------------------------------------------------------ #
        # Pickings : incoming (Bon d'entrée / véhicule entrée), outgoing
        # (BL / véhicule sortie / Bon de sortie).
        # ------------------------------------------------------------ #
        cls.request = env["wms.outbound.request"].create({"owner_id": cls.owner_alpha.id})
        cls.picking_in = env["stock.picking"].create(
            {
                "picking_type_id": env.ref("stock.picking_type_in").id,
                "location_id": env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": cls.stock_loc.id,
                "wms_vehicle_plate": "1-AAA-000",
                "wms_driver_name": "Karim",
            }
        )
        cls.picking_out = env["stock.picking"].create(
            {
                "picking_type_id": env.ref("stock.picking_type_out").id,
                "location_id": cls.stock_loc.id,
                "location_dest_id": env.ref("stock.stock_location_customers").id,
                "wms_vehicle_plate": "2-BBB-111",
                "wms_driver_name": "Said",
                "wms_outbound_request_id": cls.request.id,
            }
        )

        # ------------------------------------------------------------ #
        # Occupancy record : Contrat, Occupation, Dépassement forfait.
        # ------------------------------------------------------------ #
        cls.contract = env["contract.contract"].create(
            {
                "name": "Contrat Dashboard Alpha",
                "partner_id": cls.owner_alpha.id,
                "date_start": "2026-01-01",
            }
        )
        cls.occupancy = env["wms.occupancy.record"].create(
            {
                "owner_id": cls.owner_alpha.id,
                "contract_id": cls.contract.id,
                "record_datetime": datetime(2026, 8, 1, 10, 0, 0),
                "pallet_count": 1200,
                "threshold": 1000.0,
                "overrun_count": 200,
                "is_over_threshold": True,
            }
        )

        # ------------------------------------------------------------ #
        # Affectation exceptionnelle : zone derogation.
        # ------------------------------------------------------------ #
        cls.derogation = env["wms.zone.derogation"].create(
            {
                "location_id": cls.loc_a.id,
                "product_id": cls.product.id,
                "justification": "Test dashboard — affectation exceptionnelle",
                "user_id": env.user.id,
                "derogation_datetime": datetime(2026, 8, 4, 9, 0, 0),
            }
        )


class TestDashboard24Dimensions(TestDashboardDimensionsBase):
    """FLOW-097 : parametrized walk of the 24 dimensions."""

    def _check_date(self):
        found = self.env["wms.pallet"].search(
            [("reception_datetime", ">=", "2026-08-01 00:00:00"),
             ("reception_datetime", "<", "2026-08-02 00:00:00")]
        )
        self.assertIn(self.pallet_complete.id, found.ids)
        self.assertNotIn(self.pallet_open.id, found.ids)

    def _check_client(self):
        found = self.env["wms.pallet"].search([("owner_id", "=", self.owner_alpha.id)])
        self.assertIn(self.pallet_complete.id, found.ids)
        self.assertNotIn(self.pallet_gamma.id, found.ids)

    def _check_contrat(self):
        found = self.env["wms.occupancy.record"].search(
            [("contract_id", "=", self.contract.id)]
        )
        self.assertIn(self.occupancy.id, found.ids)

    def _check_bon_entree(self):
        found = self.env["stock.picking"].search(
            [("name", "ilike", self.picking_in.name), ("picking_type_code", "=", "incoming")]
        )
        self.assertIn(self.picking_in.id, found.ids)
        self.assertNotIn(self.picking_out.id, found.ids)

    def _check_bon_sortie(self):
        found = self.env["stock.picking"].search(
            [("wms_outbound_request_id", "=", self.request.id)]
        )
        self.assertIn(self.picking_out.id, found.ids)
        self.assertNotIn(self.picking_in.id, found.ids)

    def _check_bl(self):
        found = self.env["stock.picking"].search(
            [("name", "ilike", self.picking_out.name), ("picking_type_code", "=", "outgoing")]
        )
        self.assertIn(self.picking_out.id, found.ids)
        self.assertNotIn(self.picking_in.id, found.ids)

    def _check_article(self):
        found = self.env["wms.pallet"].search([("product_id", "=", self.product.id)])
        self.assertIn(self.pallet_complete.id, found.ids)

    def _check_lot(self):
        found = self.env["wms.pallet"].search([("lot_id", "=", self.lot.id)])
        self.assertIn(self.pallet_complete.id, found.ids)
        self.assertNotIn(self.pallet_incomplete.id, found.ids)

    def _check_dlc(self):
        found = self.env["wms.pallet"].search([("expiry_date", "=", "2026-12-31")])
        self.assertIn(self.pallet_complete.id, found.ids)

    def _check_palette(self):
        found = self.env["wms.pallet"].search([("name", "=", self.pallet_complete.name)])
        self.assertEqual(found.ids, [self.pallet_complete.id])

    def _check_cartons(self):
        found = self.env["wms.pallet"].search([("carton_qty", "=", 40)])
        self.assertIn(self.pallet_complete.id, found.ids)
        self.assertNotIn(self.pallet_open.id, found.ids)

    def _check_chambre(self):
        found = self.env["wms.pallet"].search(
            [("sanitary_category_id", "=", self.category.id)]
        )
        self.assertIn(self.pallet_complete.id, found.ids)

    def _check_rayon(self):
        found = self.env["wms.pallet"].search([("location_id.row", "ilike", "R1")])
        self.assertIn(self.pallet_complete.id, found.ids)

    def _check_emplacement(self):
        found = self.env["wms.pallet"].search([("location_id", "=", self.loc_a.id)])
        self.assertIn(self.pallet_complete.id, found.ids)

    def _check_vehicule_entree(self):
        found = self.env["stock.picking"].search(
            [("wms_vehicle_plate", "ilike", "1-AAA-000"), ("picking_type_code", "=", "incoming")]
        )
        self.assertIn(self.picking_in.id, found.ids)

    def _check_vehicule_sortie(self):
        found = self.env["stock.picking"].search(
            [("wms_vehicle_plate", "ilike", "2-BBB-111"), ("picking_type_code", "=", "outgoing")]
        )
        self.assertIn(self.picking_out.id, found.ids)

    def _check_entrees(self):
        found = self.env["stock.picking"].search([("picking_type_code", "=", "incoming")])
        self.assertIn(self.picking_in.id, found.ids)
        self.assertNotIn(self.picking_out.id, found.ids)

    def _check_sorties(self):
        found = self.env["stock.picking"].search([("picking_type_code", "=", "outgoing")])
        self.assertIn(self.picking_out.id, found.ids)
        self.assertNotIn(self.picking_in.id, found.ids)

    def _check_occupation(self):
        groups = self.env["wms.occupancy.record"]._read_group(
            [("owner_id", "=", self.owner_alpha.id)], ["owner_id"], ["pallet_count:sum"]
        )
        self.assertTrue(groups)
        self.assertEqual(groups[0][1], 1200)

    def _check_depassement_forfait(self):
        found = self.env["wms.occupancy.record"].search(
            [("is_over_threshold", "=", True)]
        )
        self.assertIn(self.occupancy.id, found.ids)

    def _check_palettes_entamees(self):
        found = self.env["wms.pallet"].search([("is_open", "=", True)])
        self.assertIn(self.pallet_open.id, found.ids)
        self.assertNotIn(self.pallet_complete.id, found.ids)

    def _check_dlc_manquantes(self):
        found = self.env["wms.pallet"].search(
            ["|", ("lot_line_ids", "=", False), ("lot_line_ids.expiry_date", "=", False)]
        )
        self.assertIn(self.pallet_incomplete.id, found.ids)
        self.assertNotIn(self.pallet_complete.id, found.ids)

    def _check_lots_manquants(self):
        found = self.env["wms.pallet"].search(
            ["|", ("lot_line_ids", "=", False), ("lot_line_ids.lot_id", "=", False)]
        )
        self.assertIn(self.pallet_incomplete.id, found.ids)
        self.assertNotIn(self.pallet_complete.id, found.ids)

    def _check_affectations_exceptionnelles(self):
        # is_flagged is a non-stored compute — not searchable in an ORM
        # domain, so the filter/groupby is built on the stored `state`
        # field instead ("active" == currently an open exceptional
        # assignment). The richer is_flagged reading is still available for
        # a form/kanban badge, just not as a search-view dimension.
        found = self.env["wms.zone.derogation"].search([("state", "=", "active")])
        self.assertIn(self.derogation.id, found.ids)
        self.assertTrue(self.derogation.is_flagged)

    def test_24_dimensions_filter_or_group(self):
        """The literal 24-name list, each proven to filter or group."""
        checks = {
            "Date": self._check_date,
            "Client": self._check_client,
            "Contrat": self._check_contrat,
            "Bon d'entrée": self._check_bon_entree,
            "Bon de sortie": self._check_bon_sortie,
            "BL": self._check_bl,
            "Article": self._check_article,
            "Lot": self._check_lot,
            "DLC": self._check_dlc,
            "Palette": self._check_palette,
            "Cartons": self._check_cartons,
            "Chambre": self._check_chambre,
            "Rayon": self._check_rayon,
            "Emplacement": self._check_emplacement,
            "Matriculation véhicule entrée": self._check_vehicule_entree,
            "Matriculation véhicule sortie": self._check_vehicule_sortie,
            "Entrées": self._check_entrees,
            "Sorties": self._check_sorties,
            "Occupation": self._check_occupation,
            "Dépassement forfait": self._check_depassement_forfait,
            "Palettes entamées": self._check_palettes_entamees,
            "DLC manquantes": self._check_dlc_manquantes,
            "Lots manquants": self._check_lots_manquants,
            "Affectations exceptionnelles": self._check_affectations_exceptionnelles,
        }
        self.assertEqual(len(checks), 24, "exactly 24 dimensions are expected")
        for name, check in checks.items():
            with self.subTest(dimension=name):
                check()

    def test_search_view_arches_reference_the_dimension_fields(self):
        """Structural check: the enriched search views declare the fields
        the dimension checks above actually query — catching drift between
        the view XML and this test's domains."""
        pallet_arch = self.env.ref(
            "wms_dashboard.view_wms_pallet_dashboard_search"
        ).arch
        for needle in (
            "owner_id", "product_id", "lot_id", "expiry_date", "carton_qty",
            "sanitary_category_id", "location_id", "reception_datetime",
            "is_open", "lot_line_ids",
        ):
            self.assertIn(needle, pallet_arch)

        picking_arch = self.env.ref(
            "wms_dashboard.view_stock_picking_dashboard_search"
        ).arch
        for needle in (
            "wms_outbound_request_id", "wms_vehicle_plate", "picking_type_code",
        ):
            self.assertIn(needle, picking_arch)

        occupancy_arch = self.env.ref(
            "wms_dashboard.view_wms_occupancy_dashboard_search"
        ).arch
        for needle in ("contract_id", "is_over_threshold", "pallet_count"):
            self.assertIn(needle, occupancy_arch)

    def test_empty_client_no_pallet_returns_empty_not_error(self):
        """Cas limite : client sans aucune palette -> vue vide, pas d'erreur."""
        lonely = self.env["res.partner"].create({"name": "Dashboard Lonely"})
        found = self.env["wms.pallet"].search([("owner_id", "=", lonely.id)])
        self.assertFalse(found)
        groups = self.env["wms.pallet"]._read_group(
            [("owner_id", "=", lonely.id)], ["owner_id"], ["carton_qty:sum"]
        )
        self.assertEqual(groups, [])
