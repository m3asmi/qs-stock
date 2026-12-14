# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le mouvement de stock reste traçable (exigence client du 12 octobre 2026).

Un lot qui a servi ne s'efface pas et un mouvement fait ne se supprime pas ;
les flux d'Odoo de l'opérateur (réservation, quantité, reliquat, annulation)
continuent de fonctionner. Une ligne ouverte est une réservation, pas un
mouvement : sa suppression reste celle d'Odoo.
"""

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


def _product_vals(env, name):
    vals = {"name": name, "is_storable": True, "tracking": "lot"}
    # `wms_onssa_ma`, quand il est installé, exige la catégorie sanitaire de
    # toute marchandise stockable.
    if "wms_zone_category_id" in env["product.product"]._fields:
        category = env["wms.zone.category"].search([], limit=1)
        if not category:
            category = env["wms.zone.category"].create(
                {"name": "Catégorie Traçabilité Test", "code": "TRACE_TEST"}
            )
        vals["wms_zone_category_id"] = category.id
    return vals


class TraceabilityCommon(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.operator = new_test_user(
            cls.env,
            login="cariste_tracabilite",
            groups="stock.group_stock_user,wms_security.group_cariste",
        )
        cls.manager = new_test_user(
            cls.env,
            login="responsable_tracabilite",
            groups="stock.group_stock_user,wms_security.group_responsable_logistique",
        )
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.customers = cls.env.ref("stock.stock_location_customers")
        # Les gardes ne valent que dans une société logistique 3PL : une base à
        # plusieurs sociétés installée à neuf n'en coche aucune
        # (`_wms_mark_3pl_companies`), et ces tests tourneraient sans garde.
        cls.stock.company_id.wms_3pl = True
        cls.product = cls.env["product.product"].create(
            _product_vals(cls.env, "Article traçabilité")
        )
        cls.lot = cls.env["stock.lot"].create(
            {"name": "LOT-TRACE-1", "product_id": cls.product.id}
        )
        cls.env["stock.quant"]._update_available_quantity(
            cls.product, cls.stock, 10, lot_id=cls.lot
        )

    def _delivery(self, qty, user=None):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_out").id,
                "location_id": self.stock.id,
                "location_dest_id": self.customers.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": qty,
                            "location_id": self.stock.id,
                            "location_dest_id": self.customers.id,
                        }
                    )
                ],
            }
        )
        picking = picking.with_user(user) if user else picking
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _validate(self, picking, qty):
        """Valider comme l'assistant de reliquat, sans le circuit d'approbation.

        Sur une base mise à jour, les tests ``at_install`` tournent avec tous les
        modules chargés, dont l'approbation des transferts
        (`stock_picking_tier_validation`), qui refuserait ``button_validate``.
        """
        picking.move_ids.quantity = qty
        picking.move_ids.picked = True
        picking._action_done()


@tagged("at_install", "-post_install")
class TestTraceabilityGuards(TraceabilityCommon):
    """Sur le seul cœur Odoo : la garde est ici, les flux sont ceux d'Odoo."""

    # ── Lots ──────────────────────────────────────────────────────────

    def test_used_lot_cannot_be_deleted_even_by_manager(self):
        picking = self._delivery(10)
        self._validate(picking, 10)
        line = picking.move_line_ids
        self.assertEqual(line.lot_id, self.lot)
        # Le stock du lot est sorti en entier de l'entrepôt.
        self.assertFalse(
            self.env["stock.quant"].search(
                [
                    ("lot_id", "=", self.lot.id),
                    ("location_id", "=", self.stock.id),
                    ("quantity", "!=", 0),
                ]
            )
        )
        with self.assertRaisesRegex(UserError, "history must stay traceable"):
            self.lot.with_user(self.manager).unlink()
        with self.assertRaisesRegex(UserError, "history must stay traceable"):
            self.lot.unlink()
        self.assertEqual(line.lot_id, self.lot)

    def test_unused_lot_is_deleted_by_a_manager_only(self):
        lot = self.env["stock.lot"].create(
            {"name": "LOT-TRACE-UNUSED", "product_id": self.product.id}
        )
        with self.assertRaisesRegex(UserError, "Only a stock manager can delete a lot"):
            lot.with_user(self.operator).unlink()
        self.assertTrue(lot.exists())
        lot.with_user(self.manager).unlink()
        self.assertFalse(lot.exists())

    # ── Mouvements faits ─────────────────────────────────────────────

    def test_done_move_cannot_be_deleted(self):
        picking = self._delivery(4)
        self._validate(picking, 4)
        move = picking.move_ids
        self.assertEqual(move.state, "done")
        with self.assertRaises(UserError):
            move.unlink()
        self.assertTrue(move.exists())

    def test_done_move_without_line_cannot_be_deleted(self):
        """Odoo bloque les lignes faites ; la garde couvre aussi le mouvement."""
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 1,
                "location_id": self.stock.id,
                "location_dest_id": self.customers.id,
            }
        )
        move.state = "done"
        self.assertFalse(move.move_line_ids)
        # Le refus, pas son texte : avec qs_lot_recall (l10n_ma), sa garde
        # refuse la première, avec ses propres mots.
        with self.assertRaises(UserError):
            move.unlink()
        self.assertTrue(move.exists())

    # ── Les flux d'Odoo restent ouverts à l'opérateur ────────────────

    def test_operator_reservation_flows_still_work(self):
        picking = self._delivery(5, user=self.operator)
        move = picking.move_ids
        self.assertEqual(move.quantity, 5)

        picking.do_unreserve()
        self.assertFalse(move.move_line_ids)

        picking.action_assign()
        self.assertEqual(move.quantity, 5)

        # Quantité ramenée à zéro : Odoo supprime la ligne réservée lui-même.
        move.quantity = 0
        self.assertFalse(move.move_line_ids)

        picking.action_assign()
        self._validate(picking, 3)
        self.assertEqual(move.state, "done")
        self.assertEqual(move.quantity, 3)

        backorder = picking.backorder_ids
        self.assertTrue(backorder)
        self.assertTrue(backorder.move_line_ids)
        backorder.action_cancel()
        self.assertEqual(backorder.state, "cancel")
        self.assertFalse(backorder.move_line_ids)


class TestPalletLotGuard(TraceabilityCommon):
    """Un lot porté par une palette ne s'efface pas (avec `wms_pallet`)."""

    def test_lot_on_a_pallet_cannot_be_deleted(self):
        if "wms.pallet.lot" not in self.env:
            self.skipTest("wms_pallet n'est pas installé")
        lot = self.env["stock.lot"].create(
            {"name": "LOT-TRACE-PALLET", "product_id": self.product.id}
        )
        owner = self.env["res.partner"].create({"name": "Propriétaire traçabilité"})
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": self.product.id,
                "carton_qty": 1,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "lot_line_ids": [Command.create({"lot_id": lot.id, "carton_qty": 1})],
            }
        )
        self.assertEqual(pallet.lot_line_ids.lot_id, lot)
        with self.assertRaisesRegex(UserError, "history must stay traceable"):
            lot.with_user(self.manager).unlink()
        self.assertTrue(lot.exists())
