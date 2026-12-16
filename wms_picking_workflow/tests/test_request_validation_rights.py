# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""« Demander validation » reste un bouton public : le verrou de la validation
finale, qu'il écrit en sudo, ne l'est que pour qui peut écrire sur la
réception, et seulement là où OCA compose le circuit."""
from odoo.exceptions import AccessError
from odoo.service.model import call_kw
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged

from .test_wms_picking_workflow import _wms_category_vals


@tagged("-at_install", "post_install")
class TestRequestValidationRights(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.write({"wms_3pl": True, "wms_n3_mode": "toujours"})
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.stock = warehouse.lot_stock_id
        cls.in_type = warehouse.in_type_id
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article demande de validation",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        # Reads transfers (stock_account), writes none.
        cls.reader = new_test_user(
            cls.env,
            login="request_validation_reader",
            groups="base.group_user,account.group_account_readonly",
        )
        cls.operator = new_test_user(
            cls.env,
            login="request_validation_operator",
            groups="base.group_user,stock.group_stock_user",
        )

    def _reception(self):
        return self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier.id,
                            "location_dest_id": self.stock.id,
                        },
                    )
                ],
            }
        )

    def _rpc(self, user, picking):
        return call_kw(
            self.env["stock.picking"].with_user(user),
            "request_validation",
            [picking.ids],
            {},
        )

    def test_a_reader_does_not_lock_over_rpc(self):
        picking = self._reception()
        self.assertTrue(picking.wms_n3_requis, "precondition: N3 is required")
        self.assertTrue(picking.with_user(self.reader).has_access("read"))
        self.assertFalse(picking.with_user(self.reader).has_access("write"))
        with self.assertRaises(AccessError):
            self._rpc(self.reader, picking)
        self.assertFalse(picking.wms_n3_verrouille)

    def test_a_reader_does_not_start_a_circuit_without_n3(self):
        """Without N3 there is no lock to write: OCA alone would still create
        the reviews for a mere reader."""
        warehouse = self.in_type.warehouse_id
        customer = self.env.ref("stock.stock_location_customers")
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": warehouse.out_type_id.id,
                "location_id": self.stock.id,
                "location_dest_id": customer.id,
            }
        )
        self.assertFalse(picking.wms_n3_requis, "precondition: no N3")
        self.assertTrue(picking._check_state_from_condition())
        Review = self.env["tier.review"]
        domain = [("model", "=", "stock.picking"), ("res_id", "=", picking.id)]
        with self.assertRaises(AccessError):
            self._rpc(self.reader, picking)
        self.assertFalse(Review.search(domain))
        self.assertFalse(picking.review_ids)

    def test_an_operator_locks_over_rpc(self):
        picking = self._reception()
        self._rpc(self.operator, picking)
        self.assertTrue(picking.wms_n3_verrouille)

    def test_no_lock_outside_the_states_that_compose_a_circuit(self):
        picking = self._reception()
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")
        self._rpc(self.operator, picking)
        self.assertFalse(picking.wms_n3_verrouille)
