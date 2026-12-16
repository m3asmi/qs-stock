# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""« Demander validation » depuis l'écran de scan d'une réception contrôlée.

Le réceptionnaire n'a que « Demander validation » de la réception, puis le
circuit d'approbation suit (fiche A.6). Une fois chaque palette de la fiche de
contrôle prouvée au rangement, l'écran de scan offre le même bouton : il
appelle ``stock.picking.request_validation`` lui-même, de sorte que chaque
surcharge s'applique (verrou de la validation finale de
``wms_picking_workflow``). Une palette encore à prouver le refuse, côté
serveur.
"""

from datetime import date, datetime

from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from odoo.addons.wms_reception_listing.tests.common import (
    ReceptionListingCase,
    make_xlsx,
)

RECEPTION_PUTAWAY_GROUP = (
    "wms_scan_enforce.stock_barcodes_option_group_reception_putaway"
)
HEADER = [
    "client_ref", "product_ref", "designation", "quantity", "pallet_ref",
    "cartons/palette", "lot", "dlc", "valeur declaree",
]
_UNPROVEN = "not proven|pas prouvée"
_NOT_OFFERED = "only on a controlled reception|que pour une réception contrôlée"


def _row(ref, lot, value=1000):
    return [ref, "PA-001", "Produit A", 60, ref, 60, lot, date(2027, 3, 31), value]


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanRequestValidation(ReceptionListingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.reviewers = []
        if "wms.reception.control" not in cls.env or not cls.env.ref(
            "wms_picking_workflow.group_n2_chef_entrepot", raise_if_not_found=False
        ):
            return
        cls.product_a.write({"tracking": "lot", "barcode": "EAN-RQV-PA-001"})
        cls.reviewers = [
            cls._reviewer("N2", "group_n2_chef_entrepot", False),
            cls._reviewer("N3", "group_n3_resp_logistique", True),
        ]
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Réceptionnaire écran de scan",
                "login": "receptionnaire.demande.validation",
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
                    ("Alvéole RQV-1", "LOC-RQV-1"),
                    ("Alvéole RQV-2", "LOC-RQV-2"),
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
                "name": "Demande validation %s" % name,
                "login": "request_validation_reviewer_%s" % name.lower(),
                "group_ids": [(6, 0, (stock_group | tier_group).ids)],
            }
        )

    # ------------------------------------------------------------------
    # Le circuit
    # ------------------------------------------------------------------
    def _reception(self, *rows):
        listing = self._import(
            make_xlsx([HEADER, *(rows or [_row("PAL-RQV-1", "L-RQV-1")])]),
            "demande-validation.xlsx",
        )
        listing.action_confirm()
        picking = listing.picking_id
        picking.picking_type_id.write(
            {
                "wms_scan_required": True,
                "barcode_option_group_id": self.env.ref(RECEPTION_PUTAWAY_GROUP).id,
            }
        )
        picking.action_confirm()
        pallets = listing.line_ids.pallet_id
        self.assertTrue(all(pallets.mapped("package_id")))
        return picking, pallets

    def _control(self, picking, location):
        action = picking.action_wms_control_reception()
        form = Form(
            self.env["wms.reception.control"].with_context(**action["context"])
        )
        form.truck_plate = "12345-A-6"
        form.arrival_datetime = datetime(2026, 9, 23, 8, 0)
        control = form.save()
        control.line_ids.write({"validated_location_id": location.id})
        return control

    def _screen(self, picking):
        action = picking.with_user(self.picker).action_barcode_scan()
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def _read(self, screen, barcode):
        screen._barcode_scanned = barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _scan(self, picking, pallet, location, lot, qty=60, force=False):
        """``force`` : la palette dépasse la demande (réception sans listing),
        l'opérateur touche « Forcer ». Une ``qty`` autre que la proposée est
        tapée avant l'emplacement ; l'emplacement retenu scanné sur la quantité
        proposée enregistre la ligne sans « Enregistrer »."""
        screen = self._screen(picking)
        for barcode in (pallet.package_id.name, self.product_a.barcode, lot):
            self._read(screen, barcode)
        if screen.product_qty != qty:
            screen.product_qty = qty
        self._read(screen, location.barcode)
        if not force and not screen.result_package_id:
            # Enregistrée par le scan de l'emplacement (décision du
            # 12 novembre 2026).
            return screen
        screen.product_qty = qty
        if force:
            self.assertFalse(screen.action_confirm(), "attendu : au-delà de la demande")
            self.assertTrue(screen.action_force_done(), screen.message)
        else:
            self.assertTrue(screen.action_confirm(), screen.message)
        return screen

    def _unannounced_reception(self):
        """Sans listing : la palette a son colis dès sa ligne de contrôle, son
        scan reste facultatif (``test_reception_control_putaway_scan``)."""
        in_type = self.env.ref("stock.warehouse0").in_type_id
        in_type.write(
            {
                "wms_scan_required": True,
                "barcode_option_group_id": self.env.ref(RECEPTION_PUTAWAY_GROUP).id,
            }
        )
        vals = {
            "picking_type_id": in_type.id,
            "location_id": self.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": self.env.ref("stock.stock_location_stock").id,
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
                "carton_qty": 10,
                "declared_value": 100,
            }
        )
        lot = self.env["stock.lot"].create(
            {"name": "L-RQV-SANS", "product_id": self.product_a.id}
        )
        self.env["wms.reception.control.line"].create(
            {
                "control_id": control.id,
                "pallet_id": pallet.id,
                "product_id": self.product_a.id,
                "quantity": 10,
                "uom_id": self.product_a.uom_id.id,
                "carton_qty": 10,
                "lot_id": lot.id,
                "expiry_date": date(2027, 12, 31),
                "validated_location_id": self.bin.id,
            }
        )
        self.assertTrue(pallet.package_id, "colis né avec la ligne")
        return picking, pallet

    def _approve_and_validate(self, picking):
        for reviewer in self.reviewers:
            picking.with_user(reviewer).validate_tier()
        picking.invalidate_recordset(["validation_status", "validated"])
        return picking.with_user(self.picker).button_validate()

    def _offered(self, screen):
        self.env.invalidate_all()
        return screen.wms_can_request_validation

    def _review_signature(self, picking):
        return sorted(
            (review.definition_id.id, review.sequence, review.status)
            for review in picking.review_ids
        )

    # ------------------------------------------------------------------
    # Les cas
    # ------------------------------------------------------------------
    def test_every_pallet_proven_requests_the_same_reviews_as_the_form(self):
        on_screen, pallets = self._reception(_row("PAL-RQV-1", "L-RQV-1"))
        self._control(on_screen, self.bin)
        screen = self._scan(on_screen, pallets, self.bin, "L-RQV-1")
        twin, twin_pallets = self._reception(_row("PAL-RQV-9", "L-RQV-9"))
        self._control(twin, self.bin)
        self._scan(twin, twin_pallets, self.bin, "L-RQV-9")

        self.assertTrue(self._offered(screen))
        self.assertIs(screen.action_wms_request_validation(), True)
        twin.with_user(self.picker).request_validation()

        self.assertTrue(on_screen.review_ids)
        self.assertEqual(
            self._review_signature(on_screen), self._review_signature(twin)
        )
        self.assertEqual(on_screen.review_ids.requested_by, self.picker)
        self.assertEqual(on_screen.wms_reception_stage, "to_approve")
        # Demandée, la réception n'offre plus le bouton.
        self.assertFalse(self._offered(screen))
        # La palette prouvée à l'écran l'est pour la validation.
        self.assertIs(self._approve_and_validate(on_screen), True)
        self.assertEqual(on_screen.state, "done")

    def test_unscanned_pallet_is_refused_and_creates_no_review(self):
        picking, pallets = self._reception(
            _row("PAL-RQV-1", "L-RQV-1"), _row("PAL-RQV-2", "L-RQV-2")
        )
        self.assertEqual(len(pallets), 2)
        self._control(picking, self.bin)
        first = pallets.filtered(lambda pallet: pallet.lot_id.name == "L-RQV-1")
        screen = self._scan(picking, first, self.bin, "L-RQV-1")
        self.assertFalse(self._offered(screen))
        with self.assertRaisesRegex(UserError, _UNPROVEN) as refusal:
            screen.action_wms_request_validation()
        self.assertIn((pallets - first).package_id.name, str(refusal.exception))
        self.assertFalse(picking.review_ids)

    def test_pallet_scanned_elsewhere_than_its_sheet_location_is_refused(self):
        picking, pallets = self._reception()
        self._control(picking, self.bin)
        screen = self._scan(picking, pallets, self.other_bin, "L-RQV-1")
        self.assertFalse(self._offered(screen))
        with self.assertRaisesRegex(UserError, _UNPROVEN):
            screen.action_wms_request_validation()
        self.assertFalse(picking.review_ids)

    def test_unannounced_pallet_needs_no_scan_as_at_validation(self):
        """Sans listing, la validation ne demande pas le scan de la palette :
        l'écran offre la demande sans lui."""
        picking, _pallet = self._unannounced_reception()
        screen = self._screen(picking)
        self.assertTrue(self._offered(screen))
        screen.action_wms_request_validation()
        self.assertTrue(picking.review_ids)
        # La validation l'accepte de même.
        self.assertIs(self._approve_and_validate(picking), True)
        self.assertEqual(picking.state, "done")

    def test_unannounced_pallet_scanned_elsewhere_is_refused(self):
        """Sans listing aussi, une palette scannée ailleurs qu'à l'emplacement
        de sa fiche est refusée par l'alignement : l'écran refuse la demande."""
        picking, pallet = self._unannounced_reception()
        screen = self._scan(
            picking, pallet, self.other_bin, "L-RQV-SANS", qty=10, force=True
        )
        self.assertFalse(self._offered(screen))
        with self.assertRaisesRegex(UserError, _UNPROVEN):
            screen.action_wms_request_validation()
        self.assertFalse(picking.review_ids)
        # La validation la refuse de même, une fois le circuit joué.
        picking.with_user(self.picker).request_validation()
        with self.assertRaisesRegex(UserError, "Cannot validate the putaway"):
            self._approve_and_validate(picking)

    def test_reception_already_requested_is_not_offered_again(self):
        picking, pallets = self._reception()
        self._control(picking, self.bin)
        screen = self._scan(picking, pallets, self.bin, "L-RQV-1")
        picking.with_user(self.picker).request_validation()
        reviews = picking.review_ids
        self.assertTrue(reviews)
        self.assertFalse(self._offered(screen))
        with self.assertRaisesRegex(UserError, _NOT_OFFERED):
            screen.action_wms_request_validation()
        self.assertEqual(picking.review_ids, reviews)

    def test_reception_without_control_sheet_is_not_offered(self):
        picking, _pallets = self._reception()
        screen = self._screen(picking)
        self.assertFalse(self._offered(screen))
        with self.assertRaisesRegex(UserError, _NOT_OFFERED):
            screen.action_wms_request_validation()
        self.assertFalse(picking.review_ids)

    def test_outgoing_screen_is_not_offered(self):
        out_type = self.env.ref("stock.picking_type_out")
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": out_type.id,
                "location_id": out_type.default_location_src_id.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product_b.id,
                            "product_uom_qty": 1,
                            "location_id": out_type.default_location_src_id.id,
                            "location_dest_id": self.env.ref(
                                "stock.stock_location_customers"
                            ).id,
                        },
                    )
                ],
            }
        )
        picking.action_confirm()
        screen = self._screen(picking)
        self.assertFalse(self._offered(screen))
        with self.assertRaisesRegex(UserError, _NOT_OFFERED):
            screen.action_wms_request_validation()
        self.assertFalse(picking.review_ids)

    def test_final_validation_lock_applies_through_the_screen(self):
        picking, pallets = self._reception(_row("PAL-RQV-1", "L-RQV-1", 1000))
        if "wms_n3_verrouille" not in picking._fields:
            self.skipTest("wms_picking_workflow n'est pas installé")
        if "wms_valeur_declaree" not in picking._fields:
            self.skipTest("wms_reception_valuation n'est pas installé")
        picking.company_id.write(
            {"wms_n3_mode": "conditionnel", "wms_seuil_n3": 500.0}
        )
        self._control(picking, self.bin)
        screen = self._scan(picking, pallets, self.bin, "L-RQV-1")
        self.assertGreater(picking.wms_valeur_declaree, 500.0)
        self.assertFalse(picking.wms_n3_verrouille)
        self.assertTrue(self._offered(screen))
        screen.action_wms_request_validation()
        self.assertTrue(picking.wms_n3_verrouille)
        self.assertEqual(picking.wms_n3_valeur_retenue, picking.wms_valeur_declaree)
        n3_group = self.env.ref("wms_picking_workflow.group_n3_resp_logistique")
        self.assertIn(
            n3_group, picking.review_ids.definition_id.mapped("reviewer_group_id")
        )
