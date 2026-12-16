# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import freeze_time, tagged

from .common import LotRecallCommon, at


@tagged("post_install", "-at_install")
class TestLotRecallDossier(LotRecallCommon):
    """The flour lot FLOUR-1 of the mill (its lot MILL-77, made in Morocco on 1
    September) and the box lot BOX-1 make the bread lot BREAD-1; FLOUR-1 also makes
    BREAD-2. BREAD-1 leaves in two deliveries, the first partly returned."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.flour.lot_properties_definition = [
            {
                "name": "origin_country",
                "string": "Country of Origin",
                "type": "many2one",
                "comodel": "res.country",
            },
            {"name": "production_date", "string": "Production Date", "type": "date"},
        ]
        cls.flour_1 = cls._lot(
            "FLOUR-1",
            cls.flour,
            ref="MILL-77",
            lot_properties={
                "origin_country": cls.env.ref("base.ma").id,
                "production_date": "2026-09-01",
            },
        )
        cls.box_1 = cls._lot("BOX-1", cls.box)
        cls.bread_1 = cls._lot("BREAD-1", cls.bread)
        cls.bread_2 = cls._lot("BREAD-2", cls.bread)
        cls.receipt_flour = cls._receive(cls.flour_1, 100, cls.supplier_1, at(8))
        cls.receipt_box = cls._receive(cls.box_1, 50, cls.supplier_2, at(8, 30))
        cls._produce([(cls.flour_1, 30), (cls.box_1, 10)], (cls.bread_1, 20), at(10))
        cls._produce([(cls.flour_1, 20)], (cls.bread_2, 15), at(11))
        cls.delivery_1 = cls._deliver([(cls.bread_1, 8)], cls.address_1, at(14))
        cls.delivery_2 = cls._deliver([(cls.bread_1, 5)], cls.customer_2, at(15))
        cls.delivery_3 = cls._deliver([(cls.bread_2, 10)], cls.customer_2, at(16))
        cls.return_1 = cls._return(cls.delivery_1, [(cls.bread_1, 3)], at(9, days=1))

    def _dossier(self, lot, user=None):
        """The dossier of `lot`, assembled by the storekeeper at noon the next day."""
        with freeze_time(at(12, days=1)):
            action = lot.with_user(user or self.clerk).action_qs_lot_recall_dossier()
        return self.env["qs.lot.recall.dossier"].browse(action["res_id"])

    def test_upstream_materials_and_supplier_data(self):
        """ST-2.2.2, CM-12, ST-2.1.3.b: from a finished lot, the lots of materials and
        packaging consumed, their quantities, suppliers, receipts and dates, with the
        supplier's lot and the lot properties."""
        dossier = self._dossier(self.bread_1)
        self.assertRecordValues(
            dossier,
            [
                {
                    "lot_id": self.bread_1.id,
                    "user_id": self.clerk.id,
                    "company_id": self.company_a.id,
                    "date": at(12, days=1),
                }
            ],
        )
        properties = "Country of Origin: Morocco; Production Date: 2026-09-01"
        upstream = dossier.upstream_line_ids
        receipts = upstream.filtered("picking_id")
        self.assertRecordValues(
            receipts,
            [
                {
                    "lot_id": self.flour_1.id,
                    "product_id": self.flour.id,
                    "quantity": 100,
                    "partner_id": self.supplier_1.id,
                    "picking_id": self.receipt_flour.id,
                    "date": at(8),
                    "lot_ref": "MILL-77",
                    "lot_properties": properties,
                },
                {
                    "lot_id": self.box_1.id,
                    "product_id": self.box.id,
                    "quantity": 50,
                    "partner_id": self.supplier_2.id,
                    "picking_id": self.receipt_box.id,
                    "date": at(8, 30),
                    "lot_ref": False,
                    "lot_properties": False,
                },
            ],
        )
        consumed = upstream - receipts
        self.assertEqual(
            {(line.lot_id, line.quantity, line.date, line.partner_id) for line in consumed},
            {
                (self.flour_1, 30, at(10), self.env["res.partner"]),
                (self.box_1, 10, at(10), self.env["res.partner"]),
            },
        )
        flour_consumed = consumed.filtered(lambda line: line.lot_id == self.flour_1)
        self.assertEqual(flour_consumed.lot_ref, "MILL-77")
        self.assertFalse(dossier.downstream_line_ids)

    def test_every_receipt_of_a_consumed_lot(self):
        """ST-2.1.3.b, CM-12: a material lot received from two suppliers shows both
        receipts, each with its supplier, date and quantity received, beside the
        quantity consumed."""
        sugar = self._lot("SUGAR-1", self._product("Sugar"), ref="REF-S")
        bread_4 = self._lot("BREAD-4", self.bread)
        receipt_a = self._receive(sugar, 30, self.supplier_1, at(7))
        receipt_b = self._receive(sugar, 20, self.supplier_2, at(7, 30))
        self._produce([(sugar, 25)], (bread_4, 20), at(12))
        self.assertRecordValues(
            self._dossier(bread_4).upstream_line_ids,
            [
                {
                    "lot_id": sugar.id,
                    "quantity": 30,
                    "partner_id": self.supplier_1.id,
                    "picking_id": receipt_a.id,
                    "date": at(7),
                    "lot_ref": "REF-S",
                },
                {
                    "lot_id": sugar.id,
                    "quantity": 20,
                    "partner_id": self.supplier_2.id,
                    "picking_id": receipt_b.id,
                    "date": at(7, 30),
                    "lot_ref": "REF-S",
                },
                {
                    "lot_id": sugar.id,
                    "quantity": 25,
                    "partner_id": False,
                    "picking_id": False,
                    "date": at(12),
                    "lot_ref": "REF-S",
                },
            ],
        )

    def test_material_used_by_two_productions(self):
        """ST-2.2.4, CM-12: from a flour lot used by two productions, the dossier lists
        both finished lots and their customers. Lines and figures stop at the date of
        the dossier, and are recorded: a move dated later is left out, a move dated
        earlier but done after the assembly changes nothing."""
        # Done before the assembly, dated after the date of the dossier.
        self._deliver([(self.flour_1, 4)], self.customer_1, at(9, days=3))
        dossier = self._dossier(self.flour_1)
        self.assertRecordValues(
            dossier.downstream_line_ids,
            [
                {"lot_id": self.bread_1.id, "quantity": 20, "date": at(10)},
                {"lot_id": self.bread_2.id, "quantity": 15, "date": at(11)},
            ],
        )
        self.assertRecordValues(
            dossier.customer_line_ids,
            [
                {
                    "lot_id": self.bread_1.id,
                    "partner_id": self.customer_1.id,
                    "partner_shipping_id": self.address_1.id,
                    "quantity": 5,
                    "date": at(14),
                },
                {
                    "lot_id": self.bread_1.id,
                    "partner_id": self.customer_2.id,
                    "partner_shipping_id": self.customer_2.id,
                    "quantity": 5,
                    "date": at(15),
                },
                {
                    "lot_id": self.bread_2.id,
                    "partner_id": self.customer_2.id,
                    "partner_shipping_id": self.customer_2.id,
                    "quantity": 10,
                    "date": at(16),
                },
            ],
        )
        self.assertRecordValues(
            dossier.lot_line_ids,
            [
                {
                    "picking_id": self.receipt_flour.id,
                    "partner_id": self.supplier_1.id,
                    "partner_shipping_id": False,
                    "quantity": 100,
                    "date": at(8),
                    "lot_ref": "MILL-77",
                }
            ],
        )
        figures = [
            {
                "qty_received": 100,
                "qty_delivered": 0,
                "qty_in_stock": 50,
                "lot_ref": "MILL-77",
                "lot_properties": "Country of Origin: Morocco; Production Date: 2026-09-01",
            }
        ]
        self.assertRecordValues(dossier, figures)
        line_count = dossier.line_count
        # Done after the assembly, dated before the date of the dossier.
        self._deliver([(self.flour_1, 6)], self.customer_1, at(13))
        self.assertEqual(self.flour_1.product_qty, 40)
        dossier.invalidate_recordset()
        self.assertRecordValues(dossier.with_user(self.clerk), figures)
        self.assertEqual(dossier.line_count, line_count)

    def test_lot_in_two_deliveries_partly_returned(self):
        """ST-2.2.5, CM-12: a lot delivered in two deliveries, one partly returned: per
        customer, the quantity delivered net of the return; the lot itself: produced,
        delivered net and in stock at the date of the dossier, its transfers dated."""
        dossier = self._dossier(self.bread_1)
        self.assertRecordValues(
            dossier.customer_line_ids,
            [
                {
                    "lot_id": self.bread_1.id,
                    "partner_id": self.customer_1.id,
                    "partner_shipping_id": self.address_1.id,
                    "quantity": 5,
                },
                {
                    "lot_id": self.bread_1.id,
                    "partner_id": self.customer_2.id,
                    "partner_shipping_id": self.customer_2.id,
                    "quantity": 5,
                },
            ],
        )
        self.assertRecordValues(
            dossier.lot_line_ids,
            [
                {
                    "picking_id": self.delivery_1.id,
                    "partner_id": self.customer_1.id,
                    "partner_shipping_id": self.address_1.id,
                    "quantity": 8,
                    "date": at(14),
                },
                {
                    "picking_id": self.delivery_2.id,
                    "partner_id": self.customer_2.id,
                    "partner_shipping_id": self.customer_2.id,
                    "quantity": 5,
                    "date": at(15),
                },
                {
                    "picking_id": self.return_1.id,
                    "partner_id": self.customer_1.id,
                    "partner_shipping_id": self.address_1.id,
                    "quantity": 3,
                    "date": at(9, days=1),
                },
            ],
        )
        self.assertRecordValues(
            dossier.with_user(self.clerk),
            [{"qty_received": 20, "qty_delivered": 10, "qty_in_stock": 10}],
        )

    def test_return_nets_against_its_delivery(self):
        """ST-2.2.5, CM-12: a return nets against the delivery it returns, whatever the
        partner of its transfer (the parent company, or none); a return without that
        link nets against the same customer."""
        delivery = self._deliver([(self.bread_2, 4)], self.address_1, at(6, days=1))
        self._return(delivery, [(self.bread_2, 1)], at(7, days=1), self.customer_1)
        self._return(delivery, [(self.bread_2, 1)], at(8, days=1), self.env["res.partner"])
        self._transfer(
            self.warehouse.in_type_id,
            self.customer_loc,
            self.stock_loc,
            [(self.bread_2, 1)],
            self.customer_1,
            at(9, days=1),
        )
        self.assertRecordValues(
            self._dossier(self.bread_2).customer_line_ids,
            [
                {
                    "partner_id": self.customer_2.id,
                    "partner_shipping_id": self.customer_2.id,
                    "quantity": 10,
                },
                {
                    "partner_id": self.customer_1.id,
                    "partner_shipping_id": self.address_1.id,
                    "quantity": 1,
                },
            ],
        )

    def test_steps_down_to_materials_and_cycle_guard(self):
        """ST-2.2.2, ST-2.2.4, CM-12: the links are followed step by step (a dough lot
        between flour and bread), and a cycle in the links ends the walk, each lot
        listed once."""
        flour_2 = self._lot("FLOUR-2", self.flour)
        dough = self._lot("DOUGH-1", self._product("Dough"))
        bread_3 = self._lot("BREAD-3", self.bread)
        receipt = self._receive(flour_2, 40, self.supplier_1, at(7))
        self._produce([(flour_2, 40)], (dough, 60), at(9))
        bread_line = self._produce([(dough, 60)], (bread_3, 50), at(12))
        dossier = self._dossier(bread_3)
        self.assertEqual(dossier.upstream_line_ids.lot_id, dough | flour_2)
        self.assertRecordValues(
            dossier.upstream_line_ids.filtered(lambda line: line.lot_id == flour_2),
            [
                {"quantity": 40, "partner_id": self.supplier_1.id, "picking_id": receipt.id},
                {"quantity": 40, "partner_id": False, "picking_id": False},
            ],
        )
        self.assertEqual(self._dossier(flour_2).downstream_line_ids.lot_id, dough | bread_3)
        # A wrong link back from the bread to the flour receipt: a cycle.
        receipt.move_line_ids.consume_line_ids = [Command.set(bread_line.ids)]
        consumed = self._dossier(bread_3).upstream_line_ids.filtered(
            lambda line: not line.picking_id
        )
        self.assertEqual(consumed.lot_id, dough | flour_2 | bread_3)
        self.assertEqual(len(consumed), 3)
        downstream = self._dossier(flour_2).downstream_line_ids
        self.assertEqual(downstream.lot_id, dough | bread_3 | flour_2)
        self.assertEqual(len(downstream), 3)

    def test_links_read_by_batch(self):
        """CM-12: the links are read by batches of queries, not one query per lot: six
        lots produced from a material cost no more queries than two."""
        materials = []
        for count in (2, 6):
            material = self._lot(f"SALT-{count}", self.flour)
            self._receive(material, 60, self.supplier_1, at(6))
            for index in range(count):
                produced = self._lot(f"LOAF-{count}-{index}", self.bread)
                self._produce([(material, 5)], (produced, 5), at(7))
                self._deliver([(produced, 2)], self.customer_2, at(8))
            materials.append(material)
        self._dossier(self.flour_1)  # warm the caches of the access rules
        counts = []
        for material in materials:
            self.env.flush_all()
            self.env.invalidate_all()
            before = self.env.cr.sql_log_count
            dossier = self._dossier(material)
            counts.append(self.env.cr.sql_log_count - before)
            self.assertEqual(len(dossier.downstream_line_ids), int(material.name[5:]))
            self.assertEqual(len(dossier.customer_line_ids), int(material.name[5:]))
        self.assertLess(counts[1] - counts[0], 4, counts)

    def test_lots_of_a_delivery_open_their_dossier(self):
        """ST-2.2.5: from a delivery of three products, the list gives each lot
        delivered and its quantity, and each lot opens its own dossier; so does each
        lot of a dossier."""
        delivery = self._deliver(
            [(self.flour_1, 6), (self.box_1, 4), (self.bread_2, 2)], self.customer_1, at(9, days=2)
        )
        delivery = delivery.with_user(self.clerk)
        self.assertEqual(delivery.qs_recall_lot_count, 3)
        action = delivery.action_qs_lot_recall_lots()
        lots = (
            self.env["stock.lot"]
            .with_user(self.clerk)
            .with_context(**action["context"])
            .search(action["domain"])
        )
        self.assertEqual(
            {lot.name: lot.qs_recall_picking_qty for lot in lots},
            {"FLOUR-1": 6, "BOX-1": 4, "BREAD-2": 2},
        )
        for lot in lots:
            dossier_action = lot.action_qs_lot_recall_dossier()
            dossier = self.env["qs.lot.recall.dossier"].browse(dossier_action["res_id"])
            self.assertEqual(dossier.lot_id, lot)
        dossier = self._dossier(self.bread_1)
        line = dossier.upstream_line_ids.with_user(self.clerk)[0]
        opened = self.env["qs.lot.recall.dossier"].browse(line.action_lot_dossier()["res_id"])
        self.assertEqual(opened.lot_id, self.flour_1)
        # One from the delivery, one from the dossier of the bread.
        self.assertEqual(self.flour_1.with_user(self.clerk).qs_recall_dossier_count, 2)

    def test_pdf_in_one_edition_and_spreadsheet_export(self):
        """CM-12, § 9, ST-2.1.3.b: the dossier prints in one edition, every line without
        unfolding anything, with the supplier's data recorded at assembly (not the
        current ones), and its lines export to a spreadsheet, by a storekeeper."""
        dossier = self._dossier(self.flour_1)
        self.flour_1.write(
            {"ref": "MILL-99", "lot_properties": {"production_date": "2026-09-15"}}
        )
        content = (
            self.env["ir.actions.report"]
            .with_user(self.clerk)
            ._render_qweb_pdf("qs_lot_recall.action_report_lot_recall_dossier", dossier.ids)[0]
        )
        for text in (b"FLOUR-1", b"BREAD-1", b"BREAD-2", b"Grocer One Depot", b"MILL-77"):
            self.assertIn(text, content)
        self.assertIn(b"Production Date: 2026-09-01", content)
        self.assertNotIn(b"MILL-99", content)
        self.assertNotIn(b"2026-09-15", content)
        action = dossier.with_user(self.clerk).action_open_lines()
        lines = (
            self.env["qs.lot.recall.dossier.line"].with_user(self.clerk).search(action["domain"])
        )
        self.assertEqual(lines, dossier.line_ids)
        # Odoo 20.0 exports only for the group "Access to export feature".
        self.clerk.group_ids += self.env.ref("base.group_allow_export")
        rows = lines.export_data(["direction", "lot_id/name", "quantity", "partner_id/name"])[
            "datas"
        ]
        self.assertEqual(len(rows), len(dossier.line_ids))
        self.assertIn(["Customer", "BREAD-1", 5.0, "Grocer One"], rows)

    def test_dossier_kept_as_evidence(self):
        """CM-12: a dossier is a record of its date, kept as evidence of a recall:
        nobody creates one by hand nor changes or deletes it, the stock manager
        included."""
        dossier = self._dossier(self.bread_1)
        for user in (self.clerk, self.stock_manager):
            with self.assertRaises(AccessError):
                self.env["qs.lot.recall.dossier"].with_user(user).create(
                    {
                        "lot_id": self.bread_1.id,
                        "company_id": self.company_a.id,
                        "line_ids": [
                            Command.create(
                                {
                                    "direction": "customer",
                                    "lot_id": self.bread_1.id,
                                    "product_id": self.bread.id,
                                    "quantity": 1,
                                }
                            )
                        ],
                    }
                )
            with self.assertRaises(AccessError):
                self.env["qs.lot.recall.dossier.line"].with_user(user).create(
                    {
                        "dossier_id": dossier.id,
                        "direction": "customer",
                        "lot_id": self.bread_1.id,
                        "product_id": self.bread.id,
                        "quantity": 1,
                    }
                )
            with self.assertRaises(AccessError):
                dossier.with_user(user).write({"date": at(0)})
            with self.assertRaises(AccessError):
                dossier.line_ids[0].with_user(user).write({"quantity": 0})
            with self.assertRaises(AccessError):
                dossier.line_ids.with_user(user).unlink()
            with self.assertRaises(AccessError):
                dossier.with_user(user).unlink()
        self.assertTrue(dossier.exists())
        self.assertEqual(len(dossier.customer_line_ids), 2)
