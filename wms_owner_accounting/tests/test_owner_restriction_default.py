# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Réceptions et livraisons de tout entrepôt réservées au stock du client.

Dans un 3PL, chaque réception et chaque livraison appartient à un client
propriétaire. Le module pose ``owner_restriction = picking_partner``
(stock_owner_restriction) sur le type de réception (``in_type_id``) et le type
de livraison (``out_type_id``) de chaque entrepôt : à l'installation pour les
entrepôts existants, à la création pour les suivants. Les autres types gardent
``standard_behavior``, et un choix fait à la main par un administrateur n'est
plus réécrit.
"""
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


# Même position que test_no_valuation : juste après l'installation du module,
# avant les gardes des modules installés après lui.
@tagged("at_install", "-post_install")
class TestOwnerRestrictionDefault(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.stock_location = cls.warehouse.lot_stock_id
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Produit Test Restriction Owner",
                "type": "consu",
                "is_storable": True,
            }
        )
        cls.alpha = cls.env["res.partner"].create({"name": "Client Alpha"})
        cls.bravo = cls.env["res.partner"].create({"name": "Client Bravo"})
        # Adresse de livraison du client : une demande de sortie met le client
        # en owner_id et cette adresse en partner_id.
        cls.alpha_address = cls.env["res.partner"].create(
            {"name": "Quai Alpha", "parent_id": cls.alpha.id, "type": "delivery"}
        )
        cls.carrier = cls.env["res.partner"].create({"name": "Transporteur"})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _other_types(self, warehouse):
        types = (
            self.env["stock.picking.type"]
            .with_context(active_test=False)
            .search([("warehouse_id", "=", warehouse.id)])
        )
        return types - warehouse.in_type_id - warehouse.out_type_id

    def _assert_client_types_restricted(self, warehouse):
        self.assertEqual(warehouse.in_type_id.owner_restriction, "picking_partner")
        self.assertEqual(warehouse.out_type_id.owner_restriction, "picking_partner")
        other_types = self._other_types(warehouse)
        self.assertTrue(other_types, "L'entrepôt doit avoir d'autres types d'opération")
        self.assertEqual(
            set(other_types.mapped("owner_restriction")),
            {"standard_behavior"},
            "Seuls les types de réception et de livraison sont restreints",
        )

    def _create_warehouse(self):
        return self.env["stock.warehouse"].create(
            {"name": "Entrepôt Test Restriction", "code": "WRST"}
        )

    def _receipt(self, owner):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.in_type_id.id,
                "partner_id": self.alpha.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.stock_location.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 4.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier_location.id,
                            "location_dest_id": self.stock_location.id,
                        },
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.quantity = 4.0
            ml.owner_id = owner
        return picking

    def _delivery(self, partner, owner=None):
        vals = {
            "picking_type_id": self.warehouse.out_type_id.id,
            "partner_id": partner.id,
            "location_id": self.stock_location.id,
            "location_dest_id": self.customer_location.id,
            "move_ids": [
                (
                    0,
                    0,
                    {
                        "product_id": self.product.id,
                        "product_uom_qty": 8.0,
                        "uom_id": self.product.uom_id.id,
                        "location_id": self.stock_location.id,
                        "location_dest_id": self.customer_location.id,
                    },
                )
            ],
        }
        if owner:
            vals["owner_id"] = owner.id
        picking = self.env["stock.picking"].create(vals)
        picking.action_confirm()
        picking.action_assign()
        return picking

    # ------------------------------------------------------------------
    # 1. Installation : entrepôts existants
    # ------------------------------------------------------------------
    def test_existing_warehouses_restrict_receipts_and_deliveries(self):
        # Le hook ne restreint que les entrepôts d'une société 3PL
        # (``res.company.wms_3pl``) : ailleurs, Odoo garde son comportement.
        all_warehouses = (
            self.env["stock.warehouse"].with_context(active_test=False).search([])
        )
        warehouses = all_warehouses.filtered("company_id.wms_3pl")
        self.assertTrue(warehouses)
        for warehouse in warehouses:
            self._assert_client_types_restricted(warehouse)
        for warehouse in all_warehouses - warehouses:
            self.assertEqual(
                warehouse.in_type_id.owner_restriction, "standard_behavior"
            )
            self.assertEqual(
                warehouse.out_type_id.owner_restriction, "standard_behavior"
            )

    # ------------------------------------------------------------------
    # 2. Entrepôt créé après l'installation
    # ------------------------------------------------------------------
    def test_new_warehouse_restricts_receipts_and_deliveries(self):
        self._assert_client_types_restricted(self._create_warehouse())

    # ------------------------------------------------------------------
    # 3. Réception de l'entrepôt : owner obligatoire
    # ------------------------------------------------------------------
    def test_warehouse_receipt_without_owner_refused(self):
        picking = self._receipt(owner=False)
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        self.assertIn(self.product.display_name, str(caught.exception))
        self.assertNotEqual(picking.state, "done")

    def test_draft_receipt_validated_directly_without_owner_refused(self):
        """Validated from draft, the receipt gets its lines inside the
        validation itself: they are checked once they exist."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.in_type_id.id,
                "partner_id": self.alpha.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.stock_location.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 4.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier_location.id,
                            "location_dest_id": self.stock_location.id,
                        },
                    )
                ],
            }
        )
        self.assertEqual(picking.state, "draft")
        self.assertFalse(picking.move_line_ids)
        with self.assertRaises(UserError):
            picking.button_validate()
        self.assertNotEqual(picking.state, "done")

    def test_receipt_owned_by_the_company_in_its_header_refused(self):
        """Odoo copies the header owner onto the lines when it validates."""
        picking = self._receipt(owner=self.alpha)
        picking.owner_id = picking.company_id.partner_id
        with self.assertRaises(UserError):
            picking.button_validate()
        self.assertNotEqual(picking.state, "done")

    def test_warehouse_receipt_with_client_owner_validated(self):
        picking = self._receipt(owner=self.alpha)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        quant = self.env["stock.quant"].search(
            [
                ("product_id", "=", self.product.id),
                ("location_id", "=", self.stock_location.id),
                ("owner_id", "=", self.alpha.id),
            ]
        )
        self.assertEqual(sum(quant.mapped("quantity")), 4.0)

    # ------------------------------------------------------------------
    # 4. Livraison de l'entrepôt : réservation du seul stock du client
    # ------------------------------------------------------------------
    def test_delivery_reserves_only_the_owner_stock(self):
        Quant = self.env["stock.quant"]
        Quant._update_available_quantity(
            self.product, self.stock_location, quantity=5.0, owner_id=self.alpha
        )
        Quant._update_available_quantity(
            self.product, self.stock_location, quantity=10.0, owner_id=self.bravo
        )
        delivery = self._delivery(self.alpha_address, owner=self.alpha)
        self.assertEqual(delivery.move_ids.quantity, 5.0)
        self.assertEqual(delivery.move_line_ids.owner_id, self.alpha)
        bravo_quant = Quant.search(
            [
                ("product_id", "=", self.product.id),
                ("owner_id", "=", self.bravo.id),
            ]
        )
        self.assertEqual(sum(bravo_quant.mapped("reserved_quantity")), 0.0)

    def test_one_client_deliveries_of_two_warehouses_reserved_together(self):
        """The scheduler reserves many transfers at once: one client's
        deliveries of two warehouses each take that client's stock."""
        other = self._create_warehouse()
        Quant = self.env["stock.quant"]
        Quant._update_available_quantity(
            self.product, self.stock_location, quantity=8.0, owner_id=self.alpha
        )
        Quant._update_available_quantity(
            self.product, other.lot_stock_id, quantity=8.0, owner_id=self.alpha
        )
        first = self._delivery(self.alpha_address, owner=self.alpha)
        first.do_unreserve()
        second = self.env["stock.picking"].create(
            {
                "picking_type_id": other.out_type_id.id,
                "partner_id": self.alpha_address.id,
                "owner_id": self.alpha.id,
                "location_id": other.lot_stock_id.id,
                "location_dest_id": self.customer_location.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 8.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": other.lot_stock_id.id,
                            "location_dest_id": self.customer_location.id,
                        },
                    )
                ],
            }
        )
        second.action_confirm()

        (first | second).action_assign()

        self.assertEqual(first.move_ids.quantity, 8.0)
        self.assertEqual(second.move_ids.quantity, 8.0)
        self.assertEqual((first | second).move_line_ids.owner_id, self.alpha)

    def test_delivery_without_owner_falls_back_on_partner_stock(self):
        """Sans owner_id, la réservation suit le partenaire : s'il ne possède
        rien, rien n'est réservé, et aucun stock d'un autre client n'est pris."""
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock_location, quantity=10.0, owner_id=self.bravo
        )
        delivery = self._delivery(self.carrier)
        self.assertEqual(delivery.move_ids.quantity, 0.0)
        self.assertFalse(delivery.move_line_ids)

    # ------------------------------------------------------------------
    # 5. Un choix de l'administrateur n'est pas réécrit
    # ------------------------------------------------------------------
    def test_admin_value_kept_when_warehouse_resyncs_its_types(self):
        warehouse = self._create_warehouse()
        warehouse.in_type_id.owner_restriction = "standard_behavior"
        warehouse.out_type_id.owner_restriction = "partner_or_unassigned"
        # Changer les étapes fait resynchroniser ses types par l'entrepôt
        # (_create_or_update_sequences_and_picking_types).
        warehouse.write({"reception_steps": "two_steps", "delivery_steps": "pick_ship"})
        self.assertEqual(
            warehouse.in_type_id.default_location_dest_id,
            warehouse.wh_input_stock_loc_id,
            "Précondition : la resynchronisation des types a bien eu lieu",
        )
        self.assertEqual(warehouse.in_type_id.owner_restriction, "standard_behavior")
        self.assertEqual(
            warehouse.out_type_id.owner_restriction, "partner_or_unassigned"
        )
