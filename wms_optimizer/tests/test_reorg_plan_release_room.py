# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Tests du mode « libérer une chambre » — TASK-080.

Couverture :
  FLOW-084 : libération de C1 -> plan de 50 lignes vers des destinations
             compatibles, ordre de transfert, état 'proposed'.
  INV-122  : un plan est toujours proposé, jamais exécuté automatiquement.
  INV-123  : toute destination proposée vient du Location proposal engine.
  Cas limites : aucune destination possible (plan partiel, jamais inventé),
  palette réservée (exclue), deux plans concurrents sur la même palette,
  plafond de lignes par plan (borné, troncage explicite).
"""
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_optimizer.models.wms_reorg_plan import WmsReorgPlan


@tagged("-at_install", "post_install")
class TestWmsReorgPlanReleaseRoom(TransactionCase):
    """Scénario chiffré : C1 à 50/1000, C2 à 850/1000.

    Seul le nombre de palettes à reloger (50) et la disponibilité de
    destinations en nombre suffisant sont significatifs pour ce test : la
    capacité totale de 1000 n'est pas répliquée littéralement en bacs de
    test (1000 emplacements par chambre, pour un résultat identique, aurait
    un coût de test prohibitif sans rien prouver de plus).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Location = cls.env["stock.location"]
        cls.Plan = cls.env["wms.reorg.plan"]
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.wh_stock = warehouse.lot_stock_id

        # wms_onssa_ma n'est pas une dépendance : sans lui, une catégorie propre.
        cls.cat_pec = cls.env.ref(
            "wms_onssa_ma.cat_pec_congeles", raise_if_not_found=False
        ) or cls.env["wms.zone.category"].create(
            {"name": "Produits de la pêche congelés", "code": "PEC_CONGELES"}
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")

        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Alpha TASK-080"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Poisson congelé TASK-080",
                "is_storable": True,
                "wms_zone_category_id": cls.cat_pec.id,
            }
        )

        # Une seule catégorie « bac unitaire » (allow_new_product=empty) :
        # sans catégorie de stockage déclarée, `_check_can_be_used` ne
        # rejette jamais un bac déjà occupé (stock/models/stock_location.py,
        # `_check_can_be_used`), et nos destinations libres ne seraient plus
        # distinguables des bacs déjà pris.
        cls.storage_cat = cls.env["stock.storage.category"].create(
            {"name": "Bac unitaire TASK-080", "allow_new_product": "empty"}
        )

        cls.chamber_c1 = cls._wms_chamber("TEST-C1", "Chambre C1 (test)")
        cls.chamber_c2 = cls._wms_chamber("TEST-C2", "Chambre C2 (test)")

        # Les zones vivent sous leur chambre : Chambre -> Zone -> bacs.
        cls.zone_c1 = cls.Location.create(
            {
                "name": "Zone C1 (test)",
                "usage": "internal",
                "location_id": cls.chamber_c1.id,
                "is_zone": True,
            }
        )
        cls.zone_c2 = cls.Location.create(
            {
                "name": "Zone C2 (test)",
                "usage": "internal",
                "location_id": cls.chamber_c2.id,
                "is_zone": True,
            }
        )

        cls.c1_bins = cls._wms_create_bins(cls.zone_c1, cls.chamber_c1, 50)
        cls.c2_bins = cls._wms_create_bins(cls.zone_c2, cls.chamber_c2, 60)

        # C1 : 50/1000 -- ici 50 bacs occupés sur 50 (chambre pleine).
        cls.c1_pallets = cls._wms_occupy_bins(cls.c1_bins, cls.product, cls.owner)
        # C2 : 850/1000 -- ici entièrement libre (60 bacs) : largement
        # suffisant pour recevoir les 50 palettes évacuées de C1.

        cls.env.flush_all()

    @classmethod
    def _wms_chamber(cls, code, name, wall=999, category=None, parent=None):
        """Une chambre est un emplacement-zone : les bacs naissent dessous."""
        return cls.Location.create(
            {
                "name": name,
                "usage": "internal",
                "location_id": (parent or cls.wh_stock).id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": code,
                "wms_chamber_type": "storage",
                "wms_wall_position": wall,
                "wms_zone_category_id": (category or cls.cat_pec).id,
            }
        )

    @classmethod
    def _wms_create_bins(cls, zone, chamber, count):
        vals_list = [
            {
                "name": "%s-P%04d" % (zone.name, i),
                "usage": "internal",
                "location_id": zone.id,
                "wms_depth_position": i,
                "storage_category_id": cls.storage_cat.id,
            }
            for i in range(1, count + 1)
        ]
        return cls.Location.create(vals_list)

    @classmethod
    def _wms_occupy_bins(cls, bins, product, owner, carton_qty=1.0, category=None):
        # La catégorie sanitaire de la palette doit suivre celle du produit
        # passé en paramètre -- jamais un `cls.cat_pec` figé, sans quoi un
        # produit délibérément d'une AUTRE catégorie (cas limite « aucune
        # destination compatible ») se verrait quand même résolu en
        # PEC_CONGELES par `_wms_resolve_sanitary_category` (qui préfère
        # `pallet.sanitary_category_id` au produit), et trouverait des
        # destinations qui ne devraient pas exister.
        category = category or product.wms_zone_category_id or cls.cat_pec
        pallets = cls.env["wms.pallet"]
        for bin_loc in bins:
            package = cls.env["stock.package"].create(
                {"name": "PACK-TEST-%d" % bin_loc.id}
            )
            cls.env["stock.quant"].create(
                {
                    "product_id": product.id,
                    "location_id": bin_loc.id,
                    "quantity": carton_qty,
                    "package_id": package.id,
                    "owner_id": owner.id,
                }
            )
            pallets |= cls.env["wms.pallet"].create(
                {
                    "owner_id": owner.id,
                    "product_id": product.id,
                    "sanitary_category_id": category.id,
                    "carton_qty": int(carton_qty),
                    "dimension_id": cls.dimension.id,
                    "package_id": package.id,
                }
            )
        return pallets

    def _wms_release_wizard(self, chamber):
        wizard = self.env["wms.reorg.release.room.wizard"].create(
            {"chamber_id": chamber.id}
        )
        action = wizard.action_generate_plan()
        return self.env[action["res_model"]].browse(action["res_id"])

    # ------------------------------------------------------------------
    # FLOW-084 — Libérer une chambre
    # ------------------------------------------------------------------

    def test_flow_084_release_room_produces_50_lines(self):
        """Libération de C1 -> plan de 50 lignes vers des destinations
        compatibles et disponibles, état 'proposed' (INV-122)."""
        # Un autre entrepôt offre 60 bacs compatibles et libres, que le moteur
        # classe devant ceux de C2 (plus profonds) : une réorganisation reste
        # dans l'entrepôt de la palette, ils ne doivent pas compter.
        neighbour = self.env["stock.warehouse"].create(
            {"name": "Entrepôt voisin (test)", "code": "ANX"}
        )
        chamber_anx = self._wms_chamber(
            "TEST-ANX", "Chambre voisine (test)", parent=neighbour.lot_stock_id
        )
        zone_anx = self.Location.create(
            {
                "name": "Zone voisine (test)",
                "usage": "internal",
                "location_id": chamber_anx.id,
                "is_zone": True,
            }
        )
        self._wms_create_bins(zone_anx, chamber_anx, 60).write({"posy": 9})
        self.env.flush_all()

        plan = self._wms_release_wizard(self.chamber_c1)

        self.assertEqual(plan.plan_type, "release_room")
        self.assertEqual(plan.room_id, self.chamber_c1)
        # INV-122 : un plan naît toujours proposé, jamais exécuté.
        self.assertEqual(plan.state, "proposed")
        self.assertEqual(len(plan.line_ids), 50)
        self.assertEqual(plan.unresolved_line_count, 0)

        engine = self.env["wms.location.engine"]
        dest_ids = set()
        for line in plan.line_ids:
            self.assertIn(line.pallet_id, self.c1_pallets)
            self.assertEqual(line.source_location_id.wms_chamber_id, self.chamber_c1)
            self.assertTrue(line.dest_location_id)
            self.assertEqual(
                line.dest_location_id.wms_chamber_id, self.chamber_c2,
            )
            # INV-123 : la destination retenue est une destination que le
            # moteur proposerait encore aujourd'hui pour cette palette
            # (rien n'a bougé physiquement entre temps), interrogé comme le
            # plan l'interroge : dans l'entrepôt de la palette.
            suggestions = engine.with_context(
                wms_warehouse_id=line.source_location_id.warehouse_id.id
            ).suggest_locations(line.pallet_id, limit=60)
            self.assertIn(line.dest_location_id, suggestions)
            self.assertEqual(line.state, "proposed")
            dest_ids.add(line.dest_location_id.id)

        # Chaque bac de destination ne reçoit qu'une seule palette.
        self.assertEqual(len(dest_ids), 50)

    def test_flow_084_no_compatible_destination_is_partial_not_invented(self):
        """Chemin d'erreur du FLOW-084 : sans destination compatible, la
        ligne le dit explicitement -- jamais une destination inventée."""
        # Chambre isolée : seule chambre de sa catégorie sanitaire, sans
        # aucune autre destination compatible dans l'entrepôt.
        # Incompatible avec toutes les autres catégories (wms_zone_constraint) :
        # l'isolement ne dépend pas de la règle sanitaire de wms_onssa_ma.
        others = self.env["wms.zone.category"].search([])
        cat_isolated = self.env["wms.zone.category"].create(
            {
                "name": "Catégorie isolée TASK-080",
                "code": "ISOLEE-080",
                "incompatible_category_ids": [Command.set(others.ids)],
            }
        )
        chamber_isolated = self._wms_chamber(
            "TEST-ISO", "Chambre isolée (test)", wall=5, category=cat_isolated
        )
        zone_isolated = self.Location.create(
            {
                "name": "Zone isolée (test)",
                "usage": "internal",
                "location_id": chamber_isolated.id,
                "is_zone": True,
            }
        )
        bins = self._wms_create_bins(zone_isolated, chamber_isolated, 1)
        product_isolated = self.env["product.product"].create(
            {
                "name": "Article isolé TASK-080",
                "is_storable": True,
                "wms_zone_category_id": cat_isolated.id,
            }
        )
        self._wms_occupy_bins(bins, product_isolated, self.owner)
        self.env.flush_all()

        plan = self._wms_release_wizard(chamber_isolated)

        self.assertEqual(len(plan.line_ids), 1)
        line = plan.line_ids[0]
        self.assertFalse(line.dest_location_id)
        self.assertEqual(line.state, "unresolved")
        self.assertTrue(line.reason)
        self.assertEqual(plan.unresolved_line_count, 1)

    def test_reserved_pallet_is_excluded_from_plan(self):
        """« Palette réservée par une préparation en cours » : exclue du
        plan -- on ne déplace pas ce qui va sortir."""
        pallet = self.c1_pallets[0]
        self.env["stock.quant"].search(
            [("package_id", "=", pallet.package_id.id)]
        ).write({"reserved_quantity": 1.0})

        plan = self._wms_release_wizard(self.chamber_c1)

        self.assertNotIn(pallet, plan.line_ids.mapped("pallet_id"))
        self.assertEqual(len(plan.line_ids), 49)

    def test_concurrent_plan_on_same_pallet_is_detected(self):
        """« Deux plans concurrents sur la même palette » : le second
        détecte le conflit et l'affiche, sans proposer un second mouvement
        sur une palette déjà engagée."""
        first_plan = self._wms_release_wizard(self.chamber_c1)
        self.assertEqual(first_plan.state, "proposed")

        second_plan = self._wms_release_wizard(self.chamber_c1)

        conflict_lines = second_plan.line_ids.filtered(
            lambda line: not line.dest_location_id
        )
        self.assertEqual(len(conflict_lines), 50)
        for line in conflict_lines:
            self.assertIn("Conflit", line.reason)

    def test_max_lines_per_plan_is_bounded_and_explicit(self):
        """Le cron/l'assistant reste borné : au-delà du plafond, le plan est
        tronqué et le dit explicitement (jamais un plan tronqué en
        silence)."""
        with patch.object(WmsReorgPlan, "_WMS_MAX_LINES_PER_PLAN", 5):
            plan = self._wms_release_wizard(self.chamber_c1)

        self.assertEqual(len(plan.line_ids), 5)
        self.assertTrue(plan.note)

    def test_no_pallets_in_chamber_raises(self):
        """Chambre déjà vide : rien à générer, message explicite."""
        empty_chamber = self._wms_chamber(
            "TEST-EMPTY", "Chambre vide (test)", wall=5
        )
        wizard = self.env["wms.reorg.release.room.wizard"].create(
            {"chamber_id": empty_chamber.id}
        )
        with self.assertRaises(UserError):
            wizard.action_generate_plan()
