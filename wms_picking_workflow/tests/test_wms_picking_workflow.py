# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase


def _wms_category_vals(env):
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(
        "wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False
    )
    return {"wms_zone_category_id": category.id} if category else {}


class TestWmsPickingWorkflow(TransactionCase):
    """Tests for wms_picking_workflow N1/N2/N3 tier validation on pickings."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Get or create warehouse + locations
        cls.warehouse = cls.env.ref("stock.warehouse0")
        cls.location_src = cls.env.ref("stock.stock_location_suppliers")
        cls.location_dest = cls.env.ref("stock.stock_location_stock")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Workflow Test Product",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )

        # Resolve the N1/N2/N3 groups
        cls.group_n1 = cls.env.ref(
            "wms_picking_workflow.group_n1_magasinier"
        )
        cls.group_n2 = cls.env.ref(
            "wms_picking_workflow.group_n2_chef_entrepot"
        )
        cls.group_n3 = cls.env.ref(
            "wms_picking_workflow.group_n3_resp_logistique"
        )
        # Shipping validation groups (2026-10-08)
        cls.group_out_n1 = cls.env.ref(
            "wms_picking_workflow.group_shipping_first_check"
        )
        cls.group_out_n2 = cls.env.ref(
            "wms_picking_workflow.group_shipping_second_check"
        )

        # Get picking types
        cls.in_type = cls.warehouse.in_type_id
        cls.out_type = cls.warehouse.out_type_id

        # Create test users
        cls.user_n1 = cls.env["res.users"].create(
            {
                "name": "N1 Magasinier",
                "login": "n1_test_wf",
                "group_ids": [(6, 0, [cls.group_n1.id])],
            }
        )
        cls.user_n2 = cls.env["res.users"].create(
            {
                "name": "N2 Chef",
                "login": "n2_test_wf",
                "group_ids": [(6, 0, [cls.group_n2.id])],
            }
        )
        cls.user_n3 = cls.env["res.users"].create(
            {
                "name": "N3 Responsable",
                "login": "n3_test_wf",
                "group_ids": [(6, 0, [cls.group_n3.id])],
            }
        )

    def _make_incoming_picking(self, valeur_declaree=1000.0):
        """Create a minimal incoming picking."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.location_src.id,
                "location_dest_id": self.location_dest.id,
                "wms_valeur_declaree": valeur_declaree,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 1.0,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_src.id,
                "location_dest_id": self.location_dest.id,
            }
        )
        picking.action_confirm()
        return picking

    def _make_outgoing_picking(self):
        """Create a minimal outgoing picking."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.out_type.id,
                "location_id": self.location_dest.id,
                "location_dest_id": self.env.ref(
                    "stock.stock_location_customers"
                ).id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 1.0,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_dest.id,
                "location_dest_id": self.env.ref(
                    "stock.stock_location_customers"
                ).id,
            }
        )
        picking.action_confirm()
        return picking

    # ── N1/N2/N3 groups existence ────────────────────────────────────────────

    def test_groups_exist(self):
        """The three reception and two shipping groups must be present."""
        self.assertTrue(self.group_n1)
        self.assertTrue(self.group_n2)
        self.assertTrue(self.group_n3)
        self.assertTrue(self.group_out_n1)
        self.assertTrue(self.group_out_n2)

    def test_groups_do_not_imply_each_other(self):
        """Each validation group is assigned on its own (2026-10-08): none
        implies another, so holding one never brings the others."""
        validation = (
            self.group_n1
            | self.group_n2
            | self.group_n3
            | self.group_out_n1
            | self.group_out_n2
        )
        for group in validation:
            self.assertEqual(group.all_implied_ids & validation, group, group.name)

    # ── tier.definition seed records ─────────────────────────────────────────

    def test_tier_definitions_exist_for_incoming(self):
        """tier.definition records must exist for incoming pickings."""
        model_id = self.env["ir.model"].search(
            [("model", "=", "stock.picking")], limit=1
        )
        defs = self.env["tier.definition"].search(
            [
                ("model_id", "=", model_id.id),
                ("definition_domain", "like", "incoming"),
            ]
        )
        self.assertTrue(defs, "No tier.definition for incoming pickings")

    def test_tier_definitions_exist_for_outgoing(self):
        """tier.definition records must exist for outgoing pickings."""
        model_id = self.env["ir.model"].search(
            [("model", "=", "stock.picking")], limit=1
        )
        defs = self.env["tier.definition"].search(
            [
                ("model_id", "=", model_id.id),
                ("definition_domain", "like", "outgoing"),
            ]
        )
        self.assertTrue(defs, "No tier.definition for outgoing pickings")

    # ── need_validation on incoming picking ──────────────────────────────────

    def test_incoming_need_validation(self):
        """Incoming picking should require validation (need_validation True)."""
        picking = self._make_incoming_picking()
        self.assertTrue(
            picking.need_validation,
            "Incoming picking must have need_validation=True",
        )

    def test_button_validate_blocked_before_validation(self):
        """button_validate() must raise when validation not completed."""
        picking = self._make_incoming_picking()
        # In Odoo 19, tier validation raises UserError when validation is needed
        try:
            picking.button_validate()
            self.fail("Expected UserError or ValidationError but no exception raised")
        except (UserError, ValidationError):
            pass  # Expected: blocked by tier validation or constraint

    # ── auditlog rule ─────────────────────────────────────────────────────────

    def test_auditlog_rule_exists(self):
        """An auditlog.rule must be seeded for stock.picking."""
        model_id = self.env["ir.model"].search(
            [("model", "=", "stock.picking")], limit=1
        )
        rule = self.env["auditlog.rule"].search(
            [("model_id", "=", model_id.id)]
        )
        self.assertTrue(rule, "No auditlog.rule found for stock.picking")


class TestWmsReceptionValuationConstraint(TransactionCase):
    """Garde-fou `Declared value` (Valeur déclarée) sur les réceptions.

    Couvre la contrainte modèle `_check_wms_valeur_declaree` de
    `wms_reception_valuation` telle qu'elle s'applique aux `Reception 3PL`.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env.ref("stock.warehouse0")
        cls.in_type = cls.warehouse.in_type_id
        cls.product = cls.env["product.product"].create(
            {
                "name": "Constraint Test Product",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.loc_src = cls.env.ref("stock.stock_location_suppliers")
        cls.loc_dest = cls.env.ref("stock.stock_location_stock")

    def _incoming_with_move(self, valeur):
        """Réception portant un mouvement, donc dotée d'un état réel.

        Un picking sans mouvement reste en `draft`, état dont la contrainte
        s'exempte volontairement (stock_picking.py:29) : la saisie doit rester
        libre tant que la réception n'est pas engagée. Sans mouvement, aucun de
        ces tests ne peut donc rien prouver.
        """
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.loc_src.id,
                "location_dest_id": self.loc_dest.id,
                "wms_valeur_declaree": valeur,
            }
        )
        # `stock.move.name` a disparu en Odoo 19 : ne pas le passer ici.
        self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 1.0,
                "picking_id": picking.id,
                "location_id": self.loc_src.id,
                "location_dest_id": self.loc_dest.id,
            }
        )
        return picking

    def test_draft_zero_value_allowed(self):
        """En `draft`, la valeur nulle est acceptée : la saisie reste libre (INV-090)."""
        picking = self._incoming_with_move(0.0)
        self.assertEqual(picking.state, "draft")
        self.assertTrue(picking.id)

    def test_confirm_zero_value_raises(self):
        """Sortir de `draft` avec une valeur nulle doit être refusé (INV-089)."""
        picking = self._incoming_with_move(0.0)
        with self.assertRaises(ValidationError) as caught:
            picking.action_confirm()
        # Asserter le motif : un palier d'approbation lève la même classe
        # d'exception, et un test qui s'en contenterait ne prouverait rien.
        self.assertIn("valeur déclarée", str(caught.exception))

    def test_confirm_negative_value_raises(self):
        """Sortir de `draft` avec une valeur négative doit être refusé (INV-089)."""
        picking = self._incoming_with_move(-50.0)
        with self.assertRaises(ValidationError) as caught:
            picking.action_confirm()
        self.assertIn("valeur déclarée", str(caught.exception))

    def test_orm_create_positive_value_passes(self):
        """ORM create() with positive wms_valeur_declaree on incoming must succeed."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.loc_src.id,
                "location_dest_id": self.loc_dest.id,
                "wms_valeur_declaree": 1000.0,
            }
        )
        self.assertTrue(picking.id)

    def test_write_to_zero_on_engaged_raises(self):
        """Ramener à zéro la valeur d'une réception déjà engagée est refusé (INV-089)."""
        picking = self._incoming_with_move(500.0)
        picking.action_confirm()
        self.assertNotEqual(picking.state, "draft")
        with self.assertRaises(ValidationError) as caught:
            picking.write({"wms_valeur_declaree": 0.0})
        self.assertIn("valeur déclarée", str(caught.exception))

    def test_outgoing_zero_value_allowed(self):
        """Outgoing picking with wms_valeur_declaree=0 must NOT raise."""
        out_type = self.warehouse.out_type_id
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": out_type.id,
                "location_id": self.loc_dest.id,
                "location_dest_id": self.env.ref(
                    "stock.stock_location_customers"
                ).id,
                "wms_valeur_declaree": 0.0,
            }
        )
        self.assertTrue(picking.id)

    def test_compute_assurance_unchanged(self):
        """_compute_wms_montant_assurance regression: must still compute correctly."""
        company = self.env.company
        company.wms_taux_assurance = 2.0
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.loc_src.id,
                "location_dest_id": self.loc_dest.id,
                "wms_valeur_declaree": 1000.0,
            }
        )
        self.assertAlmostEqual(picking.wms_montant_assurance, 20.0, places=2)
