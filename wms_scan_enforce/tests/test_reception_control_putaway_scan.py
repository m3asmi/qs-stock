# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le scan bloquant au rangement, sur une réception contrôlée.

Avec ``wms_reception_control``, la validation aligne la réception sur sa
fiche de contrôle : la ligne de chaque palette prend l'emplacement validé au
contrôle. L'emplacement saisi qui fait foi est donc celui de la fiche ; la
palette doit y avoir été scannée (décision du 17 octobre 2026). Sans
emplacement choisi au contrôle, l'emplacement où la palette est scannée suffit
(recette du 27 octobre 2026). La garde juge les lignes finales, après cet
alignement.

Réception annoncée par un listing : sa confirmation donne à chaque palette son
colis, que l'écran de scan lit comme palette de destination.
"""

from contextlib import contextmanager
from datetime import date, datetime
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, tagged

from odoo.addons.wms_reception_listing.tests.common import (
    ReceptionListingCase,
    make_xlsx,
)
from odoo.addons.wms_scan_enforce.models.stock_move_line import with_scan_mark_guard

_REFUSAL = "Cannot validate the putaway|Impossible de valider le rangement"
RECEPTION_PUTAWAY_GROUP = (
    "wms_scan_enforce.stock_barcodes_option_group_reception_putaway"
)
HEADER = [
    "client_ref", "product_ref", "designation", "quantity", "pallet_ref",
    "cartons/palette", "lot", "dlc", "valeur declaree",
]


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestReceptionControlPutawayScan(ReceptionListingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.reviewers = []
        if "wms.reception.control" not in cls.env or not cls.env.ref(
            "wms_picking_workflow.group_n2_chef_entrepot", raise_if_not_found=False
        ):
            return
        cls.product_a.write({"tracking": "lot", "barcode": "EAN-PUT-PA-001"})
        # Le circuit d'approbation est obligatoire à la validation d'une
        # réception : il est joué, pas neutralisé.
        cls.reviewers = [
            cls._reviewer("N2", "group_n2_chef_entrepot", False),
            cls._reviewer("N3", "group_n3_resp_logistique", True),
        ]
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier réception contrôlée",
                "login": "magasinier.reception.controlee",
                "group_ids": [
                    (
                        6,
                        0,
                        [
                            cls.env.ref("stock.group_stock_user").id,
                            cls.env.ref("stock.group_tracking_lot").id,
                            cls.env.ref("stock.group_production_lot").id,
                        ],
                    )
                ],
            }
        )
        stock = cls.env.ref("stock.stock_location_stock")
        cls.bin, cls.other_bin = cls.env["stock.location"].create(
            [
                {
                    "name": name,
                    "usage": "internal",
                    "location_id": stock.id,
                    "barcode": barcode,
                }
                for name, barcode in (
                    ("Alvéole C1", "LOC-CTL-C1"),
                    ("Alvéole C2", "LOC-CTL-C2"),
                )
            ]
        )

    def setUp(self):
        super().setUp()
        if "wms.reception.control" not in self.env:
            self.skipTest("wms_reception_control n'est pas installé")
        if not self.reviewers:
            self.skipTest("wms_picking_workflow n'est pas installé")

    @classmethod
    def _reviewer(cls, name, group_name, manager):
        stock_group = cls.env.ref(
            "stock.group_stock_manager" if manager else "stock.group_stock_user"
        )
        tier_group = cls.env.ref("wms_picking_workflow.%s" % group_name)
        return cls.env["res.users"].create(
            {
                "name": "Rangement %s" % name,
                "login": "putaway_reviewer_%s" % name.lower(),
                "group_ids": [(6, 0, (stock_group | tier_group).ids)],
            }
        )

    # ------------------------------------------------------------------
    # Le circuit
    # ------------------------------------------------------------------
    def _announced_reception(self, rows=None, confirm=True):
        rows = rows or [
            HEADER,
            [
                "PUT-1", "PA-001", "Produit A", 60, "PAL-PUT-1", 60, "L-PUT-1",
                date(2027, 3, 31), 1000,
            ],
        ]
        listing = self._import(make_xlsx(rows), "rangement.xlsx")
        listing.action_confirm()
        picking = listing.picking_id
        picking.picking_type_id.write(
            {
                "wms_scan_required": True,
                "barcode_option_group_id": self.env.ref(RECEPTION_PUTAWAY_GROUP).id,
            }
        )
        if confirm:
            picking.action_confirm()
        pallet = listing.line_ids.pallet_id
        self.assertEqual(len(pallet), 1)
        self.assertTrue(pallet.package_id, "le listing donne son colis à la palette")
        return picking, pallet

    def _control(self, picking, location, lines=1):
        action = picking.action_wms_control_reception()
        form = Form(
            self.env["wms.reception.control"].with_context(**action["context"])
        )
        form.truck_plate = "12345-A-6"
        form.arrival_datetime = datetime(2026, 9, 23, 8, 0)
        control = form.save()
        self.assertEqual(len(control.line_ids), lines)
        if location:
            control.line_ids.write({"validated_location_id": location.id})
        return control

    def _read(self, screen, barcode):
        """Lire un code, comme le fait le client web."""
        screen._barcode_scanned = barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _scan(
        self,
        picking,
        pallet,
        location,
        qty=60,
        accepted=True,
        code=None,
        product=None,
        lot="L-PUT-1",
        force=False,
    ):
        """``code`` : le code lu pour la palette, le nom de son colis par défaut.
        ``product`` : l'article lu, A par défaut ; ``lot`` : le lot lu, aucun
        pour un article sans suivi. ``force`` : la palette dépasse la demande
        de la réception (palette en plus, réception sans listing) ; l'écran
        le signale et l'opérateur touche « Forcer » (``action_force_done``).

        Une ``qty`` autre que la proposée est tapée avant l'emplacement ;
        l'emplacement retenu scanné sur la quantité proposée enregistre la
        ligne sans « Enregistrer » (``_wms_proposal_saved_at_scan``)."""
        product = product or self.product_a
        action = picking.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        for barcode in (code or pallet.package_id.name, product.barcode, lot):
            if barcode:
                self._read(screen, barcode)
        if screen.product_qty != qty:
            screen.product_qty = qty
        if location.barcode:
            self._read(screen, location.barcode)
        # Sans palette à l'écran, le scan de l'emplacement a enregistré.
        if not (accepted and not force and not screen.result_package_id):
            self.assertEqual(
                (screen.result_package_id, screen.product_id, screen.location_dest_id),
                (pallet.package_id, product, location),
                screen.message,
            )
            screen.product_qty = qty
            if not accepted:
                self.assertFalse(screen.action_confirm(), screen.message)
                return screen
            if force:
                self.assertFalse(
                    screen.action_confirm(), "attendu : au-delà de la demande"
                )
                self.assertTrue(screen.visible_force_done, screen.message)
                self.assertTrue(screen.action_force_done(), screen.message)
            else:
                self.assertTrue(screen.action_confirm(), screen.message)
        # Les lignes de cette palette : une autre palette peut avoir été
        # scannée au même emplacement.
        scanned = picking.move_line_ids.filtered(
            lambda line: line.wms_scan_location_dest_id == location
            and line.result_package_id == pallet.package_id
        )
        self.assertTrue(scanned)
        self.assertEqual(scanned.wms_scan_package_id, pallet.package_id)
        return screen

    def _validate(self, picking, user=None):
        if not picking.review_ids:
            picking.with_user(self.reviewers[0]).request_validation()
        for reviewer in self.reviewers:
            picking.with_user(reviewer).validate_tier()
        picking.invalidate_recordset(["validation_status", "validated"])
        if user:
            picking = picking.with_user(user)
        return picking.button_validate()

    # ------------------------------------------------------------------
    # Les cas
    # ------------------------------------------------------------------
    def test_pallet_scanned_at_the_controlled_location_passes(self):
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.bin)
        self.assertIs(self._validate(picking), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id.location_id, self.bin)
        self.assertEqual(pallet.package_id.quant_ids.location_id, self.bin)

    def test_pallet_read_by_its_barcode_at_the_putaway(self):
        """Au rangement, la palette dont le colis porte un autre nom se lit
        par son code-barres, comme colis de destination (tâche 444)."""
        picking, pallet = self._announced_reception()
        pallet.package_id.name = "COLIS-444-RECEPTION"
        self.assertNotEqual(pallet.barcode, pallet.package_id.name)
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.bin, code=pallet.barcode)
        self.assertIs(self._validate(picking), True)
        self.assertEqual(pallet.package_id.quant_ids.location_id, self.bin)

    def test_pallet_barcode_reads_its_own_package_beside_a_namesake(self):
        """Un colis plus ancien porte le même nom que celui de la palette : son
        code-barres lit le colis de la palette, jamais l'homonyme."""
        namesake = self.env["stock.package"].create({"name": "COLIS-444-DOUBLE"})
        picking, pallet = self._announced_reception()
        pallet.package_id.name = "COLIS-444-DOUBLE"
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.bin, code=pallet.barcode)
        self.assertNotEqual(pallet.package_id, namesake)

    def test_pallet_scanned_elsewhere_than_the_controlled_location_is_refused(self):
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.other_bin)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_the_retained_location_taken_as_proposed_passes(self):
        """Recette du 28 octobre 2026 : une position du plan n'a pas de
        code-barres ; la palette, l'article et le lot scannés, « Utiliser la
        proposition » vaut le scan de la position retenue."""
        screen_class = type(self.env["wiz.stock.barcodes.read.picking"])
        if not hasattr(screen_class, "action_wms_use_suggestion"):
            self.skipTest("wms_scan_suggestion n'est pas installé")
        picking, pallet = self._announced_reception()
        self.bin.barcode = False
        self._control(picking, self.bin)
        action = picking.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        for barcode in (pallet.package_id.name, self.product_a.barcode, "L-PUT-1"):
            self._read(screen, barcode)
        self.assertEqual(screen.wms_suggested_location_id, self.bin, screen.message)
        screen.action_wms_use_suggestion()
        screen.product_qty = 60
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered("wms_scan_location_dest_id")
        self.assertEqual(
            (line.wms_scan_package_id, line.wms_scan_location_dest_id, line.lot_id.name),
            (pallet.package_id, self.bin, "L-PUT-1"),
        )
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id.location_id, self.bin)

    def test_the_astray_refusal_names_the_ways_to_prove_a_position(self):
        """Une position du plan ne se scanne pas : le refus renvoie au
        libellé du niveau et à « Utiliser la proposition »."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.other_bin)
        with self.assertRaisesRegex(UserError, "Use the proposal|Utiliser la proposition"):
            self._validate(picking)

    def test_pallet_scanned_without_a_retained_location_passes(self):
        """Recette du 27 octobre 2026 : sans emplacement choisi au contrôle,
        la palette rangée là où l'écran la propose et où elle est scannée
        entre à cet emplacement, pas à la destination de la réception."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, None)
        self.assertFalse(control.line_ids.validated_location_id)
        self._scan(picking, pallet, self.bin)
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id.location_id, self.bin)
        self.assertEqual(pallet.package_id.quant_ids.location_id, self.bin)

    def _location_under(self, parent, barcode):
        return self.env["stock.location"].create(
            {
                "name": barcode,
                "usage": "internal",
                "location_id": parent.id,
                "barcode": barcode,
            }
        )

    def test_pallet_scanned_in_the_warehouse_outside_the_destination_passes(self):
        """Le moteur peut proposer une case de l'entrepôt hors de la
        destination de la réception (réception en quai) : scannée, elle
        suffit."""
        picking, pallet = self._announced_reception()
        warehouse = picking.location_dest_id.warehouse_id
        dock_bin = self._location_under(warehouse.view_location_id, "LOC-CTL-QUAI")
        self.assertFalse(dock_bin._child_of(picking.location_dest_id))
        self._control(picking, None)
        self._scan(picking, pallet, dock_bin)
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(pallet.package_id.location_id, dock_bin)

    def test_pallet_scanned_in_another_warehouse_is_refused(self):
        """Le code d'un emplacement d'un autre entrepôt ne devient pas la
        destination du stock reçu."""
        picking, pallet = self._announced_reception()
        other = self.env["stock.warehouse"].create(
            {"name": "Entrepôt voisin", "code": "VSN"}
        )
        foreign_bin = self._location_under(other.lot_stock_id, "LOC-CTL-VSN")
        self._control(picking, None)
        self._scan(picking, pallet, foreign_bin)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_pallet_scanned_at_two_locations_without_a_retained_one_is_refused(self):
        """Deux emplacements scannés pour une palette n'en désignent aucun."""
        picking, pallet = self._announced_reception()
        self._control(picking, None)
        self._scan(picking, pallet, self.bin, qty=20)
        self._scan(picking, pallet, self.other_bin, qty=40)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_controlled_reception_without_scan_is_refused(self):
        """Annoncée, la palette a son colis avant la validation : le scan
        reste exigé."""
        picking, _pallet = self._announced_reception()
        self._control(picking, self.bin)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def _declare_scanner_unavailable(self, picking):
        self.env["wms.scanner.unavailable.wizard"].with_user(self.picker).create(
            {"picking_id": picking.id, "reason": "Scanner en panne"}
        ).action_declare()

    def test_declared_scanner_lets_the_controlled_reception_pass(self):
        """Guide A.4, décision du 6 novembre 2026 : sans scanner, la palette
        se range à l'emplacement de la fiche, saisi à la main."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._declare_scanner_unavailable(picking)
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id.quant_ids.location_id, self.bin)

    def test_declared_scanner_after_approval_lets_the_reception_pass(self):
        """Constat du 7 novembre 2026 (MKZ/IN/00010) : le refus de scan ne
        paraît qu'à « Valider », après les approbations. La déclaration reste
        possible sur la réception approuvée, et la validation passe alors sur
        la palette et l'emplacement de la fiche."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        picking.with_user(self.reviewers[0]).request_validation()
        for reviewer in self.reviewers:
            picking.with_user(reviewer).validate_tier()
        picking.invalidate_recordset(["validation_status", "validated"])
        self.assertEqual(picking.validation_status, "validated")
        with self.assertRaisesRegex(UserError, _REFUSAL):
            picking.with_user(self.picker).button_validate()
        self._declare_scanner_unavailable(picking)
        self.assertEqual(picking.wms_scanner_unavailable_user_id, self.picker)
        self.assertIs(picking.with_user(self.picker).button_validate(), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id.quant_ids.location_id, self.bin)

    def test_declared_scanner_opens_no_other_field_under_validation(self):
        """Seuls les trois champs de la déclaration entrent dans les
        exceptions : l'origine d'une réception en validation reste fermée."""
        picking, _pallet = self._announced_reception()
        self._control(picking, self.bin)
        picking.with_user(self.reviewers[0]).request_validation()
        self.assertTrue(picking.review_ids)
        with self.assertRaises(ValidationError):
            picking.with_user(self.picker).write({"origin": "RCT-SAISIE"})

    def test_declared_scanner_keeps_the_location_typed_without_a_retained_one(self):
        """Sans emplacement choisi au contrôle, l'emplacement saisi à la main
        compte comme scanné : la palette y entre, pas à la destination de la
        réception."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, None)
        self.assertFalse(control.line_ids.validated_location_id)
        self.assertTrue(picking.move_line_ids)
        picking.move_line_ids.write(
            {"location_dest_id": self.bin.id, "result_package_id": pallet.package_id.id}
        )
        self._declare_scanner_unavailable(picking)
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(pallet.package_id.quant_ids.location_id, self.bin)

    def test_declared_scanner_refuses_a_location_typed_in_another_warehouse(self):
        """Saisi, l'emplacement garde les bornes d'un scan : celui d'un autre
        entrepôt est refusé, pas remplacé par la destination du bon."""
        picking, pallet = self._announced_reception()
        self._control(picking, None)
        foreign = self.env["stock.warehouse"].create(
            {"name": "Entrepôt saisi ailleurs", "code": "WSA"}
        ).lot_stock_id
        picking.move_line_ids.write(
            {"location_dest_id": foreign.id, "result_package_id": pallet.package_id.id}
        )
        self._declare_scanner_unavailable(picking)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_declared_scanner_refuses_a_pallet_typed_at_two_locations(self):
        """Comme deux scans : une palette saisie à deux emplacements est
        refusée, sa seconde ligne n'est pas effacée."""
        picking, pallet = self._announced_reception()
        self._control(picking, None)
        line = picking.move_line_ids
        self.assertEqual(len(line), 1)
        line.write(
            {
                "location_dest_id": self.bin.id,
                "result_package_id": pallet.package_id.id,
                "quantity": 30,
            }
        )
        line.copy(
            {
                "location_dest_id": self.other_bin.id,
                "result_package_id": pallet.package_id.id,
                "quantity": 30,
            }
        )
        self._declare_scanner_unavailable(picking)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_declared_scanner_refuses_a_pallet_with_an_empty_line_elsewhere(self):
        """Toutes lignes comprises : une ligne à zéro saisie à B et une ligne
        à A pour la même palette, refusée, pas rangée à B."""
        picking, pallet = self._announced_reception()
        self._control(picking, None)
        line = picking.move_line_ids
        self.assertEqual(len(line), 1)
        line.write(
            {
                "location_dest_id": self.other_bin.id,
                "result_package_id": pallet.package_id.id,
                "quantity": 0,
            }
        )
        line.copy(
            {
                "location_dest_id": self.bin.id,
                "result_package_id": pallet.package_id.id,
                "quantity": 60,
            }
        )
        self._declare_scanner_unavailable(picking)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_declared_scanner_lets_the_sheet_override_an_earlier_scan(self):
        """La palette lue ailleurs avant la panne : la fiche fait foi."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.other_bin)
        self._declare_scanner_unavailable(picking)
        self.assertIs(self._validate(picking), True)
        self.assertEqual(pallet.package_id.quant_ids.location_id, self.bin)

    def test_line_counted_by_the_plus_n_button_is_refused(self):
        """Recette du 27 octobre 2026 : le bouton « + N » d'une ligne en
        attente compte la ligne comme scannée, sans palette ni emplacement
        lus ; la validation la refuse."""
        picking, _pallet = self._announced_reception()
        self._control(picking, self.bin)
        action = picking.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        # La ligne en attente qui affiche « + N » : il lui reste à compter.
        todo = screen.todo_line_ids.filtered(
            lambda line: line.product_id == self.product_a and line.qty_done_rest > 0
        )[:1]
        self.assertTrue(todo, screen.todo_line_ids.mapped("qty_done_rest"))
        todo.operation_quantities()
        counted = picking.move_line_ids.filtered("barcode_scanned")
        self.assertTrue(counted, "le bouton compte la ligne comme scannée")
        self.assertFalse(counted.wms_scan_package_id)
        self.assertFalse(counted.wms_scan_location_dest_id)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    # ------------------------------------------------------------------
    # La quantité proposée : celle que la fiche a constatée
    # (rejeu MKZ du 29 octobre 2026, REC-00008)
    # ------------------------------------------------------------------
    def _screen(self, picking):
        action = picking.with_user(self.picker).action_barcode_scan()
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def _read_pallet(self, screen, pallet):
        for barcode in (pallet.package_id.name, self.product_a.barcode, "L-PUT-1"):
            self._read(screen, barcode)
        self.assertEqual(
            (screen.result_package_id, screen.product_id, screen.lot_name),
            (pallet.package_id, self.product_a, "L-PUT-1"),
            screen.message,
        )

    def test_the_controlled_quantity_is_proposed(self):
        """Palette, article et lot lus : la quantité de la fiche est proposée,
        celle que la validation écrira ; l'emplacement retenu scanné la range
        sans la changer."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read_pallet(screen, pallet)
        self.assertEqual(screen.product_qty, 55, "la quantité de la fiche")
        self._read(screen, self.bin.barcode)
        line = picking.move_line_ids.filtered("wms_scan_location_dest_id")
        self.assertEqual(
            (line.wms_scan_package_id, line.lot_id.name, line.qty_picked),
            (pallet.package_id, "L-PUT-1", 55),
        )

    def test_a_cleared_pallet_takes_its_proposal_away(self):
        """La palette contrôlée proposée, vidée, puis une palette hors fiche
        lue : rien n'est proposé pour elle (relecture du 29 octobre 2026)."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read_pallet(screen, pallet)
        self.assertEqual(screen.product_qty, 55)
        screen.action_clean_package()
        stray = self.env["stock.package"].create({"name": "PAL-HORS-FICHE"})
        self._read(screen, stray.name)
        self.assertEqual(screen.result_package_id, stray, screen.message)
        self.assertFalse(screen.product_qty)

    def test_a_sheet_corrected_after_the_proposal_does_not_keep_it(self):
        """La quantité de la fiche proposée (55), puis la fiche corrigée avant
        sa validation : la palette vidée et une palette hors fiche lue, rien
        n'est proposé. L'écran reconnaît la quantité qu'il a proposée, pas un
        nouveau calcul (relecture du 30 octobre 2026)."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read_pallet(screen, pallet)
        self.assertEqual(screen.product_qty, 55)
        control.line_ids.quantity = 60
        screen.action_clean_package()
        stray = self.env["stock.package"].create({"name": "PAL-HORS-FICHE"})
        self._read(screen, stray.name)
        self.assertEqual(screen.result_package_id, stray, screen.message)
        self.assertFalse(screen.product_qty)

    def test_no_quantity_is_proposed_without_a_control_sheet(self):
        picking, pallet = self._announced_reception()
        screen = self._screen(picking)
        self._read_pallet(screen, pallet)
        self.assertFalse(screen.product_qty)

    def test_a_pallet_already_scanned_gets_no_proposal(self):
        """Une part de la palette déjà scannée : la proposer entière la
        compterait deux fois ; la quantité reste à taper."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.other_bin, qty=20)
        screen = self._screen(picking)
        self._read_pallet(screen, pallet)
        self.assertFalse(screen.product_qty)

    def _two_lot_pallet(self):
        """Une palette contrôlée de deux lots : L-PUT-1 à 30, L-PUT-2 à 29."""
        self.env.company.wms_accept_multi_lot_pallet = True
        picking, pallet = self._announced_reception(
            [
                HEADER,
                [
                    "PUT-1", "PA-001", "Produit A", 30, "PAL-PUT-1", 60, "L-PUT-1",
                    date(2027, 3, 31), 500,
                ],
                [
                    "PUT-2", "PA-001", "Produit A", 30, "PAL-PUT-1", 60, "L-PUT-2",
                    date(2027, 4, 30), 500,
                ],
            ]
        )
        control = self._control(picking, self.bin, lines=2)
        control.line_ids.filtered(
            lambda line: line.lot_id.name == "L-PUT-2"
        ).quantity = 29
        return picking, pallet

    def test_a_lot_typed_by_hand_takes_its_own_proposal(self):
        """Le premier lot lu (30), puis le nom du second tapé à la main :
        l'écran propose la quantité de sa ligne de fiche, plus celle du premier,
        et la confirmation range le second lot, plus le premier (relecture du
        30 octobre 2026)."""
        picking, pallet = self._two_lot_pallet()
        screen = self._screen(picking)
        for barcode in (pallet.package_id.name, self.product_a.barcode, "L-PUT-1"):
            self._read(screen, barcode)
        self.assertEqual(screen.product_qty, 30, screen.message)
        screen.manual_entry = True
        form = Form(screen)
        form.lot_name = "L-PUT-2"
        self.assertEqual(form.product_qty, 29, "la ligne de fiche du second lot")
        form.save()
        self.assertEqual(screen.wms_proposed_qty, 29, "retenue après la saisie")
        self._read(screen, self.bin.barcode)
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            [
                (line.lot_id.name, line.qty_picked)
                for line in picking.move_line_ids.filtered("barcode_scanned")
            ],
            [("L-PUT-2", 29)],
        )

    def test_a_new_lot_typed_by_hand_drops_the_lot_read(self):
        """Un nom de lot inconnu tapé à la main : le lot lu n'est plus celui de
        l'écran, la confirmation créera le lot tapé ; aucune fiche ne le
        connaît, rien n'est proposé."""
        picking, pallet = self._two_lot_pallet()
        screen = self._screen(picking)
        for barcode in (pallet.package_id.name, self.product_a.barcode, "L-PUT-1"):
            self._read(screen, barcode)
        screen.manual_entry = True
        form = Form(screen)
        form.lot_name = "L-PUT-NEUF"
        form.save()
        self.assertFalse(screen.lot_id)
        self.assertEqual(screen.lot_name, "L-PUT-NEUF")
        self.assertFalse(screen.product_qty)

    def test_the_other_lot_of_a_scanned_pallet_keeps_its_proposal(self):
        """Palette de deux lots : le premier rangé, le second reçoit encore
        la quantité de sa ligne de fiche. Le lot déjà scanné n'en reçoit plus
        (``test_a_pallet_already_scanned_gets_no_proposal``)."""
        picking, pallet = self._two_lot_pallet()
        screen = self._screen(picking)
        for barcode in (pallet.package_id.name, self.product_a.barcode, "L-PUT-1"):
            self._read(screen, barcode)
        self.assertEqual(screen.product_qty, 30, screen.message)
        # L'emplacement retenu, sur la quantité de la fiche : enregistré.
        self._read(screen, self.bin.barcode)
        self.assertTrue(picking.move_line_ids.filtered("barcode_scanned"), screen.message)
        screen = self._screen(picking)
        for barcode in (pallet.package_id.name, self.product_a.barcode, "L-PUT-2"):
            self._read(screen, barcode)
        self.assertEqual(screen.lot_name, "L-PUT-2", screen.message)
        self.assertEqual(screen.product_qty, 29, "la ligne de fiche du second lot")

    # ------------------------------------------------------------------
    # La palette lue remplit sa ligne de fiche (décision de Rachid du
    # 12 novembre 2026, guide MKZ A.4/A.5)
    # ------------------------------------------------------------------
    def _step_of(self, screen, field_name):
        return screen.option_group_id.option_ids.filtered(
            lambda option: option.field_name == field_name
        ).step

    def _awaited(self, screen):
        """Les champs que l'étape courante attend encore : exigés et vides.
        L'article et le lot partagent une étape ; seul ce qui manque les
        distingue."""
        return screen.option_group_id.option_ids.filtered(
            lambda option: option.step == screen.step
            and option.required
            and screen._wms_option_empty(option)
        ).mapped("field_name")

    def test_a_one_lot_pallet_fills_its_line_and_asks_for_the_location(self):
        """La palette d'un lot lue : l'article, le lot et la quantité de sa
        ligne de fiche sont à l'écran, qui demande l'emplacement. Celui-ci
        n'est jamais repris de la fiche : il reste à scanner."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        self.assertEqual(
            (
                screen.result_package_id,
                screen.product_id,
                screen.lot_id,
                screen.product_qty,
            ),
            (pallet.package_id, self.product_a, control.line_ids.lot_id, 55),
            screen.message,
        )
        self.assertEqual(screen.step, self._step_of(screen, "location_dest_id"))
        self.assertFalse(screen.location_dest_id, "l'emplacement se scanne")
        self.assertFalse(screen.wms_scanned_location_dest_id)

    def test_a_filled_pallet_scanned_at_its_location_validates(self):
        """La palette lue puis l'emplacement retenu scanné : le scan
        enregistre et prouve la ligne (décision du 12 novembre 2026), et la
        validation passe comme avant, à la quantité de la fiche."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        self._read(screen, self.bin.barcode)
        line = picking.move_line_ids.filtered("wms_scan_location_dest_id")
        self.assertEqual(
            (
                line.wms_scan_package_id,
                line.wms_scan_location_dest_id,
                line.lot_id.name,
                line.qty_picked,
            ),
            (pallet.package_id, self.bin, "L-PUT-1", 55),
        )
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id.location_id, self.bin)
        self.assertEqual(sum(pallet.package_id.quant_ids.mapped("quantity")), 55)

    def test_a_multi_lot_pallet_keeps_the_lot_step(self):
        """Palette de deux lots : l'article est rempli, le lot reste à lire ;
        lu, il reçoit la quantité de sa ligne et l'écran demande
        l'emplacement."""
        picking, pallet = self._two_lot_pallet()
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        self.assertEqual(screen.product_id, self.product_a, screen.message)
        self.assertFalse(screen.lot_id)
        self.assertFalse(screen.product_qty)
        self.assertEqual(screen.step, self._step_of(screen, "lot_id"))
        self.assertEqual(self._awaited(screen), ["lot_id"], "le lot, pas l'article")
        self._read(screen, "L-PUT-2")
        self.assertEqual(screen.product_qty, 29, screen.message)
        self.assertEqual(screen.step, self._step_of(screen, "location_dest_id"))

    @contextmanager
    def _record_sounds(self):
        """Les sons envoyés pendant le bloc, dans l'ordre : ``["ok"]``…"""
        sounds = []
        bus_class = type(self.env["bus.bus"])
        send = bus_class._sendone

        def recording(bus, target, notification_type, message):
            if notification_type == "stock_barcodes_sound":
                sounds.append(message["sound"])
            return send(bus, target, notification_type, message)

        with patch.object(bus_class, "_sendone", recording):
            yield sounds

    def _screen_state(self, screen):
        return (
            screen.result_package_id,
            screen.product_id,
            screen.lot_id,
            screen.product_qty,
            screen.location_dest_id,
            screen.step,
            screen.message_type,
            screen.message,
        )

    def test_the_filled_article_and_lot_codes_are_accepted_silently(self):
        """Le guide fait scanner l'article après la palette : à l'étape de
        l'emplacement, le code de l'article puis celui du lot déjà à l'écran
        ne changent rien, ne sonnent pas, et l'étape reste l'emplacement."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        before = self._screen_state(screen)
        self.assertEqual(screen.step, self._step_of(screen, "location_dest_id"))
        with self._record_sounds() as sounds:
            self._read(screen, self.product_a.barcode)
            self.assertEqual(self._screen_state(screen), before, screen.message)
            self._read(screen, "L-PUT-1")
            self.assertEqual(self._screen_state(screen), before, screen.message)
        self.assertEqual(sounds, [], "aucun son, ni d'erreur ni de succès")
        self._read(screen, self.bin.barcode)
        self.assertEqual(
            picking.move_line_ids.filtered("barcode_scanned").qty_picked,
            55,
            screen.message,
        )

    def test_another_article_code_on_a_filled_pallet_is_still_refused(self):
        """Un autre article que celui de la palette remplie : refusé comme
        avant, avec le son d'erreur ; l'écran garde la palette remplie."""
        self.product_b.barcode = "EAN-PUT-PB-002"
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        with self._record_sounds() as sounds:
            self._read(screen, self.product_b.barcode)
        self.assertEqual(screen.message_type, "not_found", screen.message)
        self.assertIn("ko", sounds)
        self.assertEqual(
            (screen.product_id, screen.lot_id.name, screen.step),
            (self.product_a, "L-PUT-1", self._step_of(screen, "location_dest_id")),
        )

    def test_a_pallet_without_a_control_line_fills_nothing(self):
        """Sans ligne de fiche pour la palette, l'écran demande l'article,
        comme avant."""
        picking, pallet = self._announced_reception()
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        self.assertEqual(screen.result_package_id, pallet.package_id, screen.message)
        self.assertFalse(screen.product_id)
        self.assertFalse(screen.lot_id)
        self.assertFalse(screen.product_qty)
        self.assertEqual(screen.step, self._step_of(screen, "product_id"))

    def test_another_pallet_read_after_a_filled_one_drops_its_fill(self):
        """La palette A remplie par sa fiche, vidée sans enregistrer, puis la
        palette B lue, sans ligne de fiche : l'article, le lot et la quantité
        de A quittent l'écran, qui demande l'article de B, comme avant la
        tâche 545. Une ligne de fiche ne porte que l'article de sa palette
        (``_check_pallet_identity``) : une palette de deux articles ne se
        contrôle pas, la palette hors fiche est le cas qui ne remplit rien."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        self.assertEqual(screen.product_qty, 55, screen.message)
        screen.action_clean_package()
        stray = self.env["stock.package"].create({"name": "PAL-HORS-FICHE-545"})
        self._read(screen, stray.name)
        self.assertEqual(screen.result_package_id, stray, screen.message)
        self.assertFalse(screen.product_id, "l'article de A ne reste pas")
        self.assertFalse(screen.lot_id, "le lot de A ne reste pas")
        self.assertFalse(screen.product_qty)
        self.assertEqual(screen.step, self._step_of(screen, "product_id"))
        self.assertEqual(self._awaited(screen), ["product_id"])

    def test_an_article_read_on_a_pallet_without_sheet_line_is_not_reaccepted(self):
        """Palette sans ligne de fiche : l'article et le lot lus à la main,
        puis le code de l'article relu à l'étape de l'emplacement est refusé,
        avec le son d'erreur, comme avant la tâche 545."""
        picking, pallet = self._announced_reception()
        screen = self._screen(picking)
        for barcode in (pallet.package_id.name, self.product_a.barcode, "L-PUT-1"):
            self._read(screen, barcode)
        self.assertEqual(screen.step, self._step_of(screen, "location_dest_id"))
        with self._record_sounds() as sounds:
            self._read(screen, self.product_a.barcode)
        self.assertEqual(screen.message_type, "not_found", screen.message)
        self.assertIn("ko", sounds)
        self.assertEqual(
            (screen.product_id, screen.lot_id.name),
            (self.product_a, "L-PUT-1"),
        )

    # ------------------------------------------------------------------
    # L'emplacement retenu ou proposé, scanné sur la quantité de la fiche,
    # enregistre la ligne (décision de Rachid du 12 novembre 2026)
    # ------------------------------------------------------------------
    def _scanned_lines(self, picking):
        return picking.move_line_ids.filtered("barcode_scanned")

    def _assert_saved_by_the_scan(self, picking, pallet, location, qty, screen):
        line = self._scanned_lines(picking)
        self.assertEqual(
            (
                line.wms_scan_package_id,
                line.wms_scan_location_dest_id,
                line.location_dest_id,
                line.lot_id.name,
                line.qty_picked,
            ),
            (pallet.package_id, location, location, "L-PUT-1", qty),
            screen.message,
        )
        # L'écran attend la palette suivante.
        self.assertFalse(screen.result_package_id)
        self.assertFalse(screen.product_id)
        self.assertFalse(screen.wms_scanned_package_id)
        self.assertFalse(screen.wms_scanned_location_dest_id)
        self.assertEqual(screen.step, self._step_of(screen, "result_package_id"))

    def _assert_waits_for_save(self, picking, pallet, location, screen):
        self.assertFalse(self._scanned_lines(picking), "rien n'est enregistré")
        self.assertEqual(
            (screen.result_package_id, screen.location_dest_id),
            (pallet.package_id, location),
            screen.message,
        )

    def test_the_retained_location_scanned_saves_the_proposed_quantity(self):
        """La palette lue remplit sa ligne de fiche (55) ; l'emplacement que
        la fiche retient scanné l'enregistre sans « Enregistrer », la preuve
        posée, avec un seul son ; la validation passe."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        self.assertEqual(screen.product_qty, 55, screen.message)
        with self._record_sounds() as sounds:
            self._read(screen, self.bin.barcode)
        self._assert_saved_by_the_scan(picking, pallet, self.bin, 55, screen)
        self.assertEqual(sounds, ["ok"])
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(pallet.package_id.location_id, self.bin)

    def test_the_article_and_lot_read_after_the_pallet_still_save_at_scan(self):
        """Le guide fait lire l'article et le lot après la palette : la
        quantité reste celle de la fiche, l'emplacement retenu enregistre."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read_pallet(screen, pallet)
        self._read(screen, self.bin.barcode)
        self._assert_saved_by_the_scan(picking, pallet, self.bin, 55, screen)

    def test_another_location_scanned_waits_for_save(self):
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        self._read(screen, self.other_bin.barcode)
        self._assert_waits_for_save(picking, pallet, self.other_bin, screen)
        self.assertEqual(screen.message_type, "info", screen.message)
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            self._scanned_lines(picking).wms_scan_location_dest_id, self.other_bin
        )

    def test_a_changed_quantity_waits_for_save(self):
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        # Tapée à l'écran : le client l'écrit avant d'envoyer le scan suivant.
        screen.product_qty = 50
        self._read(screen, self.bin.barcode)
        self._assert_waits_for_save(picking, pallet, self.bin, screen)
        self.assertEqual(screen.product_qty, 50)
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(self._scanned_lines(picking).qty_picked, 50)

    def test_a_location_entered_by_hand_is_never_saved_at_scan(self):
        """Saisie manuelle : l'emplacement tapé dans le champ du code, choisi
        dans la liste ou repris de la proposition n'enregistre rien."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        screen.manual_entry = True
        self._read(screen, self.bin.barcode)
        self._assert_waits_for_save(picking, pallet, self.bin, screen)
        screen.location_dest_id = self.other_bin
        screen.location_dest_id = self.bin
        self._assert_waits_for_save(picking, pallet, self.bin, screen)
        screen.manual_entry = False
        if hasattr(type(screen), "action_wms_use_suggestion"):
            screen.location_dest_id = self.other_bin
            self.assertEqual(screen.wms_suggested_location_id, self.bin)
            screen.action_wms_use_suggestion()
            self._assert_waits_for_save(picking, pallet, self.bin, screen)
        self.assertTrue(screen.action_confirm(), screen.message)

    def test_the_engine_proposed_location_scanned_saves(self):
        """Sans emplacement retenu par la fiche, l'emplacement que propose
        ``wms_scan_suggestion`` scanné enregistre ; un autre attend."""
        screen_class = type(self.env["wiz.stock.barcodes.read.picking"])
        if not hasattr(screen_class, "action_wms_use_suggestion"):
            self.skipTest("wms_scan_suggestion n'est pas installé")
        engine_class = type(self.env["wms.location.engine"])
        picking, pallet = self._announced_reception()
        control = self._control(picking, None)
        control.line_ids.quantity = 55
        with patch.object(
            engine_class,
            "suggest_location_with_reason",
            return_value=(self.other_bin, "proposée"),
        ):
            screen = self._screen(picking)
            self._read(screen, pallet.package_id.name)
            self._read(screen, self.bin.barcode)
            self._assert_waits_for_save(picking, pallet, self.bin, screen)
            self._read(screen, self.other_bin.barcode)
        self._assert_saved_by_the_scan(picking, pallet, self.other_bin, 55, screen)

    def test_a_save_at_scan_refused_by_its_level_sounds_as_save(self):
        """La position retenue d'un niveau du plan, devenue inaccessible :
        l'enregistrement du scan refuse comme « Enregistrer », une seule
        erreur, et rien n'est enregistré."""
        screen_class = type(self.env["wiz.stock.barcodes.read.picking"])
        if not hasattr(screen_class, "action_wms_use_suggestion"):
            self.skipTest("wms_scan_suggestion n'est pas installé")
        Location = self.env["stock.location"]
        chamber = Location.create(
            {
                "name": "Chambre 547",
                "usage": "internal",
                "location_id": self.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "QA",
                "wms_chamber_type": "storage",
                "wms_wall_position": 4,
            }
        )
        self.env["wms.location.generator"].create(
            {
                "chamber_id": chamber.id,
                "rack_start": 1,
                "rack_count": 1,
                "level_count": 1,
                "depth_to": 3,
                "storage_category_id": self.env["stock.storage.category"]
                .create({"name": "Niveau 547", "allow_new_product": "mixed"})
                .id,
            }
        )._wms_generate()
        p01, _p02, p03 = Location._wms_level_bins("QA-R01-E1").sorted(
            "wms_depth_position"
        )
        p03.barcode = "LOC-547-P03"
        picking, pallet = self._announced_reception()
        control = self._control(picking, p03)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        # L'allée bouchée devant la position retenue.
        self.env["stock.quant"]._update_available_quantity(
            self.product_a, p01, 1.0, owner_id=picking.owner_id
        )
        with self._record_sounds() as sounds:
            self._read(screen, p03.barcode)
        self.assertFalse(self._scanned_lines(picking), screen.message)
        self.assertEqual(screen.message_type, "more_match", screen.message)
        self.assertIn("QA-R01-E1", screen.message)
        self.assertEqual(sounds, ["ko"])
        refusal = screen.message
        with self._record_sounds() as saved:
            self.assertFalse(screen.action_confirm(), screen.message)
        self.assertEqual((screen.message, saved), (refusal, ["ko"]), "comme Save")
        self.assertFalse(self._scanned_lines(picking))

    def test_announced_pallet_with_cleared_package_is_not_exempt(self):
        """Une palette annoncée reste à scanner, même privée de son colis.

        Un responsable peut vider le colis de la palette : la validation lui en
        donne alors un nouveau, né pendant elle. La palette n'en reste pas
        moins annoncée, et a pu être scannée avant.
        """
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        old_package = pallet.package_id
        # Sur une ligne de contrôle, seul un responsable vide le colis
        # (décision du 13 novembre 2026).
        pallet.with_user(self.reviewers[1]).write({"package_id": False})
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")
        self.assertFalse(old_package.quant_ids)

    def test_forged_context_does_not_exempt(self):
        """La note des colis existants ne vient jamais du contexte."""
        picking, _pallet = self._announced_reception()
        self._control(picking, self.bin)
        forged = picking.with_context(_wms_scan_enforce_package_snapshot=0)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(forged)
        self.assertNotEqual(picking.state, "done")

    def _fresh_pallet(self, announced, user, product=None):
        pallet = (
            self.env["wms.pallet"]
            .with_user(user)
            .create(
                {
                    "owner_id": announced.owner_id.id,
                    "product_id": (product or announced.product_id).id,
                    "carton_qty": 60,
                    "dimension_id": announced.dimension_id.id,
                    "company_id": announced.company_id.id,
                    "sanitary_category_id": announced.sanitary_category_id.id,
                }
            )
        )
        # Décision du 4 novembre 2026 : chaque palette d'une réception porte
        # une valeur déclarée positive à « Valider » ; le coordinateur la
        # saisit depuis le bouton « Palettes ».
        self.env["wms.pallet"].browse(pallet.id).declared_value = 100.0
        return pallet

    def test_announced_goods_cannot_move_to_a_fresh_pallet(self):
        """Le magasinier ne contourne pas le scan en mettant les marchandises
        annoncées sur une palette neuve, dont le colis naîtrait à la validation."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        fresh = self._fresh_pallet(pallet, self.picker)
        with self.assertRaisesRegex(AccessError, "announced on the listing"):
            control.line_ids.with_user(self.picker).write({"pallet_id": fresh.id})
        self.assertEqual(control.line_ids.pallet_id, pallet)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_stock_manager_can_still_replace_an_announced_pallet(self):
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        manager = self.reviewers[1]
        fresh = self._fresh_pallet(pallet, manager)
        announced_package = pallet.package_id
        control.line_ids.with_user(manager).write({"pallet_id": fresh.id})
        self.assertEqual(control.line_ids.pallet_id, fresh)
        # Décision du 12 novembre 2026 : la palette mise sur la ligne a son
        # colis ; la palette annoncée garde celui du listing (I6).
        self.assertEqual(fresh.package_id.name, fresh.name)
        self.assertEqual(pallet.package_id, announced_package)
        self.assertTrue(announced_package.exists())

    def _extra_pallet(self, control, announced, cartons, product=None):
        """Une palette en plus du listing, saisie par le magasinier."""
        product = product or announced.product_id
        extra = self._fresh_pallet(announced, self.picker, product)
        lot = control.line_ids.filtered(
            lambda line: line.pallet_id == announced
        ).lot_id
        self.env["wms.reception.control.line"].with_user(self.picker).create(
            {
                "control_id": control.id,
                "pallet_id": extra.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "quantity": cartons,
                "carton_qty": cartons,
                "lot_id": lot.id if product == announced.product_id else False,
                "expiry_date": date(2027, 3, 31),
                "validated_location_id": self.bin.id,
            }
        )
        return extra

    def _count_announced_at_zero(self, control, announced):
        control.line_ids.filtered(
            lambda line: line.pallet_id == announced
        ).with_user(self.picker).write({"carton_qty": 0, "quantity": 0})

    def _pallet_lines(self, picking, pallet):
        return picking.move_line_ids.filtered(
            lambda line: line.result_package_id == pallet.package_id
        )

    def test_pallet_with_a_second_line_validates(self):
        """Une palette scannée puis complétée par le bouton « + N » de l'écran
        de scan a deux lignes de réception, la seconde sans scan, à
        l'emplacement par défaut : la validation garde la ligne scannée, à la
        quantité constatée, puis aligne la palette suivante sans relire la
        ligne supprimée."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        extra = self._extra_pallet(control, pallet, 10)
        self._scan(picking, pallet, self.bin, qty=20)
        # La copie tient lieu du « + N » de l'écran, qui seul pose la marque.
        lines = self._pallet_lines(picking, pallet).with_user(self.picker)
        with_scan_mark_guard(lines).copy(
            {"quantity": 40, "qty_picked": 40, "location_dest_id": picking.location_dest_id.id}
        )
        self.assertEqual(len(self._pallet_lines(picking, pallet)), 2)
        # La palette en plus a son colis dès sa ligne : elle se scanne aussi
        # (décision du 12 novembre 2026).
        self._scan(picking, extra, self.bin, qty=10, force=True)
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(sum(pallet.package_id.quant_ids.mapped("quantity")), 60)
        self.assertEqual(pallet.package_id.location_id, self.bin)
        self.assertEqual(sum(extra.package_id.quant_ids.mapped("quantity")), 10)

    def test_pallet_scanned_again_elsewhere_is_refused(self):
        """Un second scan de la palette ailleurs qu'à l'emplacement de la fiche
        est refusé, même si l'alignement sur la fiche supprimerait sa ligne."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.bin, qty=20)
        self._scan(picking, pallet, self.other_bin, qty=40)
        self.assertEqual(len(self._pallet_lines(picking, pallet)), 2)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_pallet_rescanned_at_the_controlled_location_is_put_right(self):
        """Recette du 27 octobre 2026 : la palette scannée ailleurs qu'à
        l'emplacement de la fiche se corrige à l'écran de scan. L'écran dit
        où la ranger ; scannée de nouveau à cet emplacement, elle y passe
        avec sa quantité, au lieu d'être refusée comme au-delà de la
        prévision."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        screen = self._scan(picking, pallet, self.other_bin)
        self.assertIn(self.bin.display_name, screen.message or "")
        screen = self._scan(picking, pallet, self.bin)
        self.assertIn(pallet.package_id.name, screen.message or "")
        lines = self._pallet_lines(picking, pallet)
        self.assertEqual(lines.location_dest_id, self.bin)
        self.assertEqual(lines.wms_scan_location_dest_id, self.bin)
        self.assertEqual(sum(lines.mapped("qty_picked")), 60)
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id.location_id, self.bin)
        self.assertEqual(sum(pallet.package_id.quant_ids.mapped("quantity")), 60)

    def test_part_scanned_elsewhere_moves_with_the_rest(self):
        """Une part de la palette scannée ailleurs suit le reste scanné à
        l'emplacement de la fiche : la palette n'y entre qu'une fois, entière."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.other_bin, qty=20)
        self._scan(picking, pallet, self.bin, qty=60)
        lines = self._pallet_lines(picking, pallet)
        self.assertEqual(lines.location_dest_id, self.bin)
        self.assertEqual(sum(lines.mapped("qty_picked")), 60)
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(pallet.package_id.location_id, self.bin)

    def test_pallet_partly_at_its_location_rescanned_there_is_put_right(self):
        """Une part déjà scannée à l'emplacement de la fiche compte aussi : la
        palette entière scannée de nouveau là n'y est pas comptée deux fois."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.bin, qty=20)
        self._scan(picking, pallet, self.other_bin, qty=40)
        self._scan(picking, pallet, self.bin, qty=60)
        lines = self._pallet_lines(picking, pallet)
        self.assertEqual(lines.location_dest_id, self.bin)
        self.assertEqual(sum(lines.mapped("qty_picked")), 60)
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(pallet.package_id.location_id, self.bin)

    def test_refused_rescan_leaves_the_pallet_where_it_was_scanned(self):
        """Un nouveau scan refusé (quantité au-delà de la prévision) ne
        déplace rien : la palette reste notée où elle avait été scannée."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.other_bin)
        screen = self._scan(picking, pallet, self.bin, qty=70, accepted=False)
        self.assertEqual(screen.product_qty, 70)
        lines = self._pallet_lines(picking, pallet)
        self.assertEqual(lines.location_dest_id, self.other_bin)
        self.assertEqual(lines.wms_scan_location_dest_id, self.other_bin)
        self.assertEqual(sum(lines.mapped("qty_picked")), 60)

    def test_rescan_below_the_scanned_quantity_is_refused(self):
        """Un nouveau scan confirmé à une quantité moindre que celle déjà
        scannée sur la palette est refusé, et ne déplace rien : l'écran dit la
        quantité à confirmer."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.other_bin)
        screen = self._scan(picking, pallet, self.bin, qty=1, accepted=False)
        self.assertIn("60", screen.message or "")
        lines = self._pallet_lines(picking, pallet)
        self.assertEqual(lines.location_dest_id, self.other_bin)
        self.assertEqual(lines.wms_scan_location_dest_id, self.other_bin)

    def test_non_conform_pallet_rescanned_into_quarantine_is_put_right(self):
        """Recette du 27 octobre 2026 (MKZ/IN/00003) : la palette non conforme
        scannée hors de la quarantaine que l'écran proposait. L'écran nomme la
        quarantaine ; la palette y est scannée de nouveau, et la réception se
        valide, palette en quarantaine."""
        if "wms_relay_kind" not in self.env["stock.location"]._fields:
            self.skipTest("wms_relay_zone n'est pas installé")
        picking, pallet = self._announced_reception()
        quarantine = self._location_under(picking.location_dest_id, "LOC-CTL-QUAR")
        quarantine.write({"wms_is_relay_zone": True, "wms_relay_kind": "quarantaine"})
        control = self._control(picking, None)
        control.line_ids.write({"line_status": "non_conform", "observation": "Cassée"})
        screen = self._scan(picking, pallet, self.bin)
        self.assertIn(quarantine.display_name, screen.message or "")
        self._scan(picking, pallet, quarantine)
        lines = self._pallet_lines(picking, pallet)
        self.assertEqual(lines.location_dest_id, quarantine)
        self.assertEqual(sum(lines.mapped("qty_picked")), 60)
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(pallet.package_id.location_id, quarantine)

    def test_rescan_elsewhere_than_the_controlled_location_moves_nothing(self):
        """Seul l'emplacement de la fiche reprend un scan : la palette scannée
        à sa place puis ailleurs reste refusée à la validation."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.bin, qty=20)
        self._scan(picking, pallet, self.other_bin, qty=40)
        lines = self._pallet_lines(picking, pallet)
        self.assertEqual(lines.location_dest_id, self.bin | self.other_bin)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)

    def _assert_extra_scan_required(self, picking, extra, user):
        """Non scannée, la palette en plus bloque la validation, en son nom."""
        with self.assertRaisesRegex(UserError, _REFUSAL) as caught:
            self._validate(picking, user)
        self.assertNotIsInstance(caught.exception, AccessError)
        self.assertIn(extra.name, str(caught.exception))
        self.assertNotEqual(picking.state, "done")

    def _assert_extra_stored(self, picking, extra, package, cartons):
        """C3 : la palette en plus entre en stock dans le colis né avec sa
        ligne, seul colis à son nom."""
        self.assertEqual(picking.state, "done")
        self.assertEqual(extra.package_id, package)
        self.assertEqual(
            self.env["stock.package"].search([("name", "=", extra.name)]), package
        )
        self.assertEqual(package.location_id, self.bin)
        self.assertEqual(sum(package.quant_ids.mapped("quantity")), cartons)

    def test_extra_unannounced_pallet_is_scanned(self):
        """Décision de Rachid du 12 novembre 2026 : la palette en plus du
        listing a son colis, donc son étiquette, dès sa ligne de contrôle. Elle
        se scanne au rangement comme une palette annoncée : non scannée, elle
        est refusée ; scannée, la réception se valide (C3)."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        extra = self._extra_pallet(control, pallet, 10)
        package = extra.package_id
        self.assertEqual(package.name, extra.name, "colis né avec la ligne")
        self._scan(picking, pallet, self.bin)
        self._assert_extra_scan_required(picking, extra, self.picker)
        self._scan(picking, extra, self.bin, qty=10, force=True)
        self.assertIs(self._validate(picking, self.picker), True)
        self._assert_extra_stored(picking, extra, package, 10)

    def test_stock_manager_is_refused_an_unscanned_labelled_extra_pallet(self):
        """Décision du 13 novembre 2026 : la palette en plus étiquetée se scanne
        au rangement par tous, responsable de stock compris, sans écart du
        listing."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        extra = self._extra_pallet(control, pallet, 10)
        self._scan(picking, pallet, self.bin)
        self._assert_extra_scan_required(picking, extra, self.reviewers[1])

    def test_extra_pallet_validates_unscanned_when_the_type_does_not_block(self):
        """L'issue reste de décocher « Scan bloquant » (``wms_scan_required``)
        sur le type d'opération : la même réception se valide sans scan."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        extra = self._extra_pallet(control, pallet, 10)
        package = extra.package_id
        picking.picking_type_id.wms_scan_required = False
        self.assertIs(self._validate(picking, self.picker), True)
        self._assert_extra_stored(picking, extra, package, 10)

    def test_removed_line_of_an_announced_pallet_keeps_its_package(self):
        """I6 : retirer la ligne d'une palette annoncée ne touche pas au colis
        que le listing lui a donné, même vide et à son nom."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        package = pallet.package_id
        control.line_ids.with_user(self.reviewers[1]).unlink()
        self.assertTrue(package.exists())
        self.assertEqual(pallet.package_id, package)

    def test_removed_line_of_an_announced_pallet_on_a_draft_reception(self):
        """I6, réception encore en brouillon : aucune ligne de stock ne vise
        encore le colis du listing ; seule l'annonce le garde."""
        picking, pallet = self._announced_reception(confirm=False)
        control = self._control(picking, self.bin)
        package = pallet.package_id
        self.assertFalse(
            self.env["stock.move.line"].search(
                [
                    "|",
                    ("package_id", "=", package.id),
                    ("result_package_id", "=", package.id),
                ]
            ),
            "le cas : rien d'autre ne protège le colis",
        )
        control.line_ids.with_user(self.reviewers[1]).unlink()
        self.assertTrue(package.exists())
        self.assertEqual(pallet.package_id, package)

    def test_extra_pallet_of_a_short_product_is_refused_to_a_picker(self):
        """La palette annoncée comptée à zéro, ses marchandises arrivées sur
        une palette en plus, du même article et du même lot. La palette en
        plus a son colis dès sa ligne : non scannée, elle est refusée comme
        toute palette, au nom du scan et non plus de la « Dispense limitée » du
        18 octobre 2026 ; scannée, le magasinier valide."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        self._count_announced_at_zero(control, pallet)
        extra = self._extra_pallet(control, pallet, 60)
        package = extra.package_id
        self._assert_extra_scan_required(picking, extra, self.picker)
        self._scan(picking, extra, self.bin, qty=60)
        self.assertIs(self._validate(picking, self.picker), True)
        self._assert_extra_stored(picking, extra, package, 60)

    def test_extra_pallet_packed_only_at_validation_keeps_the_limited_dispense(self):
        """Une palette en plus encore sans colis à « Valider » (ligne saisie
        avant le 12 novembre 2026, colis retiré) reçoit le sien pendant la
        validation et garde la dispense du 17 octobre 2026, limitée le 18 : la
        palette annoncée du même article comptée à zéro, le magasinier est
        renvoyé à un responsable."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        self._count_announced_at_zero(control, pallet)
        extra = self._extra_pallet(control, pallet, 60)
        extra.with_user(self.reviewers[1]).write({"package_id": False})
        with self.assertRaises(AccessError) as caught:
            self._validate(picking, self.picker)
        self.assertIn(self.product_a.display_name, str(caught.exception))
        self.assertIn(pallet.name, str(caught.exception))
        self.assertIn("have a stock manager validate", str(caught.exception))
        self.assertNotEqual(picking.state, "done")
        self.assertIs(self._validate(picking, self.reviewers[1]), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(extra.package_id.location_id, self.bin)

    def test_control_of_an_announced_reception_always_reads_its_listing(self):
        """Créée par RPC, sans l'onchange, la fiche reprend le listing de sa
        réception ; elle ne peut pas le perdre : sans lui, le manque de la
        palette annoncée ne retirerait plus la dispense de la palette en plus."""
        picking, _pallet = self._announced_reception()
        control = (
            self.env["wms.reception.control"]
            .with_user(self.picker)
            .create(
                {
                    "picking_id": picking.id,
                    "owner_id": (picking.owner_id or picking.partner_id).id,
                    "truck_plate": "12345-A-6",
                    "arrival_datetime": datetime(2026, 9, 23, 8, 0),
                }
            )
        )
        self.assertEqual(control.listing_id, picking.wms_reception_listing_id)
        with self.assertRaises(AccessError):
            control.with_user(self.picker).write({"listing_id": False})
        self.assertEqual(control.listing_id, picking.wms_reception_listing_id)

    def test_control_created_from_a_context_default_reads_its_listing(self):
        """La réception passée en défaut du contexte, comme le fait le bouton :
        Odoo ne l'applique qu'au fond de ``create``, la fiche lit pourtant le
        listing de sa réception."""
        picking, _pallet = self._announced_reception()
        control = (
            self.env["wms.reception.control"]
            .with_user(self.picker)
            .with_context(default_picking_id=picking.id)
            .create(
                {
                    "owner_id": (picking.owner_id or picking.partner_id).id,
                    "truck_plate": "12345-A-8",
                    "arrival_datetime": datetime(2026, 9, 23, 10, 0),
                }
            )
        )
        self.assertEqual(control.listing_id, picking.wms_reception_listing_id)

    def test_extra_pallet_of_a_short_product_validated_by_a_stock_manager(self):
        """Le responsable de stock n'en est pas dispensé non plus : la palette
        en plus a son étiquette, la palette et l'emplacement sont les deux
        preuves du rangement (décision D2 du 17 octobre 2026)."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        self._count_announced_at_zero(control, pallet)
        extra = self._extra_pallet(control, pallet, 60)
        package = extra.package_id
        self._assert_extra_scan_required(picking, extra, self.reviewers[1])
        self._scan(picking, extra, self.bin, qty=60)
        self.assertIs(self._validate(picking, self.reviewers[1]), True)
        self._assert_extra_stored(picking, extra, package, 60)

    def test_extra_pallet_of_another_product_is_scanned(self):
        """Une palette en plus d'un autre article se scanne de même."""
        self.product_b.barcode = "EAN-PUT-PB-002"
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        self._count_announced_at_zero(control, pallet)
        extra = self._extra_pallet(control, pallet, 10, self.product_b)
        package = extra.package_id
        self._assert_extra_scan_required(picking, extra, self.picker)
        self._scan(
            picking, extra, self.bin, qty=10, product=self.product_b, lot=None, force=True
        )
        self.assertIs(self._validate(picking, self.picker), True)
        self._assert_extra_stored(picking, extra, package, 10)

    # ------------------------------------------------------------------
    # Réception sans listing : la palette a son colis dès sa ligne de
    # contrôle (12 novembre 2026), son scan reste facultatif (17 octobre 2026)
    # ------------------------------------------------------------------
    def _unannounced_reception(self, cartons=10):
        in_type = self.env.ref("stock.warehouse0").in_type_id
        in_type.write(
            {
                "wms_scan_required": True,
                "barcode_option_group_id": self.env.ref(RECEPTION_PUTAWAY_GROUP).id,
            }
        )
        stock = self.env.ref("stock.stock_location_stock")
        vals = {
            "picking_type_id": in_type.id,
            "location_id": self.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": stock.id,
            "owner_id": self.owner.id,
        }
        if "wms_valeur_declaree" in self.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 200
        picking = self.env["stock.picking"].create(vals)
        control = self.env["wms.reception.control"].create(
            {"picking_id": picking.id, "owner_id": self.owner.id}
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product_a.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": cartons,
                "declared_value": 100,
            }
        )
        lot = self.env["stock.lot"].create(
            {"name": "L-SANS-LISTING", "product_id": self.product_a.id}
        )
        self.env["wms.reception.control.line"].create(
            {
                "control_id": control.id,
                "pallet_id": pallet.id,
                "product_id": self.product_a.id,
                "quantity": cartons,
                "uom_id": self.product_a.uom_id.id,
                "carton_qty": cartons,
                "lot_id": lot.id,
                "expiry_date": date(2027, 12, 31),
                "validated_location_id": self.bin.id,
            }
        )
        package = pallet.package_id
        self.assertEqual(package.name, pallet.name, "colis né avec la ligne")
        self.assertFalse(package.quant_ids, "rien n'est reçu avant la validation")
        return picking, pallet

    def test_unannounced_reception_validates_without_scan(self):
        picking, pallet = self._unannounced_reception()
        package = pallet.package_id
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id, package, "aucun second colis (I3)")
        self.assertEqual(
            self.env["stock.package"].search([("name", "=", pallet.name)]), package
        )
        self.assertEqual(pallet.package_id.location_id, self.bin)
        self.assertEqual(pallet.package_id.quant_ids.quantity, 10)

    def test_unannounced_pallet_scanned_before_validation(self):
        """C3 sans listing : l'étiquette imprimée à l'arrivée se scanne au
        rangement avant « Valider », puis la réception se valide, un seul
        colis. Le scan reste facultatif sans listing (17 octobre 2026)."""
        picking, pallet = self._unannounced_reception()
        package = pallet.package_id
        self._scan(picking, pallet, self.bin, qty=10, lot="L-SANS-LISTING", force=True)
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id, package)
        self.assertEqual(
            self.env["stock.package"].search([("name", "=", pallet.name)]), package
        )
        self.assertEqual(package.location_id, self.bin)
        self.assertEqual(sum(package.quant_ids.mapped("quantity")), 10)

    # Constat du 7 novembre 2026 (MKZ/IN/00010) : la dispense n'a pas joué, le
    # colis de la palette étant né avant le « Valider » final. Un « Valider »
    # refusé ne laisse rien (la transaction est annulée, colis compris) ; celui
    # qui s'arrête sur l'assistant de reliquat, si.
    def test_unannounced_pallet_stays_exempt_through_the_backorder_wizard(self):
        """Un « Valider » qui s'arrête sur l'assistant de reliquat est
        enregistré avec le colis né ; le bouton de l'assistant relance la
        validation, où ce colis n'est plus nouveau."""
        picking, pallet = self._unannounced_reception()
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product_a.id,
                "product_uom_qty": 20,
                "uom_id": self.product_a.uom_id.id,
                "location_id": picking.location_id.id,
                "location_dest_id": picking.location_dest_id.id,
            }
        )
        action = self._validate(picking, self.picker)
        self.assertIsInstance(action, dict, "attendu : l'assistant de reliquat")
        self.assertEqual(action.get("res_model"), "stock.backorder.confirmation")
        self.assertTrue(pallet.package_id, "le colis est né au premier clic")
        wizard = Form(
            self.env[action["res_model"]]
            .with_user(self.picker)
            .with_context(**action["context"])
        ).save()
        wizard.process()
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id.location_id, self.bin)

    # ------------------------------------------------------------------
    # Cas joués sans fiche jusqu'au 3 novembre 2026, repris sur une
    # réception contrôlée : wms_scan_enforce dépend désormais de
    # wms_reception_control, et une réception 3PL a toujours sa fiche.
    # ------------------------------------------------------------------
    def _scanned_line(self, picking):
        line = picking.move_line_ids.filtered("wms_scan_package_id")
        self.assertEqual(len(line), 1)
        return line

    def test_pallet_with_its_location_typed_by_hand_is_refused(self):
        """La palette scannée, l'emplacement saisi à la main : refusé."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        screen = self._screen(picking)
        self._read_pallet(screen, pallet)
        screen.manual_entry = True
        screen.location_dest_id = self.bin
        screen.product_qty = 60
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertTrue(picking.move_line_ids.filtered("qty_picked"))
        self.assertFalse(picking.move_line_ids.wms_scan_location_dest_id)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_scanned_goods_put_into_another_pallet_are_refused(self):
        """Après le scan, la ligne passe sur un autre colis : la palette de
        la fiche n'a plus de ligne scannée."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.bin)
        other = self.env["stock.package"].create({"name": "PAL-CTL-AUTRE"})
        self._scanned_line(picking).result_package_id = other
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_scanned_line_without_destination_pallet_is_refused(self):
        """Après le scan, la ligne perd sa palette de destination : rien ne
        dit plus ce qui a été rangé."""
        picking, pallet = self._announced_reception()
        self._control(picking, self.bin)
        self._scan(picking, pallet, self.bin)
        self._scanned_line(picking).result_package_id = False
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_draft_reception_without_lines_is_refused(self):
        """Laissée en brouillon, sans ligne : la validation la prépare
        d'après sa fiche, puis la garde juge les lignes nées ainsi."""
        picking, _pallet = self._announced_reception(confirm=False)
        self.assertEqual(picking.state, "draft")
        self.assertFalse(picking.move_line_ids)
        self._control(picking, self.bin)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            self._validate(picking)
        self.assertNotEqual(picking.state, "done")

    def test_unarmed_type_validates_a_controlled_reception_without_scan(self):
        """« Scan bloquant » décoché : la réception contrôlée se valide sans
        scan."""
        picking, pallet = self._announced_reception()
        picking.picking_type_id.wms_scan_required = False
        self._control(picking, self.bin)
        self.assertIs(self._validate(picking), True)
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.package_id.location_id, self.bin)
