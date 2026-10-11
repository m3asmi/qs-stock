# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""La règle de zone vise la destination et la chambre qui la contient.

Décision du 11 octobre 2026 : un casier (sans catégorie, ``is_zone`` faux)
d'une chambre interdite est refusé comme la chambre elle-même, à chaque étape
du mouvement. Un refus est consigné par une transaction séparée
(``wms.zone.refusal``) : chaque test efface ce qu'il a fait valider.
"""
from odoo import api
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, new_test_user, tagged

from .common import create_zone_category


class ZoneChamberCommon(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cat_fish = create_zone_category(cls.env, "Fish (chamber)", "TEST_CH_FISH")
        cls.cat_produce = create_zone_category(
            cls.env, "Produce (chamber)", "TEST_CH_PRODUCE", cls.cat_fish
        )
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.stock = warehouse.lot_stock_id
        cls.chamber_forbidden, cls.bin_forbidden = cls._chamber(
            "Chamber Forbidden", cls.cat_produce
        )
        cls.chamber_compatible, cls.bin_compatible = cls._chamber(
            "Chamber Compatible", cls.cat_fish
        )
        # Libre au départ : rendue interdite une fois la ligne réservée, pour
        # que seul le contrôle de l'étape (réservation, validation) la voie.
        cls.chamber_later, cls.bin_later = cls._chamber("Chamber Later")
        cls.fish = cls.env["product.template"].create(
            {
                "name": "Fish (chamber)",
                "type": "consu",
                "is_storable": True,
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                "wms_zone_category_id": cls.cat_fish.id,
            }
        ).product_variant_id
        cls.user_authorize = new_test_user(
            cls.env,
            login="wms_chamber_authorize",
            groups="stock.group_stock_user,wms_security.group_derogation_authorize",
        )

    @classmethod
    def _chamber(cls, name, category=None):
        chamber = cls.env["stock.location"].create(
            {
                "name": name,
                "location_id": cls.stock.location_id.id,
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": category.id if category else False,
            }
        )
        bin_location = cls.env["stock.location"].create(
            {"name": "%s - Bin" % name, "location_id": chamber.id, "usage": "internal"}
        )
        return chamber, bin_location

    def setUp(self):
        super().setUp()
        self.addCleanup(self._delete_committed_refusals)

    def _committed_refusals(self):
        with self.registry.cursor() as cr:
            env = api.Environment(cr, api.SUPERUSER_ID, {})
            return env["wms.zone.refusal"].search_read(
                [("product_id", "=", self.fish.id)], order="id"
            )

    def _delete_committed_refusals(self):
        with self.registry.cursor() as cr:
            env = api.Environment(cr, api.SUPERUSER_ID, {})
            env["wms.zone.refusal"].search([("product_id", "=", self.fish.id)]).unlink()

    def _expected_refusal(self, zone):
        return (
            f"Cannot move product '{self.fish.display_name}' (storage category: "
            f"{self.cat_fish.name}) into zone '{zone.display_name}' "
            f"(zone category: {zone.wms_zone_category_id.name}). "
            "These storage categories are incompatible."
        )

    def _make_move(self, dest):
        return self.env["stock.move"].create(
            {
                "product_id": self.fish.id,
                "product_uom_qty": 1.0,
                "uom_id": self.fish.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": dest.id,
            }
        )

    def _reserved_move(self, dest, package=None):
        self.env["stock.quant"]._update_available_quantity(self.fish, self.stock, 5.0)
        move = self._make_move(dest)
        move._action_confirm()
        move._action_assign()
        if package:
            move.move_line_ids.result_package_id = package
        return move

    def _derogation(self, location, **couple):
        return self.env(user=self.user_authorize)["wms.zone.derogation"].create(
            dict(couple, location_id=location.id, justification="Chamber rule test.")
        )


@tagged("at_install", "-post_install")
class TestZoneChamber(ZoneChamberCommon):
    def test_move_into_bin_of_forbidden_chamber_refused_and_recorded(self):
        with self.assertRaises(ValidationError) as caught:
            self._make_move(self.bin_forbidden)
        self.assertIs(type(caught.exception), ValidationError)
        self.assertEqual(
            str(caught.exception), self._expected_refusal(self.chamber_forbidden)
        )
        [refusal] = self._committed_refusals()
        self.assertEqual(refusal["location_dest_id"], self.bin_forbidden.id)
        self.assertEqual(
            refusal["reason"], self._expected_refusal(self.chamber_forbidden)
        )

    def test_reservation_into_bin_of_forbidden_chamber_refused(self):
        move = self._reserved_move(self.bin_later)
        self.chamber_later.wms_zone_category_id = self.cat_produce
        with self.assertRaises(ValidationError) as caught:
            move._action_assign()
        self.assertEqual(
            str(caught.exception), self._expected_refusal(self.chamber_later)
        )

    def test_validation_into_bin_of_forbidden_chamber_refused(self):
        move = self._reserved_move(self.bin_later)
        move.picked = True
        self.chamber_later.wms_zone_category_id = self.cat_produce
        with self.assertRaises(ValidationError) as caught:
            move._action_done()
        self.assertEqual(
            str(caught.exception), self._expected_refusal(self.chamber_later)
        )
        self.assertNotEqual(move.state, "done")

    def test_bin_of_compatible_chamber_passes(self):
        move = self._reserved_move(self.bin_compatible)
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_chamber_itself_unchanged(self):
        with self.assertRaises(ValidationError) as caught:
            self._make_move(self.chamber_forbidden)
        self.assertEqual(
            str(caught.exception), self._expected_refusal(self.chamber_forbidden)
        )
        self.assertTrue(self._make_move(self.chamber_compatible))

    def test_product_derogation_on_bin_lets_the_product_in(self):
        self._derogation(self.bin_forbidden, product_id=self.fish.id)
        move = self._reserved_move(self.bin_forbidden)
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_ignore_derogation_still_refuses_a_bin_of_a_forbidden_chamber(self):
        self._derogation(self.bin_forbidden, product_id=self.fish.id)
        derogation = self._derogation(self.chamber_forbidden, product_id=self.fish.id)
        with self.assertRaises(ValidationError):
            self.env["stock.move"]._wms_check_zone_pair(
                self.fish, self.bin_forbidden, ignore_derogation=True
            )
        # Le transfert correctif vérifie sa destination sans dérogation.
        derogation.corrective_dest_location_id = self.bin_forbidden
        with self.assertRaises(ValidationError):
            derogation.action_plan_corrective_transfer()


# wms_pallet dépend de ce module : il n'est installé qu'après lui, donc ce test
# tourne en post_install et s'écarte proprement sans wms_pallet.
@tagged("post_install", "-at_install")
class TestZoneChamberPallet(ZoneChamberCommon):
    def setUp(self):
        super().setUp()
        if "wms.pallet" not in self.env:
            self.skipTest("wms_pallet not installed in this database")
        self.dimension = self.env["wms.pallet.dimension"].search([], limit=1)
        if not self.dimension:
            self.dimension = self.env["wms.pallet.dimension"].create(
                {
                    "name": "Test dim (chamber)",
                    "length_mm": 1200,
                    "width_mm": 800,
                    "height_mm": 1500,
                }
            )
        self.owner = self.env["res.partner"].create({"name": "Chamber"})

    def _pallet(self, name):
        package = self.env["stock.package"].create({"name": name})
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.fish.id,
                "carton_qty": 1,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
            }
        )
        return pallet, package

    def _pallet_derogation_on_forbidden_chamber(self):
        pallet, package = self._pallet("PAL-CHAMBER-DEROGATED")
        self._derogation(
            self.chamber_forbidden, pallet_ref=f"wms.pallet,{pallet.id}"
        )
        return pallet, package

    def test_new_transfer_of_the_derogated_pallet_into_a_bin_is_done(self):
        _pallet, package = self._pallet_derogation_on_forbidden_chamber()
        self.env["stock.quant"]._update_available_quantity(
            self.fish, self.stock, 1.0, package_id=package
        )
        move = self._make_move(self.bin_forbidden)
        move._action_confirm()
        move._action_assign()
        self.assertEqual(move.move_line_ids.package_id, package)
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_another_pallet_of_the_product_is_refused_and_recorded(self):
        self._pallet_derogation_on_forbidden_chamber()
        other, package = self._pallet("PAL-CHAMBER-OTHER")
        self.env["stock.quant"]._update_available_quantity(
            self.fish, self.stock, 1.0, package_id=package
        )
        move = self._make_move(self.bin_forbidden)
        move._action_confirm()
        with self.assertRaises(ValidationError) as caught:
            move._action_assign()
        self.assertEqual(
            str(caught.exception), self._expected_refusal(self.chamber_forbidden)
        )
        [refusal] = self._committed_refusals()
        self.assertEqual(refusal["location_dest_id"], self.bin_forbidden.id)
        self.assertEqual(refusal["pallet_name"], other.display_name)

    def test_raw_stock_of_the_product_is_refused(self):
        self._pallet_derogation_on_forbidden_chamber()
        self.env["stock.quant"]._update_available_quantity(self.fish, self.stock, 1.0)
        move = self._make_move(self.bin_forbidden)
        move._action_confirm()
        with self.assertRaises(ValidationError):
            move._action_assign()

    def test_pallet_derogation_on_chamber_lets_that_pallet_into_a_bin(self):
        pallet, package = self._pallet("PAL-CHAMBER-1")
        move = self._reserved_move(self.bin_later, package=package)
        self.chamber_later.wms_zone_category_id = self.cat_produce
        with self.assertRaises(ValidationError):
            move._action_assign()
        self._derogation(self.chamber_later, pallet_ref=f"wms.pallet,{pallet.id}")
        move._action_assign()
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")
