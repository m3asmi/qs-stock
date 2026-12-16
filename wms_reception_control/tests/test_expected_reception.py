# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""R1 — la réception annoncée montre ce qu'elle attend, et reçoit ce qu'on a compté.

Spécification validée le 2026-09-23 (tasks/spec_circuit_reception.md) :
la confirmation d'un listing donne à sa réception un mouvement par
(article, lot) et à chaque palette son colis ; la réception reste un
brouillon, la valeur déclarée étant exigée pour la confirmer. À la
validation, elle est alignée sur la fiche de contrôle, palette par palette ; un
écart se clôt sans reliquat, sauf livraison annoncée en plusieurs fois.
"""

from datetime import date, datetime

from freezegun import freeze_time

from odoo.tests import Form, tagged

from odoo.addons.wms_reception_listing.tests.common import (
    ReceptionListingCase,
    make_xlsx,
)

HEADER = [
    "client_ref", "product_ref", "designation", "quantity", "pallet_ref",
    "cartons/palette", "lot", "dlc", "valeur declaree",
]


@tagged("post_install", "-at_install")
class TestExpectedReception(ReceptionListingCase):
    def setUp(self):
        super().setUp()
        if not self.reviewers:
            self.skipTest("wms_picking_workflow is optional in reduced configuration")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.reviewers = []
        if not cls.env.ref(
            "wms_picking_workflow.group_n2_chef_entrepot", raise_if_not_found=False
        ):
            # Installation réduite à ce module et à ses dépendances : sans
            # `wms_picking_workflow`, aucune réception ne se valide.
            return
        (cls.product_a | cls.product_b).write({"tracking": "lot"})
        # Le circuit d'approbation est obligatoire à la validation d'une
        # réception : il est joué, pas neutralisé.
        cls.reviewers = [
            cls._reviewer("N2", "group_n2_chef_entrepot", False),
            cls._reviewer("N3", "group_n3_resp_logistique", True),
        ]

    @classmethod
    def _reviewer(cls, name, group_name, manager):
        stock_group = cls.env.ref(
            "stock.group_stock_manager" if manager else "stock.group_stock_user"
        )
        tier_group = cls.env.ref("wms_picking_workflow.%s" % group_name)
        return cls.env["res.users"].create(
            {
                "name": "R1 %s" % name,
                "login": "r1_reviewer_%s" % name.lower(),
                "group_ids": [(6, 0, (stock_group | tier_group).ids)],
            }
        )

    def _confirmed_listing(self):
        rows = [
            HEADER,
            ["R1-1", "PA-001", "Produit A", 60, "PAL-R1-1", 60, "L-A1", date(2027, 3, 31), 1000],
            ["R1-2", "PA-001", "Produit A", 60, "PAL-R1-2", 60, "L-A1", date(2027, 3, 31), 1000],
            ["R1-3", "PB-002", "Produit B", 48, "PAL-R1-3", 48, "L-B1", date(2027, 2, 28), 800],
        ]
        listing = self._import(make_xlsx(rows), "r1.xlsx")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        self.assertEqual(len(pallets), 3)
        return listing, listing.picking_id, pallets

    def _pallet(self, pallets, client_ref):
        return pallets.filtered(lambda pallet: pallet.client_ref == client_ref)

    def _control(self, picking, arrival=datetime(2026, 9, 23, 8, 0)):
        action = picking.action_wms_control_reception()
        form = Form(
            self.env["wms.reception.control"].with_context(**action["context"])
        )
        form.truck_plate = "12345-A-6"
        form.arrival_datetime = arrival
        return form.save()

    def _validate(self, picking):
        if not picking.review_ids:
            picking.with_user(self.reviewers[0]).request_validation()
        for reviewer in self.reviewers:
            picking.with_user(reviewer).validate_tier()
        picking.invalidate_recordset(["validation_status", "validated"])
        result = picking.button_validate()
        self.assertIs(result, True, "aucun assistant de reliquat ne doit s'ouvrir")

    def test_confirmation_shows_what_is_expected(self):
        _listing, picking, pallets = self._confirmed_listing()
        # Brouillon : la confirmation exige une valeur déclarée
        # (wms_reception_valuation), que le listing peut ne pas porter.
        self.assertEqual(picking.state, "draft")
        moves = picking.move_ids
        self.assertEqual(len(moves), 2, "un mouvement par (article, lot)")
        demand = {move.product_id: move.product_uom_qty for move in moves}
        self.assertEqual(demand[self.product_a], 120)
        self.assertEqual(demand[self.product_b], 48)
        self.assertEqual(len(pallets.package_id), 3, "un colis par palette")

    def test_each_pallet_is_received_in_its_package(self):
        _listing, picking, pallets = self._confirmed_listing()
        self._control(picking)
        self._validate(picking)
        for pallet in pallets:
            quant = pallet.package_id.quant_ids
            self.assertEqual(quant.quantity, pallet.carton_qty)
            self.assertEqual(quant.lot_id, pallet.lot_line_ids.lot_id)
            self.assertEqual(quant.owner_id, self.owner)
            self.assertEqual(pallet.location_id, picking.location_dest_id)
            self.assertEqual(pallet.state, "stored", "la palette reçue est rangée")

    def test_counted_cartons_are_what_is_received(self):
        _listing, picking, pallets = self._confirmed_listing()
        control = self._control(picking)
        short = self._pallet(pallets, "R1-2")
        line = control.line_ids.filtered(lambda control_line: control_line.pallet_id == short)
        with Form(control) as form, form.line_ids.edit(
            list(control.line_ids).index(line)
        ) as edit:
            edit.carton_qty = 57
            self.assertEqual(edit.quantity, 57, "la quantité suit les cartons")
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        received = picking.move_line_ids.filtered(
            lambda ml: ml.result_package_id == short.package_id
        )
        self.assertEqual(received.quantity, 57)
        self.assertEqual(short.package_id.quant_ids.quantity, 57)
        self.assertFalse(picking.backorder_ids, "pas de reliquat par défaut")

    def test_absent_pallet_closes_without_backorder(self):
        _listing, picking, pallets = self._confirmed_listing()
        control = self._control(picking)
        absent = self._pallet(pallets, "R1-3")
        control.line_ids.filtered(lambda control_line: control_line.pallet_id == absent).unlink()
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertFalse(
            picking.move_line_ids.filtered(
                lambda ml: ml.result_package_id == absent.package_id
            ),
            "la palette absente n'est pas reçue",
        )
        self.assertFalse(picking.backorder_ids)
        self.assertTrue(control.gap_observation, "l'écart est consigné")

    def test_split_delivery_keeps_a_backorder(self):
        listing, picking, pallets = self._confirmed_listing()
        listing.wms_split_delivery = True
        control = self._control(picking)
        absent = self._pallet(pallets, "R1-3")
        control.line_ids.filtered(lambda control_line: control_line.pallet_id == absent).unlink()
        self._validate(picking)
        self.assertEqual(len(picking.backorder_ids), 1)
        self.assertEqual(
            picking.backorder_ids.move_ids.product_id, self.product_b
        )
        self.assertEqual(
            absent.picking_id, picking.backorder_ids,
            "la palette attendue suit le reliquat",
        )
        self.assertEqual(absent.state, "draft", "attendue, elle n'est pas annulée")

    # ── Décision du 11 octobre 2026 : ce qui n'arrivera pas est annulé

    def _notes(self, listing):
        return " ".join(str(body) for body in listing.message_ids.mapped("body"))

    def test_absent_pallet_is_cancelled_with_a_note(self):
        listing, picking, pallets = self._confirmed_listing()
        control = self._control(picking)
        absent = self._pallet(pallets, "R1-3")
        control.line_ids.filtered(lambda control_line: control_line.pallet_id == absent).unlink()
        self._validate(picking)
        self.assertEqual(absent.state, "cancelled")
        self.assertIn(absent.name, self._notes(listing))
        self.assertEqual(set((pallets - absent).mapped("state")), {"stored"})
        self.assertEqual(listing.state, "confirmed")

    def test_cancelled_reception_cancels_every_pallet_it_awaits(self):
        """Une palette rattachée à la réception sans ligne de listing (ajoutée
        au contrôle) est annulée et nommée avec les autres."""
        listing, picking, pallets = self._confirmed_listing()
        extra = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product_a.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": 10,
                "declared_value": 100.0,
                "picking_id": picking.id,
            }
        )
        picking.action_cancel()
        self.assertEqual(listing.state, "cancelled")
        self.assertEqual(set((pallets | extra).mapped("state")), {"cancelled"})
        self.assertIn(extra.name, self._notes(listing))

    def test_cancelled_backorder_cancels_its_pallets_only(self):
        listing, picking, pallets = self._confirmed_listing()
        listing.wms_split_delivery = True
        control = self._control(picking)
        absent = self._pallet(pallets, "R1-3")
        control.line_ids.filtered(lambda control_line: control_line.pallet_id == absent).unlink()
        self._validate(picking)
        picking.backorder_ids.action_cancel()
        self.assertEqual(absent.state, "cancelled")
        self.assertEqual(set((pallets - absent).mapped("state")), {"stored"})
        self.assertEqual(listing.state, "confirmed", "le premier camion est reçu")
        self.assertEqual(
            set(listing.line_ids.mapped("state")), {"imported"},
            "les lignes restent importées",
        )
        self.assertIn(absent.name, self._notes(listing))

    def test_two_lots_of_one_product_stay_two_demands(self):
        rows = [
            HEADER,
            ["R1-L1", "PA-001", "Produit A", 60, "PAL-R1-L1", 60, "L-A1", date(2027, 3, 31), 1000],
            ["R1-L2", "PA-001", "Produit A", 60, "PAL-R1-L2", 60, "L-A2", date(2027, 4, 30), 1000],
        ]
        listing = self._import(make_xlsx(rows), "r1-lots.xlsx")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        picking = listing.picking_id
        control = self._control(picking)
        # Le lot annoncé est repris sur la fiche : rien à ressaisir.
        self.assertEqual(set(control.line_ids.lot_id.mapped("name")), {"L-A1", "L-A2"})
        self.assertEqual(set(control.line_ids.mapped("line_status")), {"conform"})
        self._validate(picking)
        moves = picking.move_ids.filtered(lambda move: move.state == "done")
        self.assertEqual(len(moves), 2, "une demande par lot, jamais fusionnées")
        self.assertEqual(
            {move.wms_announced_lot_id.name: move.quantity for move in moves},
            {"L-A1": 60, "L-A2": 60},
        )
        for pallet in pallets:
            self.assertEqual(
                pallet.package_id.quant_ids.lot_id, pallet.lot_line_ids.lot_id
            )

    def test_multi_lot_pallet_is_received_lot_by_lot(self):
        """Décision du 11 octobre 2026 : réglage actif, une palette multi-lots
        se contrôle une ligne par lot et sa réception se valide."""
        self.env.company.wms_accept_multi_lot_pallet = True
        rows = [
            HEADER,
            ["ML-1", "PA-001", "Produit A", 30, "PAL-ML", 60, "L-M1", date(2027, 3, 31), 1000],
            ["ML-2", "PA-001", "Produit A", 30, "PAL-ML", 60, "L-M2", date(2027, 4, 30), 1000],
        ]
        listing = self._import(make_xlsx(rows), "r1-multi-lot.xlsx")
        listing.action_confirm()
        pallet = listing.line_ids.pallet_id
        self.assertEqual(len(pallet.lot_line_ids), 2)
        picking = listing.picking_id
        control = self._control(picking)
        self.assertEqual(
            sorted(
                (line.lot_id.name, line.expiry_date, line.carton_qty)
                for line in control.line_ids
            ),
            [("L-M1", date(2027, 3, 31), 30), ("L-M2", date(2027, 4, 30), 30)],
        )
        self.assertEqual(control.received_pallet_qty, 1)
        self.assertFalse(control.gap_observation)
        counted = control.line_ids.filtered(lambda line: line.lot_id.name == "L-M2")
        counted.carton_qty = 28
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        received = picking.move_line_ids.filtered(
            lambda ml: ml.result_package_id == pallet.package_id
        )
        self.assertEqual(
            sorted((ml.lot_id.name, ml.quantity) for ml in received),
            [("L-M1", 30), ("L-M2", 28)],
            "one move line per lot, in the pallet's package",
        )
        self.assertEqual(
            sorted(
                (quant.lot_id.name, quant.quantity)
                for quant in pallet.package_id.quant_ids
            ),
            [("L-M1", 30), ("L-M2", 28)],
        )
        self.assertEqual(
            sorted(
                (allocation.lot_id.name, allocation.expiry_date, allocation.carton_qty)
                for allocation in pallet.lot_line_ids
            ),
            [("L-M1", date(2027, 3, 31), 30), ("L-M2", date(2027, 4, 30), 28)],
        )
        self.assertEqual(pallet.carton_qty, 58, "the pallet holds the sum of its lots")
        self.assertEqual(pallet.state, "stored")
        self.assertEqual(pallet.location_id, picking.location_dest_id)
        self.assertEqual(control.state, "validated")

    def test_imported_multi_lot_swapped_cartons_record_a_gap(self):
        """The import keeps only ``lot_name`` on listing lines: announced
        20 + 40 and counted 40 + 20 is a gap, even with the same total."""
        self.env.company.wms_accept_multi_lot_pallet = True
        rows = [
            HEADER,
            ["SW-1", "PA-001", "Produit A", 20, "PAL-SW", 60, "L-S1", date(2027, 3, 31), 1000],
            ["SW-2", "PA-001", "Produit A", 40, "PAL-SW", 60, "L-S2", date(2027, 4, 30), 1000],
        ]
        listing = self._import(make_xlsx(rows), "r1-multi-lot-swap.xlsx")
        listing.action_confirm()
        self.assertFalse(listing.line_ids.lot_id, "the import names lots only")
        control = self._control(listing.picking_id)
        self.assertFalse(control.gap_observation)
        for line in control.line_ids:
            line.carton_qty = 40 if line.lot_id.name == "L-S1" else 20
        self.assertEqual(sum(control.line_ids.mapped("carton_qty")), 60)
        self.assertTrue(control.gap_observation, "cartons per lot differ")

    def _existing_lot_listing(self, rows=None):
        """A listing announcing 2027-03-31 for a lot that exists dated 2027-06-30."""
        if "expiration_date" not in self.env["stock.lot"]._fields:
            self.skipTest("product_expiry is not installed: a lot has no expiry date")
        self.product_a.write({"use_expiration_date": True, "expiration_time": 400})
        lot = self.env["stock.lot"].create(
            {
                "name": "L-OLD",
                "product_id": self.product_a.id,
                "expiration_date": datetime(2027, 6, 30),
            }
        )
        rows = rows or [
            ["EX-1", "PA-001", "Produit A", 60, "PAL-EX-1", 60, "L-OLD", date(2027, 3, 31), 1000],
        ]
        listing = self._import(make_xlsx([HEADER, *rows]), "r1-existing-lot.xlsx")
        listing.action_confirm()
        return listing, lot

    def _assert_one_pallet_keeps_the_lot_date(self, rows):
        """Two rows of one pallet and one lot, one without date: the lot's date holds."""
        listing, lot = self._existing_lot_listing(rows)
        pallet = listing.line_ids.pallet_id
        self.assertEqual(len(pallet), 1)
        allocation = pallet.lot_line_ids
        self.assertEqual(allocation.lot_id, lot)
        self.assertEqual(allocation.expiry_date, date(2027, 6, 30))
        self.assertEqual(allocation.announced_expiry_date, date(2027, 6, 30))
        control = self._control(listing.picking_id)
        self.assertEqual(control.line_ids.expiry_date, date(2027, 6, 30))
        self.assertFalse(control.gap_observation)
        self._validate(listing.picking_id)
        self.assertFalse(control.gap_observation)
        self.assertEqual(pallet.lot_line_ids.expiry_date, date(2027, 6, 30))
        self.assertEqual(pallet.expiry_date, date(2027, 6, 30))

    def test_undated_row_first_does_not_drop_the_lot_date(self):
        self._assert_one_pallet_keeps_the_lot_date(
            [
                ["EX-A", "PA-001", "Produit A", 20, "PAL-EX-2", 60, "L-OLD", None, 400],
                [
                    "EX-B", "PA-001", "Produit A", 40, "PAL-EX-2", 60, "L-OLD",
                    date(2027, 3, 31), 600,
                ],
            ]
        )

    def _two_dates_rows(self, lot_name, first, second):
        return [
            ["TD-A", "PA-001", "Produit A", 20, "PAL-TD", 60, lot_name, first, 400],
            ["TD-B", "PA-001", "Produit A", 40, "PAL-TD", 60, lot_name, second, 600],
        ]

    def _assert_conflicting_dates_leave_a_gap(self, listing):
        """Conflicting file dates: no date is prefilled, and a gap is reported."""
        control = self._control(listing.picking_id)
        self.assertEqual(len(control.line_ids), 1)
        self.assertFalse(control.line_ids.expiry_date)
        self.assertTrue(control.gap_observation)

    def test_new_lot_with_two_dates_is_not_prefilled(self):
        """As on 20.0: a new lot announced with two dates is a gap until counted."""
        if "expiration_date" not in self.env["stock.lot"]._fields:
            self.skipTest("product_expiry is not installed: a lot has no expiry date")
        self.product_a.write({"use_expiration_date": True, "expiration_time": 400})
        rows = self._two_dates_rows("L-NEW", date(2027, 3, 31), date(2027, 4, 30))
        listing = self._import(make_xlsx([HEADER, *rows]), "r1-two-dates.xlsx")
        listing.action_confirm()
        self._assert_conflicting_dates_leave_a_gap(listing)

    def test_existing_lot_with_two_file_dates_is_not_prefilled(self):
        """Conflicting file dates for an existing lot: a gap, never a silent date."""
        listing, lot = self._existing_lot_listing(
            self._two_dates_rows("L-OLD", date(2027, 3, 31), date(2027, 4, 30))
        )
        self.assertEqual(listing.line_ids.pallet_id.lot_line_ids.expiry_date, date(2027, 6, 30))
        self._assert_conflicting_dates_leave_a_gap(listing)

    def test_dated_row_first_keeps_the_lot_date(self):
        self._assert_one_pallet_keeps_the_lot_date(
            [
                [
                    "EX-B", "PA-001", "Produit A", 40, "PAL-EX-2", 60, "L-OLD",
                    date(2027, 3, 31), 600,
                ],
                ["EX-A", "PA-001", "Produit A", 20, "PAL-EX-2", 60, "L-OLD", None, 400],
            ]
        )

    def test_existing_lot_date_survives_the_control(self):
        """The control counts the lot's date: the file's never comes back."""
        listing, lot = self._existing_lot_listing()
        control = self._control(listing.picking_id)
        self.assertEqual(control.line_ids.expiry_date, date(2027, 6, 30))
        self.assertFalse(control.gap_observation)
        self._validate(listing.picking_id)
        pallet = listing.line_ids.pallet_id
        self.assertEqual(pallet.lot_line_ids.lot_id, lot)
        self.assertEqual(pallet.lot_line_ids.expiry_date, date(2027, 6, 30))
        self.assertEqual(pallet.expiry_date, date(2027, 6, 30))
        self.assertEqual(lot.expiration_date, datetime(2027, 6, 30))
        self.assertFalse(control.gap_observation)

    def test_a_counted_date_other_than_the_lot_is_a_gap(self):
        """Unchanged for a date the controller enters: a gap, written on the pallet."""
        listing, lot = self._existing_lot_listing()
        control = self._control(listing.picking_id)
        control.line_ids.expiry_date = date(2027, 9, 30)
        self.assertTrue(control.gap_observation)
        self._validate(listing.picking_id)
        pallet = listing.line_ids.pallet_id
        self.assertEqual(pallet.lot_line_ids.expiry_date, date(2027, 9, 30))
        self.assertEqual(lot.expiration_date, datetime(2027, 6, 30))

    def test_blind_multi_lot_pallet_is_counted_lot_by_lot(self):
        """À l'aveugle, la fiche d'une palette multi-lots s'enregistre avant
        le comptage ; un lot absent se compte à zéro et la réception se
        valide."""
        self.env.company.wms_accept_multi_lot_pallet = True
        self.owner.wms_blind_reception = True
        rows = [
            HEADER,
            ["MB-1", "PA-001", "Produit A", 30, "PAL-MB", 60, "L-B1", date(2027, 3, 31), 1000],
            ["MB-2", "PA-001", "Produit A", 30, "PAL-MB", 60, "L-B2", date(2027, 4, 30), 1000],
        ]
        listing = self._import(make_xlsx(rows), "r1-multi-lot-blind.xlsx")
        listing.action_confirm()
        pallet = listing.line_ids.pallet_id
        picking = listing.picking_id
        control = self._control(picking)
        self.assertEqual(len(control.line_ids), 2)
        self.assertEqual(set(control.line_ids.mapped("carton_qty")), {0})
        lots = {allocation.lot_id.name: allocation for allocation in pallet.lot_line_ids}
        for line in control.line_ids:
            allocation = line.pallet_lot_id
            line.write(
                {
                    "carton_qty": 30 if allocation == lots["L-B1"] else 0,
                    "lot_id": allocation.lot_id.id,
                    "expiry_date": allocation.expiry_date,
                }
            )
        absent_line = control.line_ids.filtered(
            lambda line: line.pallet_lot_id == lots["L-B2"]
        )
        self.assertEqual(lots["L-B2"].carton_qty, 30, "before validation: announced")
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            [(quant.lot_id.name, quant.quantity) for quant in pallet.package_id.quant_ids],
            [("L-B1", 30)],
            "the absent lot is not received",
        )
        self.assertFalse(lots["L-B2"].exists(), "the absent lot leaves the pallet")
        self.assertEqual(
            [(lot.lot_id.name, lot.carton_qty) for lot in pallet.lot_line_ids],
            [("L-B1", 30)],
        )
        self.assertEqual(pallet.carton_qty, 30)
        self.assertEqual(pallet.residual_carton_qty, 30)
        self.assertTrue(absent_line.exists(), "its control line stays as evidence")
        self.assertFalse(absent_line.pallet_lot_id)
        self.assertTrue(absent_line.pallet_lot_key)
        self.assertEqual(pallet.state, "stored")
        self.assertEqual(control.state, "validated")

    def test_blind_whole_pallets_left_at_zero_stay_announced(self):
        """À l'aveugle, la fiche s'enregistre avant le comptage. Une palette
        jamais comptée, ou dont le comptage est ramené à zéro, n'est pas
        reçue et reste telle qu'annoncée. Sans le circuit d'approbation
        (wms_picking_workflow), aucune réception ne se valide : ce test vit
        ici, les cas d'enregistrement seul dans test_derived_values."""
        self.owner.wms_blind_reception = True
        _listing, picking, pallets = self._confirmed_listing()
        control = self._control(picking)
        self.assertEqual(set(control.line_ids.mapped("carton_qty")), {0})
        counted, untouched, reset = (
            self._pallet(pallets, ref) for ref in ("R1-1", "R1-2", "R1-3")
        )
        lines = {line.pallet_id: line for line in control.line_ids}
        lines[counted].write(
            {
                "carton_qty": 60,
                "lot_id": counted.lot_line_ids.lot_id.id,
                "expiry_date": counted.lot_line_ids.expiry_date,
            }
        )
        lines[reset].write({"carton_qty": 30})
        self.assertEqual(reset.carton_qty, 30)
        lines[reset].write({"carton_qty": 0})
        self.assertEqual(reset.carton_qty, 48, "set back to zero: announced again")
        self.assertEqual(reset.lot_line_ids.carton_qty, 48)
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertEqual(counted.state, "stored")
        for pallet, cartons in ((untouched, 60), (reset, 48)):
            self.assertFalse(pallet.package_id.quant_ids, "left at zero: not received")
            self.assertEqual(pallet.state, "draft")
            self.assertEqual(pallet.carton_qty, cartons)
            self.assertEqual(pallet.lot_line_ids.carton_qty, cartons)
        self.assertTrue(control.gap_observation)

    def test_second_truck_is_prefilled_and_aligned(self):
        listing, picking, pallets = self._confirmed_listing()
        listing.wms_split_delivery = True
        control = self._control(picking)
        absent = self._pallet(pallets, "R1-3")
        control.line_ids.filtered(lambda control_line: control_line.pallet_id == absent).unlink()
        self._validate(picking)
        backorder = picking.backorder_ids
        self.assertEqual(backorder.wms_reception_listing_id, listing)
        second = self._control(backorder)
        self.assertEqual(second.listing_id, listing)
        self.assertEqual(
            second.line_ids.pallet_id, absent, "seule la palette attendue est reprise"
        )
        self.assertEqual(second.announced_pallet_qty, 1)
        with Form(second) as form, form.line_ids.edit(0) as edit:
            edit.carton_qty = 45
        self._validate(backorder)
        self.assertEqual(backorder.state, "done")
        self.assertEqual(absent.package_id.quant_ids.quantity, 45)
        self.assertFalse(
            backorder.backorder_ids, "une palette comptée courte n'est pas un reliquat"
        )
        self.assertTrue(second.gap_observation, "45 comptés pour 48 annoncés")

    def test_announced_reception_keeps_other_backorder_decisions(self):
        _listing, picking, _pallets = self._confirmed_listing()
        other = picking.copy()
        context = (
            (picking | other)
            .with_context(picking_ids_not_to_backorder=[other.id])
            ._wms_backorder_context()
            .env.context
        )
        self.assertFalse(context.get("skip_backorder"))
        self.assertEqual(
            set(context["picking_ids_not_to_backorder"]), {picking.id, other.id}
        )

    def test_server_written_cartons_are_what_is_received(self):
        _listing, picking, pallets = self._confirmed_listing()
        control = self._control(picking)
        short = self._pallet(pallets, "R1-2")
        line = control.line_ids.filtered(lambda control_line: control_line.pallet_id == short)
        line.write({"carton_qty": 57})
        self.assertEqual(line.quantity, 57, "la quantité suit les cartons, hors formulaire")
        self._validate(picking)
        self.assertEqual(short.package_id.quant_ids.quantity, 57)

    def test_unannounced_lots_get_their_own_demand(self):
        _listing, picking, _pallets = self._confirmed_listing()
        control = self._control(picking)
        dimension = self.env.ref("wms_pallet.pallet_dimension_euro")
        for name in ("L-X1", "L-X2"):
            lot = self.env["stock.lot"].create(
                {"name": name, "product_id": self.product_a.id}
            )
            pallet = self.env["wms.pallet"].create(
                {
                    "owner_id": self.owner.id,
                    "product_id": self.product_a.id,
                    "sanitary_category_id": self.category.id,
                    "dimension_id": dimension.id,
                    "carton_qty": 10,
                    "declared_value": 100.0,
                }
            )
            self.env["wms.reception.control.line"].create(
                {
                    "control_id": control.id,
                    "pallet_id": pallet.id,
                    "product_id": self.product_a.id,
                    "uom_id": self.product_a.uom_id.id,
                    "carton_qty": 10,
                    "lot_id": lot.id,
                    "expiry_date": date(2027, 5, 31),
                }
            )
        self._validate(picking)
        moves = picking.move_ids.filtered(
            lambda move: move.state == "done" and move.product_id == self.product_a
        )
        self.assertEqual(
            sorted(tuple(move.move_line_ids.lot_id.mapped("name")) for move in moves),
            [("L-A1",), ("L-X1",), ("L-X2",)],
            "un lot non annoncé a sa propre demande",
        )

    def test_backorder_demands_keep_their_announced_lot(self):
        rows = [
            HEADER,
            ["R1-S1", "PA-001", "Produit A", 60, "PAL-R1-S1", 60, "L-A1", date(2027, 3, 31), 1000],
            ["R1-S2", "PA-001", "Produit A", 60, "PAL-R1-S2", 60, "L-A2", date(2027, 4, 30), 1000],
            ["R1-S3", "PA-001", "Produit A", 60, "PAL-R1-S3", 60, "L-A1", date(2027, 3, 31), 1000],
        ]
        listing = self._import(make_xlsx(rows), "r1-split-lots.xlsx")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        listing.wms_split_delivery = True
        picking = listing.picking_id
        control = self._control(picking)
        control.line_ids.filtered(
            lambda control_line: control_line.pallet_id.client_ref in ("R1-S2", "R1-S3")
        ).unlink()
        self._validate(picking)
        backorder = picking.backorder_ids
        self.assertEqual(
            sorted(backorder.move_ids.mapped("wms_announced_lot_id.name")),
            ["L-A1", "L-A2"],
            "chaque demande restante garde son lot annoncé",
        )
        self.assertEqual(len(pallets.filtered(lambda p: p.picking_id == backorder)), 2)

    # ── Une palette se facture depuis son arrivée (décision du 9 octobre 2026)

    def test_pallet_is_dated_by_the_validation_of_its_reception(self):
        """Le listing crée ses palettes à sa confirmation, avant le camion :
        reçues, elles sont datées de la validation de leur réception, ni de
        l'annonce ni de l'arrivée du camion."""
        with freeze_time("2026-09-01 10:00:00"):
            _listing, picking, pallets = self._confirmed_listing()
        self.assertEqual(
            set(pallets.mapped("reception_datetime")),
            {datetime(2026, 9, 1, 10, 0)},
            "annoncée, la palette porte l'heure de sa création",
        )
        with freeze_time("2026-09-06 15:30:00"):
            self._control(picking, arrival=datetime(2026, 9, 6, 8, 0))
            self._validate(picking)
        self.assertEqual(picking.date_done, datetime(2026, 9, 6, 15, 30))
        self.assertEqual(set(pallets.mapped("state")), {"stored"})
        self.assertEqual(
            set(pallets.mapped("reception_datetime")),
            {picking.date_done},
            "reçue, la palette est datée de la validation de sa réception",
        )

    def test_backorder_dates_the_pallets_it_receives(self):
        """Livraison en plusieurs fois : chaque camion date les palettes qu'il
        apporte ; celle qui attend le reliquat reste annoncée, à sa date."""
        with freeze_time("2026-09-01 10:00:00"):
            listing, picking, pallets = self._confirmed_listing()
        listing.wms_split_delivery = True
        absent = self._pallet(pallets, "R1-3")
        with freeze_time("2026-09-03 11:00:00"):
            control = self._control(picking, arrival=datetime(2026, 9, 3, 8, 0))
            control.line_ids.filtered(
                lambda line: line.pallet_id == absent
            ).unlink()
            self._validate(picking)
        first_truck = datetime(2026, 9, 3, 11, 0)
        self.assertEqual(
            set((pallets - absent).mapped("reception_datetime")), {first_truck}
        )
        self.assertEqual(absent.state, "draft")
        self.assertEqual(
            absent.reception_datetime,
            datetime(2026, 9, 1, 10, 0),
            "la palette attendue n'est pas datée par le premier camion",
        )
        backorder = picking.backorder_ids
        with freeze_time("2026-09-10 09:15:00"):
            self._control(backorder, arrival=datetime(2026, 9, 10, 8, 0))
            self._validate(backorder)
        self.assertEqual(backorder.date_done, datetime(2026, 9, 10, 9, 15))
        self.assertEqual(absent.state, "stored")
        self.assertEqual(absent.reception_datetime, backorder.date_done)
        self.assertEqual(
            set((pallets - absent).mapped("reception_datetime")),
            {first_truck},
            "le second camion ne redate pas les palettes du premier",
        )

    def test_pallet_counted_at_zero_stays_announced(self):
        """Une palette comptée à zéro n'entre pas en stock : elle reste
        annoncée, à la date de son annonce, et n'est donc pas facturée."""
        with freeze_time("2026-09-01 10:00:00"):
            _listing, picking, pallets = self._confirmed_listing()
        empty = self._pallet(pallets, "R1-3")
        with freeze_time("2026-09-06 15:30:00"):
            control = self._control(picking, arrival=datetime(2026, 9, 6, 8, 0))
            control.line_ids.filtered(
                lambda line: line.pallet_id == empty
            ).write({"quantity": 0.0})
            self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertFalse(empty.package_id.quant_ids, "rien n'est entré dans son colis")
        self.assertEqual(empty.state, "draft")
        self.assertEqual(empty.reception_datetime, datetime(2026, 9, 1, 10, 0))
        received = pallets - empty
        self.assertEqual(set(received.mapped("state")), {"stored"})
        self.assertEqual(
            set(received.mapped("reception_datetime")),
            {datetime(2026, 9, 6, 15, 30)},
        )
