# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""CDC v3 §7.2, décision du client du 17/11 : « Reliquat auto + écart ».

Sur une sortie 3PL, la demande non préparée part au reliquat à la validation,
sans l'assistant de reliquat et sans écart de chargement pour ce reste. Un
écart n'est demandé que si le chargement diffère de ce qui est préparé : plus
que la demande, un autre lot, une autre palette.
"""

import ast
from datetime import date

from lxml import etree

from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import HEADER, OutboundRequestCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestOutboundAutoBackorder(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.wms_3pl = True
        cls.pallet_b = cls._make_pallet(
            cls.product_b, 20, owner=cls.alpha, expiry_date=date(2027, 6, 1), name="B01"
        )
        cls.product_lot = cls._make_product("Article Lot 577", "PL-577")
        cls.lot_001, cls.lot_002 = cls.env["stock.lot"].create(
            [
                {"name": "LOT-577-1", "product_id": cls.product_lot.id},
                {"name": "LOT-577-2", "product_id": cls.product_lot.id},
            ]
        )
        cls.pallet_lot_001 = cls._make_pallet(
            cls.product_lot, 30, owner=cls.alpha, lot=cls.lot_001, name="L01"
        )
        cls.pallet_lot_002 = cls._make_pallet(
            cls.product_lot, 30, owner=cls.alpha, lot=cls.lot_002, name="L02"
        )

    def _row(self, product_ref, qty, lot=""):
        return ["REF-577", product_ref, "", qty, "carton", "", lot, ""]

    def _prepared(self, rows):
        request = self._make_request()
        self._import(request, [list(HEADER)] + rows)
        picking = request.action_generate_picking()
        self.assertEqual(picking.picking_type_id.create_backorder, "ask")
        picking.action_assign()
        picking.move_ids.picked = True
        return request, picking

    def _validate(self, picking):
        picking._wms_leaving_lines().write({"barcode_scanned": True})
        result = picking.button_validate()
        self.assertNotEqual(
            isinstance(result, dict) and result.get("res_model"),
            "stock.backorder.confirmation",
            "a 3PL delivery never asks for its backorder",
        )
        return result

    def _dimensions(self, picking):
        return set(picking._wms_refresh_loading_discrepancies().mapped("dimension"))

    # ------------------------------------------------------------------
    # I1, I3 : le reste non préparé part au reliquat, sans écart
    # ------------------------------------------------------------------
    def test_partial_preparation_goes_to_backorder_without_gap(self):
        request, picking = self._prepared([self._row("PA-082", 10)])
        picking.move_line_ids.qty_picked = 6
        self.assertFalse(self._dimensions(picking))
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.wms_loading_discrepancy_ids)
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(backorder.move_ids.product_uom_qty, 4)
        self.assertEqual(backorder.wms_outbound_request_id, request)
        self.assertEqual(backorder.owner_id, self.alpha)
        self.assertEqual(backorder.picking_type_id, picking.picking_type_id)
        self.assertEqual(
            backorder._wms_exit_scan_required(), picking._wms_exit_scan_required()
        )
        # Le contrôle relancé sur la sortie validée (liste des écarts) ne
        # fait pas renaître le reste parti au reliquat.
        self.assertFalse(picking._wms_refresh_loading_discrepancies())
        self.assertFalse(picking.wms_loading_discrepancy_ids)

    def test_an_unprepared_line_goes_whole_to_backorder(self):
        """Rien de pris sur une ligne : ni quantité, ni palette, ni lot ne
        manquent au chargement, la ligne entière attend au reliquat."""
        _request, picking = self._prepared(
            [self._row("PA-082", 10), self._row("PB-082", 5)]
        )
        move_b = picking.move_ids.filtered(lambda move: move.product_id == self.product_b)
        move_b.picked = False
        move_b.move_line_ids.picked = False
        self.assertFalse(self._dimensions(picking))
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.backorder_ids.move_ids.product_id, self.product_b)
        self.assertEqual(picking.backorder_ids.move_ids.product_uom_qty, 5)
        self.assertFalse(picking._wms_refresh_loading_discrepancies())

    def test_a_backorder_delivered_in_two_times_leaves_its_origin_clean(self):
        """Le reliquat livré en partie a lui-même son reliquat : le reste de
        la sortie d'origine est réparti sur la chaîne, sans écart."""
        _request, picking = self._prepared([self._row("PA-082", 10)])
        picking.move_line_ids.qty_picked = 6
        self._validate(picking)
        backorder = picking.backorder_ids
        backorder.action_assign()
        backorder.move_ids.picked = True
        backorder.move_line_ids.qty_picked = 2
        self._validate(backorder)
        self.assertEqual(backorder.state, "done")
        self.assertEqual(backorder.backorder_ids.move_ids.product_uom_qty, 2)
        self.assertFalse(picking._wms_refresh_loading_discrepancies())

    def test_a_shortfall_closed_at_scan_is_not_covered_by_another_line(self):
        """Deux lignes du même article, une par lot : le reste de l'une part
        au reliquat, celui de l'autre est abandonné à l'écran de scan. Le
        reliquat de la première ne couvre pas le manque de la seconde."""
        request, picking = self._prepared(
            [
                self._row("PL-577", 10, lot=self.lot_001.name),
                self._row("PL-577", 10, lot=self.lot_002.name),
            ]
        )
        kept, closed = request.line_ids.sorted("id").mapped("move_id")
        self.assertEqual(kept.picking_id, picking)
        closed.sudo().barcode_backorder_action = "skip_backorder"
        kept.move_line_ids.qty_picked = 6
        closed.move_line_ids.qty_picked = 7
        picking._wms_leaving_lines().write({"barcode_scanned": True})
        self.assertEqual(self._dimensions(picking), {"quantity"})
        gaps = picking.wms_loading_discrepancy_ids.filtered(
            lambda gap: gap.state == "open"
        )
        self.assertEqual((gaps.requested_value, gaps.loaded_value), ("10", "7"))
        gaps.sudo().write({"acceptance_reason": "Accord client pour 7."})
        gaps.sudo().action_accept()
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.backorder_ids.move_ids.product_uom_qty, 4)
        # Le contrôle relancé sur la sortie validée garde l'écart accepté :
        # le reliquat de 4 de la première ligne ne couvre pas la seconde.
        picking._wms_refresh_loading_discrepancies()
        self.assertEqual(gaps.state, "accepted")

    def test_a_line_without_move_is_not_covered_by_another_lines_backorder(self):
        """Deux lignes du même article, une par lot : le mouvement de la
        première est retiré du bon, son manque accepté ; la seconde, préparée
        à 6 sur 10, part au reliquat. Ce reliquat de 4 n'est pas celui de la
        première : relancé sur la sortie validée, le contrôle garde son écart
        accepté, et le reliquat ne la réclame pas."""
        request, picking = self._prepared(
            [
                self._row("PL-577", 10, lot=self.lot_001.name),
                self._row("PL-577", 10, lot=self.lot_002.name),
            ]
        )
        removed_line, served_line = request.line_ids.sorted("id")
        removed = removed_line.move_id
        removed._action_cancel()
        removed.unlink()
        served_line.move_id.move_line_ids.qty_picked = 6
        picking._wms_leaving_lines().write({"barcode_scanned": True})
        gaps = picking._wms_refresh_loading_discrepancies()
        self.assertEqual(gaps.request_line_id, removed_line)
        self.assertEqual(
            (gaps.dimension, gaps.requested_value, gaps.loaded_value),
            ("quantity", "10", "0"),
        )
        gaps.sudo().write({"acceptance_reason": "Lot 1 retiré par le client."})
        gaps.sudo().action_accept()
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        backorder = picking.backorder_ids
        self.assertEqual(backorder.move_ids.product_uom_qty, 4)
        picking._wms_refresh_loading_discrepancies()
        self.assertEqual(gaps.state, "accepted")
        backorder.action_assign()
        backorder.move_ids.picked = True
        self.assertFalse(self._dimensions(backorder))

    # ------------------------------------------------------------------
    # Le reliquat se compare au reste de la demande (décision du 17/11)
    # ------------------------------------------------------------------
    def _backorder(self, rows, picked):
        """La sortie d'origine validée à ``picked`` par article, son reliquat
        réservé et pris en entier."""
        request, picking = self._prepared(rows)
        for move in picking.move_ids:
            move.move_line_ids.qty_picked = picked[move.product_id.default_code]
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        backorder.action_assign()
        backorder.move_ids.picked = True
        return request, picking, backorder

    def test_a_backorder_is_compared_to_the_rest_of_the_request(self):
        request, picking, backorder = self._backorder(
            [self._row("PA-082", 10), self._row("PB-082", 5)],
            {"PA-082": 6, "PB-082": 5},
        )
        self.assertEqual(backorder._wms_loading_reference(), request)
        # Seul le reste de l'article A est dû : B, livré en entier, n'y
        # manque pas.
        self.assertEqual(backorder.move_ids.product_id, self.product_a)
        self.assertFalse(self._dimensions(backorder))
        # Le menu « Contrôle au chargement » le propose et le compare.
        view = self.env.ref("wms_scan_enforce.view_wms_loading_control_wizard_form")
        field = etree.fromstring(view.arch_db.encode()).xpath(
            ".//field[@name='picking_id']"
        )[0]
        eligible = self.env["stock.picking"].search(
            ast.literal_eval(field.get("domain"))
            + [("id", "in", (picking | backorder).ids)]
        )
        self.assertEqual(eligible, picking | backorder)
        wizard = self.env["wms.loading.control.wizard"].create(
            {"picking_id": backorder.id}
        )
        self.assertEqual(wizard.action_run()["tag"], "display_notification")
        self._validate(backorder)
        self.assertEqual(backorder.state, "done")
        self.assertFalse(backorder.wms_loading_discrepancy_ids)

    def test_a_backorder_loaded_in_excess_raises_the_gap(self):
        _request, _picking, backorder = self._backorder(
            [self._row("PA-082", 10)], {"PA-082": 6}
        )
        backorder.move_line_ids.qty_picked = 5
        gaps = backorder._wms_refresh_loading_discrepancies()
        self.assertEqual(gaps.mapped("dimension"), ["quantity"])
        self.assertEqual((gaps.requested_value, gaps.loaded_value), ("4", "5"))
        with self.assertRaisesRegex(UserError, "Contrôle au chargement"):
            self._validate(backorder)

    def test_a_backorder_loaded_with_another_lot_raises_the_gap(self):
        _request, _picking, backorder = self._backorder(
            [self._row("PL-577", 10, lot=self.lot_001.name)], {"PL-577": 6}
        )
        backorder.move_ids.restrict_lot_id = False
        backorder.move_line_ids.write(
            {
                "lot_id": self.lot_002.id,
                "package_id": self.pallet_lot_002.package_id.id,
                "qty_picked": 4,
            }
        )
        self.assertEqual(self._dimensions(backorder), {"lot"})
        with self.assertRaisesRegex(UserError, "Contrôle au chargement"):
            self._validate(backorder)

    def test_a_partial_backorder_backorders_again_and_the_next_is_judged_on_its_rest(self):
        request, _picking, backorder = self._backorder(
            [self._row("PA-082", 10)], {"PA-082": 6}
        )
        backorder.move_line_ids.qty_picked = 1
        self.assertFalse(self._dimensions(backorder))
        self._validate(backorder)
        self.assertEqual(backorder.state, "done")
        self.assertFalse(backorder.wms_loading_discrepancy_ids)
        self.assertFalse(backorder._wms_refresh_loading_discrepancies())
        second = backorder.backorder_ids
        self.assertEqual(second.move_ids.product_uom_qty, 3)
        self.assertEqual(second._wms_loading_reference(), request)
        second.action_assign()
        second.move_ids.picked = True
        second.move_line_ids.qty_picked = 4
        gaps = second._wms_refresh_loading_discrepancies()
        self.assertEqual((gaps.requested_value, gaps.loaded_value), ("3", "4"))
        second.move_line_ids.qty_picked = 3
        self.assertFalse(second._wms_refresh_loading_discrepancies())
        self._validate(second)
        self.assertEqual(second.state, "done")
        self.assertFalse(second.backorder_ids)

    def test_a_backorder_move_never_goes_to_a_line_closed_without_backorder(self):
        """Deux lignes du même article : l'une impose le lot 1 et garde 4 au
        reliquat, l'autre, sans lot, a vu son manque abandonné au scan. Le
        mouvement du reliquat, sa restriction de lot levée et chargé d'un
        autre lot, reste à la ligne du lot 1 : l'écart de lot se voit."""
        request, picking = self._prepared(
            [
                self._row("PL-577", 10, lot=self.lot_001.name),
                self._row("PL-577", 10),
            ]
        )
        lot_line, free_line = request.line_ids.sorted("id")
        self.assertEqual(lot_line.lot_id, self.lot_001)
        self.assertFalse(free_line.lot_id)
        free_line.move_id.sudo().barcode_backorder_action = "skip_backorder"
        picking.move_line_ids.qty_picked = 0
        lot_line.move_id.move_line_ids[:1].qty_picked = 6
        free_line.move_id.move_line_ids[:1].qty_picked = 6
        picking._wms_leaving_lines().write({"barcode_scanned": True})
        gaps = picking._wms_refresh_loading_discrepancies()
        self.assertEqual(gaps.request_line_id, free_line)
        gaps.sudo().write({"acceptance_reason": "Accord client pour 6."})
        gaps.sudo().action_accept()
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        backorder = picking.backorder_ids
        self.assertEqual(backorder.move_ids.product_uom_qty, 4)
        self.assertEqual(backorder.move_ids.restrict_lot_id, self.lot_001)
        backorder.action_assign()
        backorder.move_ids.picked = True
        backorder.move_ids.restrict_lot_id = False
        backorder.move_line_ids.write(
            {
                "lot_id": self.lot_002.id,
                "package_id": self.pallet_lot_002.package_id.id,
                "qty_picked": 4,
            }
        )
        self.assertEqual(
            backorder._wms_line_moves(backorder._wms_request_lines(request)),
            {lot_line: backorder.move_ids, free_line: self.env["stock.move"]},
        )
        self.assertEqual(self._dimensions(backorder), {"lot"})
        with self.assertRaisesRegex(UserError, "Contrôle au chargement"):
            self._validate(backorder)

    def test_an_owed_backorder_line_without_move_is_a_gap(self):
        """La ligne qui doit encore au reliquat et dont le mouvement a disparu
        n'est pas sautée : elle manque au chargement."""
        request, _picking, backorder = self._backorder(
            [self._row("PA-082", 10), self._row("PB-082", 5)],
            {"PA-082": 6, "PB-082": 2},
        )
        line_b = request.line_ids.filtered(
            lambda line: line.product_id == self.product_b
        )
        move_b = backorder.move_ids.filtered(
            lambda move: move.product_id == self.product_b
        )
        move_b._action_cancel()
        move_b.unlink()
        gaps = backorder._wms_refresh_loading_discrepancies()
        self.assertEqual(gaps.request_line_id, line_b)
        self.assertEqual(
            (gaps.dimension, gaps.requested_value, gaps.loaded_value),
            ("quantity", "3", "0"),
        )

    def test_two_backordered_lines_of_one_article_each_keep_their_rest(self):
        """Deux lignes du même article, l'une au lot 1, l'autre sans lot,
        chacune en partie préparée : chaque mouvement du reliquat revient à la
        ligne dont il reprend le reste, sans écart."""
        request, _picking, backorder = self._backorder(
            [
                self._row("PL-577", 10, lot=self.lot_001.name),
                self._row("PL-577", 8),
            ],
            {"PL-577": 6},
        )
        lot_line, free_line = request.line_ids.sorted("id")
        self.assertEqual(
            sorted(backorder.move_ids.mapped("product_uom_qty")), [2.0, 4.0]
        )
        moves = backorder._wms_line_moves(backorder._wms_request_lines(request))
        self.assertEqual(moves[lot_line].product_uom_qty, 4)
        self.assertEqual(moves[free_line].product_uom_qty, 2)
        self.assertFalse(self._dimensions(backorder))

    def _backorder_of_60(self, loaded):
        """60 cartons de A sur deux palettes proposées, 50 et 10 : la sortie
        d'origine charge ``loaded`` de la palette entamée, le reste part au
        reliquat, réservé et pris."""
        _request, picking = self._prepared([self._row("PA-082", 60)])
        line = picking.wms_outbound_request_id.line_ids
        self.assertEqual(len(line.proposed_pallet_ids), 2)
        picking.move_line_ids.sorted("quantity")[1:].unlink()
        self.assertEqual(picking.move_line_ids.quantity, 10)
        picking.move_line_ids.qty_picked = loaded
        self._validate(picking)
        backorder = picking.backorder_ids
        self.assertEqual(backorder.move_ids.product_uom_qty, 60 - loaded)
        backorder.action_assign()
        backorder.move_ids.picked = True
        return backorder

    def test_a_short_backorder_closed_without_backorder_misses_its_pallet(self):
        """Le reliquat sans reliquat qui le suive : une palette en moins sur
        la proposition est un écart, comme sur la sortie d'origine (guide
        03-sortie, « Sans reliquat »)."""
        backorder = self._backorder_of_60(5)
        self.assertEqual(len(backorder.move_line_ids.package_id), 2)
        backorder.move_ids.sudo().barcode_backorder_action = "skip_backorder"
        backorder.move_line_ids.sorted("quantity")[:1].unlink()
        backorder.move_line_ids.qty_picked = 45
        self.assertEqual(self._dimensions(backorder), {"quantity", "pallet"})

    def test_a_backorder_serving_its_whole_rest_on_fewer_pallets_is_no_gap(self):
        """La proposition vaut pour la ligne entière : le reliquat qui charge
        tout son reste sur une palette sur deux proposées n'a pas d'écart."""
        backorder = self._backorder_of_60(10)
        self.assertEqual(len(backorder.move_line_ids.package_id), 1)
        self.assertFalse(self._dimensions(backorder))

    def test_a_copy_of_the_exit_stays_uncompared(self):
        request, picking = self._prepared([self._row("PA-082", 10)])
        duplicate = picking.copy({"wms_outbound_request_id": request.id})
        self.assertFalse(duplicate._wms_loading_reference())

    def test_fewer_pallets_than_proposed_on_a_partial_load_is_no_gap(self):
        """Miroir de ``test_pallet_gap_when_the_pallet_count_differs`` : une
        palette chargée sur deux proposées, le reste au reliquat. La
        validation d'une palette partielle au scan est prouvée par
        ``test_plus_n_counts_only_the_scanned_pallet``."""
        _request, picking = self._prepared([self._row("PA-082", 60)])
        line = picking.wms_outbound_request_id.line_ids
        self.assertEqual(len(line.proposed_pallet_ids), 2)
        picking.move_line_ids[1:].unlink()
        picking.move_line_ids.qty_picked = 50
        self.assertFalse(self._dimensions(picking))

    # ------------------------------------------------------------------
    # I2, I4 : un chargement qui diffère de la préparation reste un écart
    # ------------------------------------------------------------------
    def test_over_preparation_stays_a_gap(self):
        _request, picking = self._prepared([self._row("PA-082", 10)])
        picking.move_line_ids.qty_picked = 11
        gaps = picking._wms_refresh_loading_discrepancies()
        self.assertEqual(gaps.mapped("dimension"), ["quantity"])
        self.assertEqual((gaps.requested_value, gaps.loaded_value), ("10", "11"))
        with self.assertRaisesRegex(UserError, "Contrôle au chargement"):
            self._validate(picking)

    def test_a_wrong_lot_on_a_partial_load_stays_a_gap(self):
        _request, picking = self._prepared(
            [self._row("PL-577", 10, lot=self.lot_002.name)]
        )
        picking.move_ids.restrict_lot_id = False
        line = picking.move_line_ids
        line.write({"lot_id": self.lot_001.id, "package_id": self.pallet_lot_001.package_id.id})
        line.qty_picked = 6
        self.assertEqual(self._dimensions(picking), {"lot"})
        with self.assertRaisesRegex(UserError, "Contrôle au chargement"):
            self._validate(picking)
        self.assertFalse(picking.backorder_ids)

    # ------------------------------------------------------------------
    # Un manque que rien ne reporte reste un écart
    # ------------------------------------------------------------------
    def test_a_shortfall_on_a_no_backorder_type_stays_a_gap(self):
        _request, picking = self._prepared([self._row("PA-082", 10)])
        picking.picking_type_id.create_backorder = "never"
        picking.move_line_ids.qty_picked = 9
        self.assertEqual(self._dimensions(picking), {"quantity"})

    def test_a_shortfall_closed_without_backorder_at_scan_stays_a_gap(self):
        """« Pas de reliquat » choisi à l'écran de scan abandonne le reste."""
        _request, picking = self._prepared([self._row("PA-082", 10)])
        picking.move_ids.sudo().barcode_backorder_action = "skip_backorder"
        picking.move_line_ids.qty_picked = 9
        self.assertEqual(self._dimensions(picking), {"quantity"})

    def test_outside_3pl_a_shortfall_stays_a_gap_and_odoo_asks(self):
        """I5 : hors société 3PL, rien ne change."""
        _request, picking = self._prepared([self._row("PA-082", 10)])
        self.env.company.wms_3pl = False
        picking.move_line_ids.qty_picked = 9
        self.assertEqual(self._dimensions(picking), {"quantity"})
        self.assertEqual(picking._check_backorder(), picking)
