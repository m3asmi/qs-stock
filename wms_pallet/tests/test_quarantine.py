# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Palette en quarantaine (décision du 11 octobre 2026).

La marque est posée par le serveur seul, et la réservation native ne prend
jamais les quants d'une palette en quarantaine hors de la zone de quarantaine.
"""

from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase


class TestPalletQuarantine(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client Quarantaine"})
        category_vals = {"name": "PEC quarantaine"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_QUAR"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article quarantaine",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock = cls.env.ref("stock.stock_location_stock")

    def _pallet(self, quantity, name):
        package = self.env["stock.package"].create({"name": name})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.stock.id,
                "quantity": quantity,
                "package_id": package.id,
            }
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "carton_qty": quantity,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
            }
        )
        pallet.state = "stored"
        return pallet

    def test_chained_move_does_not_reserve_the_quarantined_package(self):
        """Un mouvement chaîné à la réception ne prend pas la palette en
        quarantaine qu'elle a reçue (réservation stricte d'Odoo)."""
        move_model = self.env["stock.move"]
        common = {"product_id": self.product.id, "uom_id": self.product.uom_id.id}
        incoming = move_model.create(
            dict(
                common,
                product_uom_qty=10,
                location_id=self.env.ref("stock.stock_location_suppliers").id,
                location_dest_id=self.stock.id,
            )
        )
        outgoing = move_model.create(
            dict(
                common,
                product_uom_qty=10,
                location_id=self.stock.id,
                location_dest_id=self.env.ref("stock.stock_location_customers").id,
                move_orig_ids=[(4, incoming.id)],
                procure_method="make_to_order",
            )
        )
        (incoming | outgoing)._action_confirm(merge=False)
        incoming._action_assign()
        package = self.env["stock.package"].create({"name": "PACK-QUAR-CHAIN"})
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "dimension_id": self.dimension.id,
                "carton_qty": 10,
                "package_id": package.id,
            }
        )
        pallet._wms_set_quarantined()
        incoming.move_line_ids.write(
            {"result_package_id": package.id, "quantity": 10, "picked": True}
        )
        incoming._action_done()
        self.assertEqual(incoming.state, "done")
        outgoing._action_assign()
        self.assertNotIn(package, outgoing.move_line_ids.package_id)
        self.assertNotEqual(outgoing.state, "assigned")

    def test_quarantined_package_cannot_be_picked_by_hand(self):
        """Une ligne saisie à la main (recherche stricte) ne contourne pas la
        quarantaine : refus nommant la palette."""
        free = self._pallet(10, "PACK-QUAR-HAND-FREE")
        held = self._pallet(10, "PACK-QUAR-HAND-HELD")
        held._wms_set_quarantined()
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 10,
                "location_id": self.stock.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
            }
        )
        move._action_confirm()
        move._action_assign()
        self.assertEqual(move.move_line_ids.package_id, free.package_id)
        line_vals = {
            "move_id": move.id,
            "product_id": self.product.id,
            "uom_id": self.product.uom_id.id,
            "location_id": self.stock.id,
            "location_dest_id": move.location_dest_id.id,
            "package_id": held.package_id.id,
            "quantity": 5,
        }
        with self.assertRaisesRegex(UserError, held.name):
            self.env["stock.move.line"].create(line_vals)
        with self.assertRaisesRegex(UserError, held.name):
            move.move_line_ids.write({"package_id": held.package_id.id})

    def test_quarantined_pallet_keeps_its_package(self):
        held = self._pallet(10, "PACK-QUAR-KEEP")
        held._wms_set_quarantined()
        other = self.env["stock.package"].create({"name": "PACK-QUAR-SWAP"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.stock.id,
                "quantity": 5,
                "package_id": other.id,
            }
        )
        with self.assertRaises(AccessError):
            held.write({"package_id": other.id})
        self.assertEqual(held.package_id.name, "PACK-QUAR-KEEP")

    def test_done_line_cannot_be_moved_onto_a_quarantined_package(self):
        free = self._pallet(10, "PACK-QUAR-DONE-FREE")
        held = self._pallet(10, "PACK-QUAR-DONE-HELD")
        held._wms_set_quarantined()
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 5,
                "location_id": self.stock.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
            }
        )
        move._action_confirm()
        move._action_assign()
        self.assertEqual(move.move_line_ids.package_id, free.package_id)
        move.move_line_ids.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")
        with self.assertRaisesRegex(UserError, held.name):
            move.move_line_ids.write({"package_id": held.package_id.id})

    def test_quarantine_mark_is_server_managed(self):
        pallet = self._pallet(10, "PACK-QUAR-GUARD")
        # Le refus nomme les trois voies du serveur : la réception pose la
        # marque, la libération et le retour validé au client l'ôtent.
        with self.assertRaisesRegex(AccessError, "reception, its release or its validated return"):
            pallet.write({"wms_quarantined": True})
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].create(
                {
                    "owner_id": self.owner.id,
                    "product_id": self.product.id,
                    "dimension_id": self.dimension.id,
                    "carton_qty": 1,
                    "wms_quarantined": True,
                }
            )
        pallet._wms_set_quarantined()
        self.assertTrue(pallet.wms_quarantined)
        self.assertEqual(pallet.state, "stored")
        self.assertFalse(pallet.copy().wms_quarantined)

    def test_quarantined_quants_are_not_available_outside_the_zone(self):
        self._pallet(10, "PACK-QUAR-FREE")
        quarantined = self._pallet(25, "PACK-QUAR-HELD")
        quant_model = self.env["stock.quant"]
        self.assertEqual(
            quant_model._get_available_quantity(self.product, self.stock), 35
        )
        quarantined._wms_set_quarantined()
        self.assertEqual(
            quant_model._get_available_quantity(self.product, self.stock), 10
        )
        # Une sortie la retrouve par son colis seulement depuis la zone de
        # quarantaine (wms_relay_zone) ; sans zone, jamais.
        self.assertEqual(
            quant_model._get_available_quantity(
                self.product, self.stock, package_id=quarantined.package_id
            ),
            0,
        )
        # Les mouvements faits (recherche stricte) voient toujours ses quants.
        self.assertEqual(
            quant_model._get_available_quantity(
                self.product,
                self.stock,
                package_id=quarantined.package_id,
                strict=True,
            ),
            25,
        )
