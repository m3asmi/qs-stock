# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase


class TestWmsScanEnforce(TransactionCase):
    """
    Tests for wms_scan_enforce: outgoing scan-blocking gate on picking validation.

    Test-first contract:
    - Failing test written first (gate blocks when unscanned lines present).
    - Implementation makes it pass.
    - Regression tests confirm non-outgoing flows are unaffected.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.picking_type_out = cls.env["stock.picking.type"].search(
            [
                ("warehouse_id", "=", cls.warehouse.id),
                ("code", "=", "outgoing"),
            ],
            limit=1,
        )
        cls.picking_type_in = cls.env["stock.picking.type"].search(
            [
                ("warehouse_id", "=", cls.warehouse.id),
                ("code", "=", "incoming"),
            ],
            limit=1,
        )
        product_vals = {
            "name": "Scan Test Product",
            "type": "consu",
            "is_storable": True,
        }
        # `wms_onssa_ma` refuse toute marchandise stockable sans catégorie
        # sanitaire dès la création. Il n'est pas une dépendance de ce module,
        # mais TASK-083 en a rapproché l'ordre de chargement : la garde suit
        # le patron du correctif TASK-066 sur les modules frères.
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            category_vals = {"name": "PEC Scan Enforce"}
            if "code" in cls.env["wms.zone.category"]._fields:
                category_vals["code"] = "TEST_083_SCAN"
            product_vals["wms_zone_category_id"] = (
                cls.env["wms.zone.category"].create(category_vals).id
            )
        cls.product = cls.env["product.product"].create(product_vals)
        cls.client = cls.env["res.partner"].create({"name": "Client Scan Enforce"})
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        # Isolate these scan-gate unit tests from any tier-validation config
        # present in the deployment DB. stock_picking_tier_validation (a hard
        # dependency) lets a deployment attach tier definitions to picking types;
        # when one matches, button_validate() raises "Reviews pending" before the
        # scan gate is reached, which is deployment data — not behavior under test
        # here. Deactivating the definitions (rolled back at class teardown) keeps
        # the gate logic isolated.
        cls.env["tier.definition"].search(
            [("model", "=", "stock.picking")]
        ).write({"active": False})

    def _create_outgoing_picking(self, qty=1.0):
        """Helper: create a confirmed+assigned outgoing picking with one move line."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock_location.id,
                "location_dest_id": self.customer_location.id,
                "partner_id": self.client.id,
                "owner_id": self.client.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": qty,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.stock_location.id,
                            "location_dest_id": self.customer_location.id,
                        },
                    )
                ],
            }
        )
        return picking

    def _wms_declared_value_vals(self):
        """Valeur déclarée, uniquement là où le champ existe.

        `wms_reception_valuation` exige une valeur positive sur toute réception
        et, depuis TASK-067, la contrainte est réévaluée dès la sortie de
        `draft`. Ce module n'en dépend pas : le champ n'existe qu'en installation
        combinée, d'où la garde.
        """
        if "wms_valeur_declaree" not in self.env["stock.picking"]._fields:
            return {}
        return {"wms_valeur_declaree": 1000.0}

    def _create_incoming_picking(self, qty=1.0):
        """Helper: create an incoming picking."""
        picking = self.env["stock.picking"].create(
            {
                **self._wms_declared_value_vals(),
                "picking_type_id": self.picking_type_in.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.stock_location.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": qty,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier_location.id,
                            "location_dest_id": self.stock_location.id,
                        },
                    )
                ],
            }
        )
        return picking

    # ------------------------------------------------------------------
    # Prerequisite: receive stock so outgoing pickings can be assigned
    # ------------------------------------------------------------------
    def _receive_stock(self, qty=5.0):
        """Poser le stock directement, sans passer par une réception.

        Ces tests mesurent la garde de scan à la *sortie* ; le stock n'en est
        que le décor. Le constituer par une réception validée le rendait
        tributaire de toutes les gardes d'entrée des modules frères — valeur
        déclarée (`wms_reception_valuation`), fiche de contrôle physique
        (`wms_reception_control`) — dont l'ordre de chargement a changé avec
        les dépendances de TASK-083. `_update_available_quantity` pose le
        quant sans transfert : le décor cesse de dépendre d'un flux qui
        n'est pas sous test.
        """
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock_location, qty, owner_id=self.client
        )

    # ------------------------------------------------------------------
    # Test 1 (initially failing): gate blocks when lines unscanned
    # ------------------------------------------------------------------
    def test_outgoing_gated_blocks_when_unscanned(self):
        """FLOW-006 : une ligne restée `pending` refuse la validation, en nommant l'article.

        Outgoing picking with wms_scan_required=True and an unscanned move line
        must raise UserError on button_validate(), and the message must name
        the product left unscanned — the guard does not claim more than that
        (a zero-quantity line is ignored elsewhere; a line rescanned by hand
        after correction still counts as scanned).
        """
        self._receive_stock(qty=2.0)
        self.picking_type_out.wms_scan_required = True
        picking = self._create_outgoing_picking(qty=1.0)
        picking.action_confirm()
        picking.action_assign()
        # Ensure at least one move line exists with quantity_product_uom > 0
        self.assertTrue(
            picking.move_line_ids,
            "Expected move lines to be created after action_assign()",
        )
        # Lines are in 'pending' scan state (quantity=0 initially, quantity_product_uom>0)
        for ml in picking.move_line_ids:
            self.assertEqual(
                ml.barcode_scan_state,
                "pending",
                "Move line should be in pending scan state before scanning",
            )
        with self.assertRaises(UserError) as ctx:
            picking.button_validate()
        self.assertIn(
            picking.name,
            str(ctx.exception),
            "UserError must mention the picking name",
        )
        self.assertIn(
            self.product.display_name,
            str(ctx.exception),
            "FLOW-006 : le message doit nommer l'article resté non scanné",
        )

    def test_outgoing_gated_refuses_a_desktop_pick_without_scan(self):
        """Une ligne cochée « prélevée » depuis le bureau, sans scan, est
        refusée à la sortie : l'état de scan d'OCA 18.0 la dit « faite »
        (sa quantité prélevée couvre la réservation), la règle lit le scan."""
        self._receive_stock(qty=2.0)
        self.picking_type_out.wms_scan_required = True
        picking = self._create_outgoing_picking(qty=1.0)
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.picked = True
        self.assertFalse(any(picking.move_line_ids.mapped("barcode_scanned")))
        with self.assertRaises(UserError) as ctx:
            picking.button_validate()
        self.assertIn(self.product.display_name, str(ctx.exception))
        self.assertNotEqual(picking.state, "done")

    def test_outgoing_gated_refuses_an_unreserved_desktop_pick(self):
        """Une ligne sans réservation dont la prise est posée au bureau sort à
        la validation (``stock_move_line_qty_picked`` recopie la prise dans la
        quantité) : sans scan, elle est refusée comme une ligne réservée."""
        self._receive_stock(qty=2.0)
        self.picking_type_out.wms_scan_required = True
        picking = self._create_outgoing_picking(qty=1.0)
        picking.action_confirm()
        picking.action_assign()
        reserved = picking.move_line_ids
        reserved.write({"barcode_scanned": True, "qty_picked": 1.0})
        extra = reserved.copy({"quantity": 0.0, "barcode_scanned": False})
        extra.qty_picked = 1.0
        self.assertEqual(extra.quantity, 0.0)
        self.assertTrue(extra.picked)
        with self.assertRaises(UserError) as ctx:
            picking.button_validate()
        self.assertIn(self.product.display_name, str(ctx.exception))
        self.assertNotEqual(picking.state, "done")

    # ------------------------------------------------------------------
    # Test 2: gate passes when all lines scan-confirmed
    # ------------------------------------------------------------------
    def test_outgoing_gated_passes_when_all_scanned(self):
        """FLOW-005 : une sortie dont toutes les lignes sont scannées se valide sans obstacle.

        Outgoing picking with wms_scan_required=True and all lines scan-confirmed
        (barcode_scan_state != 'pending') must not raise and must validate.
        """
        self._receive_stock(qty=2.0)
        self.picking_type_out.wms_scan_required = True
        picking = self._create_outgoing_picking(qty=1.0)
        picking.action_confirm()
        picking.action_assign()
        # Simulate a barcode scan. In Odoo 19 action_assign() pre-fills
        # move_line.quantity with the reserved amount, so quantity alone no longer
        # signals a scan — stock_barcodes added the barcode_scanned flag, which the
        # scan wizard sets when it writes a picked quantity. barcode_scan_state only
        # becomes 'done' when barcode_scanned is True AND quantity >= reserved.
        for ml in picking.move_line_ids:
            ml.barcode_scanned = True
            ml.qty_picked = ml.quantity_product_uom
        # All lines should now be 'done'
        for ml in picking.move_line_ids:
            self.assertEqual(ml.barcode_scan_state, "done")
        try:
            picking.button_validate()
        except UserError as e:
            self.fail(
                "button_validate() raised UserError unexpectedly when all lines scanned: %s" % e
            )

    # ------------------------------------------------------------------
    # Test 3: gate bypassed when wms_scan_required=False
    # ------------------------------------------------------------------
    def test_outgoing_gate_off_validates_despite_unscanned(self):
        """
        Outgoing picking with wms_scan_required=False must validate even when
        move lines are unscanned (pending).
        """
        self._receive_stock(qty=2.0)
        self.picking_type_out.wms_scan_required = False
        picking = self._create_outgoing_picking(qty=1.0)
        picking.action_confirm()
        picking.action_assign()
        # Do NOT scan any lines — gate is off, so validate should proceed
        for ml in picking.move_line_ids:
            ml.qty_picked = ml.quantity_product_uom
        try:
            picking.button_validate()
        except UserError as e:
            self.fail(
                "button_validate() raised UserError unexpectedly with gate off: %s" % e
            )

    # ------------------------------------------------------------------
    # Test 4 (regression): incoming gate from wms_reception_valuation still fires
    # ------------------------------------------------------------------
    def test_incoming_valeur_declaree_gate_regression(self):
        """
        Regression: if wms_reception_valuation is installed, the incoming declared-value
        gate must still fire even when wms_scan_enforce is active.
        This ensures no override collision between the two modules.
        """
        if not hasattr(self.env["stock.picking"], "wms_valeur_declaree"):
            self.skipTest(
                "wms_reception_valuation not installed — regression test not applicable"
            )
        picking = self._create_incoming_picking(qty=1.0)
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.qty_picked = ml.quantity_product_uom
        # The declared-value gate is an @api.constrains on wms_valeur_declaree:
        # for a non-draft incoming picking, writing a value <= 0 raises at flush.
        # Assert the raise at the triggering write (not at button_validate).
        with self.assertRaises(UserError) as ctx:
            picking.wms_valeur_declaree = 0.0
            picking.flush_recordset()
        self.assertIn(
            picking.name,
            str(ctx.exception),
            "Incoming gate must still name the picking in the error",
        )

    # ------------------------------------------------------------------
    # Test 5: internal transfer (non-outgoing) is unaffected by the gate
    # ------------------------------------------------------------------
    def test_internal_transfer_unaffected(self):
        """
        Internal transfers must never be blocked by the scan gate,
        regardless of wms_scan_required on the outgoing type.
        """
        self._receive_stock(qty=2.0)
        self.picking_type_out.wms_scan_required = True
        # Find or create an internal picking type
        internal_type = self.env["stock.picking.type"].search(
            [
                ("warehouse_id", "=", self.warehouse.id),
                ("code", "=", "internal"),
            ],
            limit=1,
        )
        if not internal_type:
            self.skipTest("No internal picking type found in test warehouse")
        internal_location_2 = self.env["stock.location"].create(
            {
                "name": "Test Internal 2",
                "usage": "internal",
                "location_id": self.stock_location.location_id.id,
            }
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": internal_type.id,
                "location_id": self.stock_location.id,
                "location_dest_id": internal_location_2.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.stock_location.id,
                            "location_dest_id": internal_location_2.id,
                        },
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.qty_picked = ml.quantity_product_uom
        try:
            picking.button_validate()
        except UserError as e:
            self.fail(
                "Internal transfer raised UserError unexpectedly: %s" % e
            )

    # ------------------------------------------------------------------
    def test_post_init_hook_armed_the_installed_outgoing_type(self):
        """La deuxième porte : le `post_init_hook` a armé le parc à l'installation.

        `cls.picking_type_out` n'est pas un type fabriqué par le test : c'est le
        type de sortie réel de l'entrepôt, créé par le module `stock` bien avant
        que `wms_scan_enforce` ne s'installe. Il ne peut donc pas avoir été armé
        par la surcharge `create()` — seul `post_init_hook` a pu le faire.

        Sans cette assertion, supprimer l'appel à `_wms_arm_outgoing_scan()` dans
        `hooks.py` laisserait la suite entièrement verte : la conception nomme
        trois portes, et celle-ci n'était vérifiée par rien.
        """
        self.assertTrue(
            self.picking_type_out.wms_scan_required,
            "Le type de sortie installé doit être armé par le post_init_hook : "
            "il préexiste au module, donc create() ne l'a jamais vu.",
        )
        self.assertFalse(
            self.picking_type_in.wms_scan_required,
            "Le hook ne doit armer que les sorties : un type de réception "
            "installé reste désarmé (INV-002).",
        )

    # Test 6: field default — an outgoing type is born armed (TASK-104)
    # Anciennement `test_scan_required_field_default_false`, renommé parce que
    # le nom affirmait l'exact contraire de ce que le test vérifie désormais.
    # ------------------------------------------------------------------
    def test_scan_required_field_default_true_on_outgoing(self):
        """Le scan bloquant est désormais armé par défaut, et seulement à la sortie.

        Ce test disait l'ancien état (livré désactivé). Depuis TASK-104, il dit
        l'état réel inverse : `create()` arme tout type `outgoing` nouvellement
        créé — sauf volonté explicite du créateur (INV-003) — et n'arme aucun
        type d'un autre code (INV-002). La règle —
        interdire une sortie non scannée — est donc tenue par défaut, sans
        geste d'administrateur, sur toute base installée ou mise à jour
        depuis cette version (`post_init_hook` couvre l'installation ; le parc
        existant l'a été par une migration retirée au renommage des modules,
        consultable dans l'historique ; voir dp-reviews/TASK-104-design.md).

        Si ce test tombe un jour, c'est que quelqu'un a changé ce défaut : la
        conformité annoncée au client change avec lui, et le guide de conformité
        (chapitre 6.2, Annexe A, Annexe A bis) doit être repris dans le même
        mouvement.
        """
        new_out_type = self.env["stock.picking.type"].create(
            {
                "name": "Test Type Out",
                "code": "outgoing",
                "sequence_code": "TST/TEST",
                "warehouse_id": self.warehouse.id,
                "default_location_src_id": self.stock_location.id,
                "default_location_dest_id": self.customer_location.id,
            }
        )
        self.assertTrue(
            new_out_type.wms_scan_required,
            "Un type de sortie neuf naît armé depuis TASK-104 : la règle est "
            "tenue par défaut, sans geste d'administrateur. Si ce défaut "
            "change, reprendre le guide de conformité.",
        )
        new_in_type = self.env["stock.picking.type"].create(
            {
                "name": "Test Type In",
                "code": "incoming",
                "sequence_code": "TST/TESTIN",
                "warehouse_id": self.warehouse.id,
                "default_location_src_id": self.supplier_location.id,
                "default_location_dest_id": self.stock_location.id,
            }
        )
        self.assertFalse(
            new_in_type.wms_scan_required,
            "Seuls les types de sortie sont armés par défaut : les "
            "réceptions et transferts internes n'entrent pas dans le "
            "périmètre du scan bloquant (INV-002).",
        )

    # ------------------------------------------------------------------
    # FLOW-001..003, 007 (TASK-104) : les portes d'armement, et le
    # chemin de sortie de secours.
    # ------------------------------------------------------------------
    def test_flow_001_create_outgoing_type_born_armed(self):
        """FLOW-001 : un type d'opération `outgoing` créé après la mise à jour naît armé."""
        new_type = self.env["stock.picking.type"].create(
            {
                "name": "Test Flow 001 Out",
                "code": "outgoing",
                "sequence_code": "TST/F001",
                "warehouse_id": self.warehouse.id,
                "default_location_src_id": self.stock_location.id,
                "default_location_dest_id": self.customer_location.id,
            }
        )
        self.assertTrue(
            new_type.wms_scan_required,
            "FLOW-001 : un type outgoing créé sans valeur explicite doit "
            "naître armé.",
        )

    def test_flow_002_create_other_code_type_born_unarmed(self):
        """FLOW-002 : un type d'opération d'un autre code créé après la mise à jour naît
        désarmé."""
        new_type = self.env["stock.picking.type"].create(
            {
                "name": "Test Flow 002 In",
                "code": "incoming",
                "sequence_code": "TST/F002",
                "warehouse_id": self.warehouse.id,
                "default_location_src_id": self.supplier_location.id,
                "default_location_dest_id": self.stock_location.id,
            }
        )
        self.assertFalse(
            new_type.wms_scan_required,
            "FLOW-002 : seuls les types outgoing sont armés à la création "
            "(INV-002).",
        )

    def test_flow_003_create_outgoing_explicit_false_respected(self):
        """FLOW-003 : un `False` explicite sur un `create()` outgoing n'est jamais recouvert."""
        new_type = self.env["stock.picking.type"].create(
            {
                "name": "Test Flow 003 Out",
                "code": "outgoing",
                "sequence_code": "TST/F003",
                "warehouse_id": self.warehouse.id,
                "default_location_src_id": self.stock_location.id,
                "default_location_dest_id": self.customer_location.id,
                "wms_scan_required": False,
            }
        )
        self.assertFalse(
            new_type.wms_scan_required,
            "FLOW-003 / INV-003 : une valeur explicite, fût-elle False, "
            "l'emporte toujours sur l'armement automatique.",
        )

    def test_flow_007_unchecking_allows_immediate_validation(self):
        """FLOW-007 : décocher la case débloque la validation immédiatement, sans redémarrage."""
        self._receive_stock(qty=2.0)
        self.picking_type_out.wms_scan_required = True
        picking = self._create_outgoing_picking(qty=1.0)
        picking.action_confirm()
        picking.action_assign()
        with self.assertRaises(UserError):
            picking.button_validate()
        # Le responsable décoche la case : rien d'autre qu'une écriture.
        self.picking_type_out.wms_scan_required = False
        # La validation aboutit immédiatement, dans le même process — pas de
        # redémarrage, pas de mise à jour de module.
        picking.button_validate()
        self.assertEqual(picking.state, "done")
