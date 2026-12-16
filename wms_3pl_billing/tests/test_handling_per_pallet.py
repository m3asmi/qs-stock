# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""La manutention se facture à la palette (décision du 11 octobre 2026).

Chaque palette d'une réception faite du client compte une fois au tarif
d'entrée, chaque palette d'une sortie faite une fois par sortie au tarif de
sortie — jamais à l'unité ni au carton. Une palette se reconnaît à son colis :
``result_package_id`` d'une ligne de réception, ``package_id`` d'une ligne de
sortie, relié à ``wms.pallet.package_id``.
"""

import datetime

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase, _wms_category_vals
from .scan_mark import screen_scan

RATE_IN = 15.0
RATE_OUT = 25.0


@tagged("post_install", "-at_install")
class TestHandlingPerPallet(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.client = cls.env["res.partner"].create({"name": "Handling pallet client"})
        cls.goods = cls.env["product.product"].create(
            {
                "name": "Handled goods",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.handling_contract = cls.env["contract.contract"].create(
            {
                "name": "Handling per pallet",
                "partner_id": cls.client.id,
                "company_id": cls.env.company.id,
                "date_start": datetime.date(2026, 1, 1),
            }
        )
        cls.env["wms.tariff.config"].create(
            {
                "contract_id": cls.handling_contract.id,
                "tariff_model": "handling",
                "rate_handling_in": RATE_IN,
                "rate_handling_out": RATE_OUT,
            }
        ).action_validate()
        cls.handling_line = cls.env["contract.line"].create(
            {
                "contract_id": cls.handling_contract.id,
                "product_id": cls.product.id,
                "name": "Handling",
                "qty_type": "wms_handling",
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": datetime.date(2026, 1, 1),
            }
        )
        cls.handling_contract.action_wms_validate()
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.in_may = datetime.datetime(2026, 5, 10, 12)
        cls.in_april = datetime.datetime(2026, 4, 10, 12)

    # ── fixtures ────────────────────────────────────────────────────────

    def _pallet(self, cartons, owner=None):
        """Une palette annoncée dans son colis ; la réception la remplit.

        Laissée en brouillon et sans date de réception : elle n'entre pas dans
        l'assiette de l'entreposage, que ces tests ne mesurent pas.
        """
        package = self.env["stock.package"].create({})
        return self.env["wms.pallet"].create(
            {
                "owner_id": (owner or self.client).id,
                "product_id": self.goods.id,
                "carton_qty": cartons,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": package.id,
                "company_id": self.env.company.id,
            }
        )

    def _done_picking(self, code, lines, done_at, line_owner=None, partner=None):
        """Une opération faite, une ligne par ``(palette ou False, quantité)``."""
        picking_type = {
            "incoming": self.warehouse.in_type_id,
            "outgoing": self.warehouse.out_type_id,
            "internal": self.warehouse.int_type_id,
        }[code]
        stock = self.warehouse.lot_stock_id
        source, destination = {
            "incoming": (self.env.ref("stock.stock_location_suppliers"), stock),
            "outgoing": (stock, self.env.ref("stock.stock_location_customers")),
            "internal": (stock, stock),
        }[code]
        pickings = self.env["stock.picking"]
        if code == "outgoing":
            # Une sortie ne naît que d'une demande (wms_outbound_request) ; la
            # fixture la crée en superutilisateur : son origine n'est pas ce
            # que ces tests prouvent.
            pickings = pickings.sudo()
        picking_vals = {
            "partner_id": (partner or self.client).id,
            "picking_type_id": picking_type.id,
            "location_id": source.id,
            "location_dest_id": destination.id,
        }
        if code == "incoming":
            picking_vals["wms_valeur_declaree"] = 1000.0
        picking = pickings.create(picking_vals).sudo(False)
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.goods.id,
                "uom_id": self.goods.uom_id.id,
                "product_uom_qty": sum(quantity for _pallet, quantity in lines),
                "location_id": source.id,
                "location_dest_id": destination.id,
            }
        )
        picking.action_confirm()
        # Les lignes proposées par la réservation sont remplacées par celles
        # du scénario : une par palette touchée.
        move.move_line_ids.unlink()
        owner = self.client if line_owner is None else line_owner
        self.env["stock.move.line"].create(
            [
                {
                    "move_id": move.id,
                    "picking_id": picking.id,
                    "product_id": self.goods.id,
                    "uom_id": self.goods.uom_id.id,
                    "location_id": source.id,
                    "location_dest_id": destination.id,
                    "quantity": quantity,
                    "owner_id": owner.id,
                    "package_id": (
                        pallet.package_id.id if pallet and code != "incoming" else False
                    ),
                    "result_package_id": (
                        pallet.package_id.id if pallet and code != "outgoing" else False
                    ),
                }
                for pallet, quantity in lines
            ]
        )
        if code != "incoming" and "barcode_scanned" in self.env["stock.move.line"]._fields:
            # wms_scan_enforce, absent des dépendances, arme les sorties.
            screen_scan(picking.move_line_ids).write({"barcode_scanned": True})
        self._validate_fixture_picking(picking)
        picking.write({"date_done": done_at})
        picking.move_line_ids.write({"date": done_at})
        return picking

    def _received(self, cartons_by_pallet, done_at):
        pallets = self.env["wms.pallet"]
        for cartons in cartons_by_pallet:
            pallets |= self._pallet(cartons)
        self._done_picking(
            "incoming", [(pallet, pallet.carton_qty) for pallet in pallets], done_at
        )
        return pallets

    def _may_handling(self):
        return self.handling_line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )

    # ── la règle ────────────────────────────────────────────────────────

    def test_reception_of_ten_cartons_on_one_pallet_bills_one_pallet(self):
        pallet = self._pallet(10)
        self._done_picking("incoming", [(pallet, 6.0), (pallet, 4.0)], self.in_may)
        self.assertEqual(self._may_handling(), 1 * RATE_IN)
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.handling_contract, self.period_start, self.period_end
        )
        hand = move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == self.handling_line
        )
        self.assertEqual(hand.quantity, RATE_IN)
        self.assertEqual(hand.price_unit, 1.0)

    def test_two_pallets_shipped_in_one_picking_bill_two_pallets(self):
        first, second = self._received([6, 4], self.in_april)
        self._done_picking("outgoing", [(first, 6.0), (second, 4.0)], self.in_may)
        self.assertEqual(self._may_handling(), 2 * RATE_OUT)

    def test_partial_pallet_counts_once_per_outgoing_picking(self):
        (pallet,) = self._received([10], self.in_april)
        self._done_picking("outgoing", [(pallet, 1.0), (pallet, 2.0)], self.in_may)
        self._done_picking("outgoing", [(pallet, 3.0)], self.in_may)
        self.assertEqual(self._may_handling(), 2 * RATE_OUT)

    def test_reception_and_shipment_in_the_period_add_up(self):
        self._received([5, 5, 5], self.in_may)
        (shipped,) = self._received([8], self.in_april)
        self._done_picking("outgoing", [(shipped, 8.0)], self.in_may)
        self.assertEqual(self._may_handling(), 3 * RATE_IN + 1 * RATE_OUT)

    def test_internal_transfer_and_inventory_bill_no_handling(self):
        (pallet,) = self._received([4], self.in_april)
        self._done_picking("internal", [(pallet, 4.0)], self.in_may)
        package = self.env["stock.package"].create({})
        self.env["wms.pallet"].create(
            {
                "owner_id": self.client.id,
                "product_id": self.goods.id,
                "carton_qty": 7,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": package.id,
                "company_id": self.env.company.id,
            }
        )
        # Stock initial : un mouvement d'inventaire, sans réception.
        self.env["stock.quant"].with_context(inventory_mode=True).create(
            {
                "product_id": self.goods.id,
                "location_id": self.warehouse.lot_stock_id.id,
                "package_id": package.id,
                "owner_id": self.client.id,
                "inventory_quantity": 7.0,
            }
        ).action_apply_inventory()
        self.env["stock.move.line"].search(
            [("result_package_id", "=", package.id)]
        ).write({"date": self.in_may})
        self.assertEqual(self._may_handling(), 0.0)
        # Le contrat ne porte que la manutention : sans ligne HAND, pas de facture.
        self.assertFalse(
            self.env["contract.contract"]._generate_invoice_draft(
                self.handling_contract, self.period_start, self.period_end
            )
        )

    # ── le propriétaire décide, pas le partenaire de la réception ───────

    def _invoiced_handling(self):
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.handling_contract, self.period_start, self.period_end
        )
        return move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == self.handling_line
        )

    def test_reception_naming_a_contact_of_the_client_is_billed_once(self):
        contact = self.env["res.partner"].create(
            {"name": "Handling client contact", "parent_id": self.client.id}
        )
        first, second = self._pallet(6), self._pallet(4)
        self._done_picking(
            "incoming", [(first, 6.0), (second, 4.0)], self.in_may, partner=contact
        )
        self.assertEqual(self._may_handling(), 2 * RATE_IN)
        hand = self._invoiced_handling()
        self.assertEqual(len(hand), 1)
        self.assertEqual(hand.quantity, 2 * RATE_IN)

    def test_contact_with_its_own_contract_never_bills_the_client_pallet(self):
        contact = self.env["res.partner"].create(
            {"name": "Handling contact with contract", "parent_id": self.client.id}
        )
        contract = self.env["contract.contract"].create(
            {
                "name": "Handling of the contact",
                "partner_id": contact.id,
                "company_id": self.env.company.id,
                "date_start": datetime.date(2026, 1, 1),
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "handling",
                "rate_handling_in": RATE_IN,
                "rate_handling_out": RATE_OUT,
            }
        ).action_validate()
        contact_line = self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": "Handling",
                "qty_type": "wms_handling",
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": datetime.date(2026, 1, 1),
            }
        )
        contract.action_wms_validate()
        pallet = self._pallet(5)
        self._done_picking("incoming", [(pallet, 5.0)], self.in_may, partner=contact)
        self.assertEqual(self._may_handling(), 1 * RATE_IN)
        self.assertEqual(
            contact_line._get_quantity_to_invoice(
                self.period_start, self.period_end, self.period_end
            ),
            0.0,
        )

    def test_reception_without_listing_from_a_supplier_is_billed(self):
        supplier = self.env["res.partner"].create({"name": "Handling supplier"})
        pallet = self._pallet(3)
        self._done_picking("incoming", [(pallet, 3.0)], self.in_may, partner=supplier)
        self.assertEqual(self._may_handling(), 1 * RATE_IN)

    def test_supplier_reception_of_another_client_is_neither_billed_nor_an_error(self):
        other = self.env["res.partner"].create({"name": "Handling other client"})
        supplier = self.env["res.partner"].create({"name": "Handling supplier"})
        pallet = self._pallet(2, owner=other)
        self._done_picking(
            "incoming", [(pallet, 2.0)], self.in_may, line_owner=other, partner=supplier
        )
        self.assertEqual(self._may_handling(), 0.0)

    # ── la preuve manquante ─────────────────────────────────────────────

    def test_incoming_line_without_pallet_raises_naming_the_picking(self):
        picking = self._done_picking("incoming", [(False, 3.0)], self.in_may)
        with self.assertRaisesRegex(UserError, picking.name):
            self.env["contract.contract"]._generate_invoice_draft(
                self.handling_contract, self.period_start, self.period_end
            )
        self.assertFalse(
            self.env["account.move"].search(
                [("x_wms_contract_id", "=", self.handling_contract.id)]
            )
        )

    def test_outgoing_line_without_pallet_raises_naming_the_picking(self):
        self._done_picking("incoming", [(False, 3.0)], self.in_april)
        picking = self._done_picking("outgoing", [(False, 3.0)], self.in_may)
        with self.assertRaisesRegex(UserError, picking.name):
            self.handling_line._qty_handling(
                self.handling_line._get_tariff_config(self.period_start),
                self.period_start,
                self.period_end,
            )

    def test_pallet_of_another_client_is_inconsistent_owner_evidence(self):
        other = self.env["res.partner"].create({"name": "Another client"})
        pallet = self._pallet(2)
        self._done_picking("incoming", [(pallet, 2.0)], self.in_may)
        # Donnée ancienne : la garde de contenu de wms_pallet refuse désormais
        # de remplir la palette d'un autre client ; l'incohérence se pose donc
        # après coup, en base, comme elle peut exister avant cette garde.
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE wms_pallet SET owner_id = %s WHERE id = %s", (other.id, pallet.id)
        )
        pallet.invalidate_recordset(["owner_id"])
        with self.assertRaisesRegex(UserError, "owner evidence"):
            self._may_handling()

    def test_month_end_counts_the_missing_pallet_as_an_error(self):
        period_start, _period_end = self.env["contract.contract"]._wms_billing_period()
        done_at = datetime.datetime.combine(period_start, datetime.time(12))
        # Une palette bien reçue : sans la garde, le contrat serait facturé.
        self._received([2], done_at)
        self._done_picking("incoming", [(False, 3.0)], done_at)
        result = self.env["contract.contract"].action_wms_billing_month_end()
        self.assertGreaterEqual(result["error_count"], 1)
        self.assertFalse(
            self.env["account.move"].search(
                [("x_wms_contract_id", "=", self.handling_contract.id)]
            )
        )
