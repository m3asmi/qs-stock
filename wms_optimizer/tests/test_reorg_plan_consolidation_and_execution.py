# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Tests des crons de consolidation et de l'exécution d'un plan — TASK-080.

Couverture :
  Quotidien        : rayons à 20 %/15 %/30 % -> consolidation vers le rayon
                      déjà le plus rempli (celui que le moteur privilégie).
  Hebdomadaire     : client réparti sur plusieurs rayons -> regroupement
                      sur son rayon principal.
  Cas limite        : « Chambre 6 (préparation) » exclue de la consolidation.
  FLOW-085 (INV-124): un transfert de plan ne se facture jamais -- le
                      `Stock facturable` du client est identique avant/après
                      exécution, et seul un `stock.picking` interne est créé.
  INV-122           : les crons ne font jamais que proposer.
"""
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


@tagged("-at_install", "post_install")
class TestWmsReorgPlanConsolidationAndExecution(TransactionCase):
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
        cls.storage_cat = cls.env["stock.storage.category"].create(
            {"name": "Bac unitaire TASK-080 (bis)", "allow_new_product": "empty"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Poisson congelé TASK-080 (bis)",
                "is_storable": True,
                "wms_zone_category_id": cls.cat_pec.id,
            }
        )

    def _wms_chamber(self, code, chamber_type="storage"):
        return self.Location.create(
            {
                "name": "Chambre %s (test)" % code,
                "usage": "internal",
                "location_id": self.wh_stock.id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": code,
                "wms_chamber_type": chamber_type,
                "wms_wall_position": 999,
                "wms_zone_category_id": self.cat_pec.id,
            }
        )

    def _wms_zone(self, name, chamber=None):
        """Une zone vit sous sa chambre : Chambre -> Zone -> bacs.

        Une zone reste sa propre `zone_location_id` même imbriquée, ce qui
        laisse intacte la comparaison entre rayons d'une même chambre.
        """
        return self.Location.create(
            {
                "name": name,
                "usage": "internal",
                "location_id": (chamber or self.wh_stock).id,
                "is_zone": True,
            }
        )

    def _wms_bins(self, zone, chamber, count):
        vals_list = [
            {
                "name": "%s-P%04d" % (zone.name, i),
                "usage": "internal",
                "location_id": zone.id,
                "wms_depth_position": i,
                "storage_category_id": self.storage_cat.id,
            }
            for i in range(1, count + 1)
        ]
        return self.Location.create(vals_list)

    def _wms_occupy(self, bins, owner, product=None):
        product = product or self.product
        pallets = self.env["wms.pallet"]
        for bin_loc in bins:
            package = self.env["stock.package"].create(
                {"name": "PACK-TEST-%d" % bin_loc.id}
            )
            self.env["stock.quant"].create(
                {
                    "product_id": product.id,
                    "location_id": bin_loc.id,
                    "quantity": 1.0,
                    "package_id": package.id,
                    "owner_id": owner.id,
                }
            )
            pallets |= self.env["wms.pallet"].create(
                {
                    "owner_id": owner.id,
                    "product_id": product.id,
                    "sanitary_category_id": self.cat_pec.id,
                    "carton_qty": 1,
                    "dimension_id": self.dimension.id,
                    "package_id": package.id,
                }
            )
        return pallets

    # ------------------------------------------------------------------
    # Cron quotidien : consolidation de rayon
    # ------------------------------------------------------------------

    def test_daily_consolidation_saturates_fullest_compatible_zone(self):
        """R1:20 %, R2:15 %, R3:30 % -> R1 et R2 cèdent leurs palettes au
        rayon déjà le plus rempli (R3), jamais l'inverse."""
        owner = self.env["res.partner"].create({"name": "Client Daily TASK-080"})
        chamber = self._wms_chamber("TEST-DAILY")
        zone_r1, zone_r2, zone_r3 = (
            self._wms_zone("R1 (test)", chamber),
            self._wms_zone("R2 (test)", chamber),
            self._wms_zone("R3 (test)", chamber),
        )
        bins_r1 = self._wms_bins(zone_r1, chamber, 20)
        bins_r2 = self._wms_bins(zone_r2, chamber, 20)
        bins_r3 = self._wms_bins(zone_r3, chamber, 20)

        pallets_r1 = self._wms_occupy(bins_r1[:4], owner)  # 4/20 = 20 %
        pallets_r2 = self._wms_occupy(bins_r2[:3], owner)  # 3/20 = 15 %
        self._wms_occupy(bins_r3[:6], owner)  # 6/20 = 30 % -- rayon d'ancrage
        self.env.flush_all()

        plan = self.Plan.action_run_daily_consolidation()

        self.assertTrue(plan)
        self.assertEqual(plan.plan_type, "daily")
        # INV-122 : le cron ne fait jamais que proposer.
        self.assertEqual(plan.state, "proposed")
        self.assertEqual(len(plan.line_ids), 7)  # 4 (R1) + 3 (R2)
        for line in plan.line_ids:
            self.assertIn(line.pallet_id, pallets_r1 | pallets_r2)
            self.assertEqual(line.dest_location_id.zone_location_id, zone_r3)

    def test_preparation_chamber_excluded_from_daily_consolidation(self):
        """« Chambre 6 (préparation) » : zone de travail, jamais un candidat
        à la consolidation."""
        owner = self.env["res.partner"].create({"name": "Client Prep TASK-080"})
        chamber_prep = self._wms_chamber("TEST-PREP", chamber_type="preparation")
        zone_prep = self._wms_zone("Zone préparation (test)", chamber_prep)
        bins_prep = self._wms_bins(zone_prep, chamber_prep, 10)
        self._wms_occupy(bins_prep[:1], owner)  # 1/10 = 10 %, très sous le seuil
        self.env.flush_all()

        plan = self.Plan.action_run_daily_consolidation()

        # Aucune autre zone de stockage compatible n'existe dans ce test :
        # sans la garde 'storage', la palette de préparation serait le seul
        # candidat possible.
        self.assertFalse(plan)

    # ------------------------------------------------------------------
    # Cron hebdomadaire : regroupement client
    # ------------------------------------------------------------------

    def test_weekly_grouping_consolidates_scattered_owner(self):
        """Client réparti sur plusieurs rayons -> regroupement sur son
        rayon principal (celui qui héberge déjà le plus de ses palettes)."""
        owner = self.env["res.partner"].create({"name": "Client Beta TASK-080"})
        chamber = self._wms_chamber("TEST-WEEKLY")
        anchor_zone = self._wms_zone("Rayon principal (test)", chamber)
        scattered_zones = [
            self._wms_zone("Rayon dispersé %d (test)" % i, chamber)
            for i in range(1, 4)
        ]

        # 6 bacs : 2 déjà occupés par le client (rayon d'ancrage) + 4 libres
        # pour recevoir les 3 palettes dispersées.
        anchor_bins = self._wms_bins(anchor_zone, chamber, 6)
        self._wms_occupy(anchor_bins[:2], owner)  # rayon principal : 2 palettes

        scattered_pallets = self.env["wms.pallet"]
        for zone in scattered_zones:
            bins_ = self._wms_bins(zone, chamber, 1)
            scattered_pallets |= self._wms_occupy(bins_, owner)
        self.env.flush_all()

        plan = self.Plan.action_run_weekly_client_grouping()

        self.assertTrue(plan)
        self.assertEqual(plan.plan_type, "weekly")
        self.assertEqual(plan.state, "proposed")  # INV-122
        self.assertEqual(len(plan.line_ids), 3)
        for line in plan.line_ids:
            self.assertIn(line.pallet_id, scattered_pallets)
            self.assertEqual(line.dest_location_id.zone_location_id, anchor_zone)

    # ------------------------------------------------------------------
    # Plan encore ouvert : le passage suivant ne crée pas un plan de conflits
    # ------------------------------------------------------------------

    def _wms_daily_scene(self, code):
        """R1 à 20 % et R2 à 15 % cèdent leurs palettes à R3 (30 %)."""
        owner = self.env["res.partner"].create({"name": "Client %s" % code})
        chamber = self._wms_chamber(code)
        zones = [self._wms_zone("%s R%d (test)" % (code, i), chamber) for i in (1, 2, 3)]
        bins = [self._wms_bins(zone, chamber, 20) for zone in zones]
        self._wms_occupy(bins[0][:4], owner)
        self._wms_occupy(bins[1][:3], owner)
        self._wms_occupy(bins[2][:6], owner)
        self.env.flush_all()
        return owner, bins

    def test_second_daily_run_creates_no_conflict_only_plan(self):
        self._wms_daily_scene("TEST-CONFLICT-D")
        first = self.Plan.action_run_daily_consolidation()
        self.assertEqual(len(first.line_ids), 7)
        plan_count = self.Plan.search_count([])

        second = self.Plan.action_run_daily_consolidation()

        self.assertFalse(second)
        self.assertEqual(self.Plan.search_count([]), plan_count)

    def test_second_weekly_run_creates_no_conflict_only_plan(self):
        owner = self.env["res.partner"].create({"name": "Client Conflict W"})
        chamber = self._wms_chamber("TEST-CONFLICT-W")
        anchor_bins = self._wms_bins(self._wms_zone("W anchor (test)", chamber), chamber, 6)
        self._wms_occupy(anchor_bins[:2], owner)
        for i in (1, 2):
            zone = self._wms_zone("W scattered %d (test)" % i, chamber)
            self._wms_occupy(self._wms_bins(zone, chamber, 1), owner)
        self.env.flush_all()
        self.assertEqual(len(self.Plan.action_run_weekly_client_grouping().line_ids), 2)
        plan_count = self.Plan.search_count([])

        self.assertFalse(self.Plan.action_run_weekly_client_grouping())
        self.assertEqual(self.Plan.search_count([]), plan_count)

    def test_run_with_a_move_keeps_its_conflict_lines(self):
        """Une palette nouvelle à déplacer : le plan est créé et montre
        toujours les conflits des palettes déjà engagées."""
        owner, bins = self._wms_daily_scene("TEST-CONFLICT-M")
        self.Plan.action_run_daily_consolidation()
        new_pallet = self._wms_occupy(bins[1][3:4], owner)  # R2 : 4/20 = 20 %
        self.env.flush_all()

        plan = self.Plan.action_run_daily_consolidation()

        self.assertEqual(len(plan.line_ids), 8)
        moves = plan.line_ids.filtered("dest_location_id")
        self.assertEqual(moves.pallet_id, new_pallet)
        for line in plan.line_ids - moves:
            self.assertIn("Conflit", line.reason)

    # ------------------------------------------------------------------
    # FLOW-085 / INV-124 — Un transfert de plan ne se facture jamais
    # ------------------------------------------------------------------

    def test_flow_085_execution_is_internal_transfer_only(self):
        """Exécuter un plan ne produit qu'un ``stock.picking`` interne :
        aucune facture, et la quantité totale du client est inchangée."""
        owner = self.env["res.partner"].create({"name": "Client Billing TASK-080"})
        chamber_a = self._wms_chamber("TEST-BILL-A")
        chamber_b = self._wms_chamber("TEST-BILL-B")
        zone_a = self._wms_zone("Zone A (test)", chamber_a)
        zone_b = self._wms_zone("Zone B (test)", chamber_b)
        bins_a = self._wms_bins(zone_a, chamber_a, 1)
        bins_b = self._wms_bins(zone_b, chamber_b, 1)
        pallets = self._wms_occupy(bins_a, owner)
        pallet = pallets[0]
        self.env.flush_all()

        qty_before = sum(
            self.env["stock.quant"]
            .search([("owner_id", "=", owner.id)])
            .mapped("quantity")
        )
        # `account` n'est pas une dépendance de ce module (aucune nouvelle
        # dépendance externe, module_map) : garde d'installation, comme pour
        # `wms_zone_category_id` ailleurs dans la suite wms.
        has_account = "account.move" in self.env
        account_move_count_before = (
            self.env["account.move"].search_count([]) if has_account else 0
        )

        wizard = self.env["wms.reorg.release.room.wizard"].create(
            {"chamber_id": chamber_a.id}
        )
        action = wizard.action_generate_plan()
        plan = self.env[action["res_model"]].browse(action["res_id"])
        self.assertEqual(len(plan.line_ids), 1)
        line = plan.line_ids[0]
        self.assertEqual(line.dest_location_id, bins_b)

        # Ordre d'état obligatoire : impossible d'exécuter sans accepter.
        with self.assertRaises(UserError):
            plan.action_execute()

        plan.action_accept()
        picking = plan.action_execute()

        self.assertEqual(plan.state, "in_progress")
        self.assertEqual(picking.picking_type_id.code, "internal")
        self.assertEqual(len(picking.move_ids), 1)

        picking.with_context(skip_backorder=True).button_validate()

        self.assertEqual(picking.state, "done")
        plan.action_mark_done()
        self.assertEqual(plan.state, "done")
        self.assertEqual(line.state, "done")

        pallet.invalidate_recordset()
        self.assertEqual(pallet.location_id, bins_b)

        qty_after = sum(
            self.env["stock.quant"]
            .search([("owner_id", "=", owner.id)])
            .mapped("quantity")
        )
        account_move_count_after = (
            self.env["account.move"].search_count([]) if has_account else 0
        )

        # INV-124 : aucune facture, aucun effet sur le Stock facturable --
        # seule la localisation a changé, la quantité totale du client est
        # rigoureusement identique.
        self.assertEqual(account_move_count_before, account_move_count_after)
        self.assertEqual(qty_before, qty_after)
