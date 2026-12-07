# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Solde de stock du propriétaire sur le bon de sortie.

Note MediExperts du 4/12/2026, cahier « Rapport stock restant client » : par
article et lot, le disponible avant le bon (réservations des autres bons
déduites), le prévu sur le bon et le solde, et l'indicateur « dernier lot ».
"""

from datetime import date

from odoo.tests.common import new_test_user, tagged

from .common import HEADER, OutboundRequestCase


# Sous les gardes de tous les modules installés, comme TestDirectDeliveryLock.
@tagged("post_install", "-at_install")
class TestStockBalance(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.wms_last_lot_threshold = 0
        # Alpha : 30 cartons de l'article partagé ; Gamma : 30 aussi, jamais
        # comptés pour Alpha.
        cls.alpha_shared = cls._make_pallet(
            cls.product_shared, 30, owner=cls.alpha, expiry_date=date(2027, 5, 1), name="SA"
        )
        cls.gamma_shared = cls._make_pallet(
            cls.product_shared, 30, owner=cls.gamma, expiry_date=date(2026, 1, 1), name="SG"
        )
        cls.operator = new_test_user(
            cls.env,
            login="magasinier_solde",
            groups="stock.group_stock_user",
        )
        cls.coordinator = new_test_user(
            cls.env,
            login="coordinateur_solde",
            groups="stock.group_stock_user,"
            "wms_security.group_coordinateur_logistique",
        )

    def _delivery(self, code, quantity, owner=None):
        request = self._make_request(owner=owner or self.alpha)
        self._import(
            request,
            [
                list(HEADER),
                ["REF-SOLDE", code, "Article", quantity, "carton", "", "", ""],
            ],
        )
        return request.action_generate_picking()

    def _row(self, picking, product):
        rows = [row for row in picking._wms_stock_balance_rows() if row["product"] == product]
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_reservation_of_another_delivery_is_deducted(self):
        first = self._delivery("PS-082", 20)
        second = self._delivery("PS-082", 10)
        self.assertEqual(sum(second.move_ids.mapped("quantity")), 10)
        row = self._row(second, self.product_shared)
        # 30 cartons d'Alpha, dont 20 réservés par le premier bon ; les 10 du
        # bon courant restent dans le disponible ; les 30 de Gamma, jamais.
        self.assertEqual(row["available"], 10)
        self.assertEqual(row["pallets"], 1)
        self.assertEqual(row["planned"], 10)
        self.assertEqual(row["balance"], 0)
        first_row = self._row(first, self.product_shared)
        self.assertEqual((first_row["available"], first_row["balance"]), (20, 0))

    def test_other_owner_stock_is_never_counted(self):
        picking = self._delivery("PS-082", 5)
        row = self._row(picking, self.product_shared)
        self.assertEqual((row["available"], row["pallets"]), (30, 1))
        # Gamma voit son propre stock, pas celui d'Alpha.
        gamma_picking = self._delivery("PS-082", 5, owner=self.gamma)
        gamma_row = self._row(gamma_picking, self.product_shared)
        self.assertEqual((gamma_row["available"], gamma_row["pallets"]), (30, 1))

    def test_quarantined_pallet_is_excluded(self):
        held = self._make_pallet(self.product_shared, 20, owner=self.alpha, name="SQ")
        held._wms_set_quarantined()
        picking = self._delivery("PS-082", 5)
        row = self._row(picking, self.product_shared)
        self.assertEqual((row["available"], row["pallets"]), (30, 1))

    def test_started_pallet_counts_for_one(self):
        self.alpha_pallets_a[0].write(
            {
                "is_open": True,
                "residual_carton_qty": 7,
                "lot_line_ids": [
                    (1, self.alpha_pallets_a[0].lot_line_ids.id, {"residual_carton_qty": 7})
                ],
            }
        )
        picking = self._delivery("PA-082", 10)
        row = self._row(picking, self.product_a)
        self.assertEqual(row["pallets"], 4)
        self.assertEqual(row["available"], 7 + 3 * 50)
        self.assertEqual(row["balance"], 7 + 3 * 50 - 10)

    def test_delivery_without_request_is_covered(self):
        picking = (
            self.env["stock.picking"]
            .with_user(self.coordinator)
            .create(
                {
                    "picking_type_id": self.picking_type_out.id,
                    "partner_id": self.alpha.id,
                    "owner_id": self.alpha.id,
                    "location_id": self.stock.id,
                    "location_dest_id": self.customer_loc.id,
                    "wms_direct_delivery_reason": "Camion client déjà à quai",
                    "move_ids": [
                        (
                            0,
                            0,
                            {
                                "product_id": self.product_shared.id,
                                "product_uom_qty": 4,
                                "location_id": self.stock.id,
                                "location_dest_id": self.customer_loc.id,
                            },
                        )
                    ],
                }
            )
        )
        self.assertFalse(picking.wms_outbound_request_id)
        row = self._row(picking, self.product_shared)
        self.assertEqual(row["planned"], 4)
        self.assertEqual(row["available"], 30)
        self.assertEqual(row["balance"], 26)
        self.assertEqual(picking.wms_stock_balance_cartons, 26)

    def test_direct_delivery_without_owner_uses_partner_client(self):
        """Sans propriétaire, le client est l'entité commerciale du
        destinataire, comme pour la réservation (``_wms_expected_owner``)."""
        contact = self.env["res.partner"].create(
            {"name": "Contact quai Alpha", "parent_id": self.alpha.id}
        )
        picking = (
            self.env["stock.picking"]
            .with_user(self.coordinator)
            .create(
                {
                    "picking_type_id": self.picking_type_out.id,
                    "partner_id": contact.id,
                    "location_id": self.stock.id,
                    "location_dest_id": self.customer_loc.id,
                    "wms_direct_delivery_reason": "Camion client déjà à quai",
                    "move_ids": [
                        (
                            0,
                            0,
                            {
                                "product_id": self.product_shared.id,
                                "product_uom_qty": 4,
                                "location_id": self.stock.id,
                                "location_dest_id": self.customer_loc.id,
                            },
                        )
                    ],
                }
            )
        )
        self.assertFalse(picking.owner_id)
        self.assertEqual(picking._wms_expected_owner(), self.alpha)
        self.assertTrue(picking._wms_stock_balance_applies())
        row = self._row(picking, self.product_shared)
        # Les 30 cartons d'Alpha seulement ; les 30 de Gamma, jamais.
        self.assertEqual((row["available"], row["pallets"]), (30, 1))
        self.assertEqual(row["planned"], 4)
        self.assertEqual(row["balance"], 26)
        self.assertEqual(picking.wms_stock_balance_cartons, 26)

    def test_last_lot_threshold(self):
        picking = self._delivery("PS-082", 27)
        self.assertEqual(picking.wms_stock_balance_cartons, 3)
        self.assertFalse(picking.wms_stock_last_lot)
        self.assertNotIn("text-danger", picking.wms_stock_balance_html)
        # Sans invalidation explicite : le seuil est une dépendance du calcul.
        self.company.wms_last_lot_threshold = 5
        self.assertTrue(picking.wms_stock_last_lot)
        self.assertIn("text-danger", picking.wms_stock_balance_html)

    def _second_warehouse_setup(self):
        """Deux entrepôts dans la société : 30 cartons d'Alpha en A (l'entrepôt
        de la société, setUpClass), 20 en B."""
        warehouse_b = self.env["stock.warehouse"].create(
            {"name": "Entrepôt B solde", "code": "WBS", "company_id": self.company.id}
        )
        self._make_pallet(
            self.product_shared,
            20,
            owner=self.alpha,
            expiry_date=date(2027, 5, 2),
            name="SB",
            location=warehouse_b.lot_stock_id,
        )
        out_type = self.env["stock.picking.type"].create(
            {
                "name": "Sortie sans entrepôt",
                "code": "outgoing",
                "sequence_code": "OUTNW",
                "company_id": self.company.id,
                "warehouse_id": False,
                "default_location_src_id": self.stock.id,
                "default_location_dest_id": self.customer_loc.id,
            }
        )
        self.assertFalse(out_type.warehouse_id)
        return out_type

    def _direct_delivery(self, picking_type, location):
        return (
            self.env["stock.picking"]
            .with_user(self.coordinator)
            .create(
                {
                    "picking_type_id": picking_type.id,
                    "partner_id": self.alpha.id,
                    "owner_id": self.alpha.id,
                    "location_id": location.id,
                    "location_dest_id": self.customer_loc.id,
                    "wms_direct_delivery_reason": "Camion client déjà à quai",
                    "move_ids": [
                        (
                            0,
                            0,
                            {
                                "product_id": self.product_shared.id,
                                "product_uom_qty": 4,
                                "location_id": location.id,
                                "location_dest_id": self.customer_loc.id,
                            },
                        )
                    ],
                }
            )
        )

    def test_type_without_warehouse_uses_source_location(self):
        out_type = self._second_warehouse_setup()
        picking = self._direct_delivery(out_type, self.stock)
        self.assertEqual(picking.location_id, self.stock)
        self.assertTrue(self.stock.warehouse_id)
        row = self._row(picking, self.product_shared)
        # Les 30 cartons de A seulement ; les 20 de B ne sont pas comptés.
        self.assertEqual((row["available"], row["pallets"]), (30, 1))
        self.assertEqual(row["balance"], 26)

    def test_source_location_wins_over_operation_type_warehouse(self):
        self._second_warehouse_setup()
        warehouse_a = self.stock.warehouse_id
        warehouse_b = self.env["stock.warehouse"].search(
            [("code", "=", "WBS"), ("company_id", "=", self.company.id)]
        )
        self.assertTrue(warehouse_a)
        self.assertEqual(len(warehouse_b), 1)
        # Type d'opération de A, emplacement source dans B : Odoo réserve en B.
        picking = self._direct_delivery(warehouse_a.out_type_id, warehouse_b.lot_stock_id)
        self.assertEqual(picking.picking_type_id.warehouse_id, warehouse_a)
        self.assertEqual(picking.location_id, warehouse_b.lot_stock_id)
        self.assertEqual(picking._wms_stock_balance_warehouse(), warehouse_b)
        row = self._row(picking, self.product_shared)
        # Les 20 cartons de B seulement ; les 30 de A ne sont pas comptés.
        self.assertEqual((row["available"], row["pallets"]), (20, 1))
        self.assertEqual(row["balance"], 16)

    def test_unresolved_warehouse_shows_nothing(self):
        out_type = self._second_warehouse_setup()
        outside = self.env["stock.location"].create(
            {
                "name": "Hors entrepôt solde",
                "usage": "internal",
                "company_id": self.company.id,
            }
        )
        self.assertFalse(outside.warehouse_id)
        picking = self._direct_delivery(out_type, outside)
        self.assertEqual(picking.location_id, outside)
        self.assertTrue(picking._wms_stock_balance_applies())
        self.assertEqual(picking._wms_stock_balance_rows(), [])
        self.assertFalse(picking.wms_stock_balance_html)
        self.assertFalse(picking.wms_stock_last_lot)

    def test_source_outside_warehouse_ignores_operation_type_warehouse(self):
        self._second_warehouse_setup()
        warehouse_a = self.stock.warehouse_id
        self.assertTrue(warehouse_a)
        outside = self.env["stock.location"].create(
            {
                "name": "Hors entrepôt type A",
                "usage": "internal",
                "company_id": self.company.id,
            }
        )
        self.assertFalse(outside.warehouse_id)
        # Type d'opération de A, source hors de tout entrepôt : les 30 cartons
        # de A ne sont pas comptés, le bon n'en part pas.
        picking = self._direct_delivery(warehouse_a.out_type_id, outside)
        self.assertEqual(picking.picking_type_id.warehouse_id, warehouse_a)
        self.assertEqual(picking.location_id, outside)
        self.assertTrue(picking._wms_stock_balance_applies())
        self.assertFalse(picking._wms_stock_balance_warehouse())
        self.assertEqual(picking._wms_stock_balance_rows(), [])
        self.assertFalse(picking.wms_stock_balance_html)
        self.assertFalse(picking.wms_stock_last_lot)

    def test_move_source_in_another_warehouse_shows_nothing(self):
        self._second_warehouse_setup()
        warehouse_a = self.stock.warehouse_id
        warehouse_b = self.env["stock.warehouse"].search(
            [("code", "=", "WBS"), ("company_id", "=", self.company.id)]
        )
        self.assertTrue(warehouse_a)
        self.assertEqual(len(warehouse_b), 1)
        picking = self._direct_delivery(warehouse_a.out_type_id, self.stock)
        # Bon en A, mais son mouvement ouvert prend en B : le solde de A
        # serait faux pour lui, aucun chiffre n'est donné.
        picking.move_ids.location_id = warehouse_b.lot_stock_id
        self.assertEqual(picking._wms_stock_balance_warehouse(), warehouse_a)
        self.assertEqual(picking.move_ids.location_id.warehouse_id, warehouse_b)
        self.assertTrue(picking._wms_stock_balance_applies())
        self.assertEqual(picking._wms_stock_balance_rows(), [])
        self.assertFalse(picking.wms_stock_balance_html)
        self.assertFalse(picking.wms_stock_last_lot)

    def test_reading_writes_nothing_and_stock_user_sees_it(self):
        picking = self._delivery("PS-082", 20)
        reserved = picking.move_line_ids.mapped("quantity")
        residual = self.alpha_shared.residual_carton_qty
        as_operator = picking.with_user(self.operator)
        self.assertEqual(as_operator.wms_stock_balance_cartons, 10)
        self.assertIn("PS-082", as_operator.wms_stock_balance_html)
        self.assertEqual(picking.move_line_ids.mapped("quantity"), reserved)
        self.assertEqual(self.alpha_shared.residual_carton_qty, residual)
        for name in ("wms_stock_balance_html", "wms_stock_balance_cartons", "wms_stock_last_lot"):
            field = picking._fields[name]
            self.assertFalse(field.store)
            self.assertEqual(field.groups, "stock.group_stock_user")

    def test_closed_delivery_shows_nothing(self):
        picking = self._delivery("PS-082", 5)
        picking.action_cancel()
        self.assertFalse(picking._wms_stock_balance_rows())
        self.assertFalse(picking.wms_stock_balance_html)
        self.assertFalse(picking.wms_stock_last_lot)
