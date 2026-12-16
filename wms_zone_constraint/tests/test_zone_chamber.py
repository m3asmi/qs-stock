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

    def _reserved_move(self, dest, package=None, owner=None):
        self.env["stock.quant"]._update_available_quantity(
            self.fish, self.stock, 5.0, owner_id=owner
        )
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

    def test_forged_defer_key_does_not_skip_the_line_check(self):
        """La clé de report n'est honorée que portée par la sentinelle du
        module : envoyée par un client (valeur ordinaire), elle ne saute rien."""
        move = self._reserved_move(self.bin_later)
        self.chamber_later.wms_zone_category_id = self.cat_produce
        line = move.move_line_ids.with_context(wms_zone_defer_line_check=True)
        with self.assertRaises(ValidationError) as caught:
            line.write({"location_dest_id": self.bin_later.id})
            line.flush_recordset()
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

    def test_own_category_of_a_bin_that_is_not_a_zone_is_enforced(self):
        """Une position qui porte sa propre catégorie la fait respecter, comme
        la catégorie effective du moteur, même sans ``is_zone``."""
        bin_own = self.env["stock.location"].create(
            {
                "name": "Chamber Compatible - Own category bin",
                "location_id": self.chamber_compatible.id,
                "usage": "internal",
                "wms_zone_category_id": self.cat_produce.id,
            }
        )
        self.assertFalse(bin_own.is_zone)
        with self.assertRaises(ValidationError) as caught:
            self._make_move(bin_own)
        self.assertEqual(str(caught.exception), self._expected_refusal(bin_own))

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

    def _whole_pallet_move(self, package, dest):
        """Un transfert interne de toute la palette : la réservation du
        transfert la garde entière (``result_package_id`` = son colis)."""
        self.env["stock.quant"]._update_available_quantity(
            self.fish, self.stock, 1.0, package_id=package
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.stock.warehouse_id.int_type_id.id,
                "location_id": self.stock.id,
                "location_dest_id": dest.id,
            }
        )
        move = self._make_move(dest)
        move.picking_id = picking
        # Pas de confirmation ici : un transfert interne réserve dès sa
        # confirmation, que ``action_assign`` fait lui-même.
        return picking, move

    def test_new_transfer_of_the_derogated_pallet_into_a_bin_is_done(self):
        _pallet, package = self._pallet_derogation_on_forbidden_chamber()
        picking, move = self._whole_pallet_move(package, self.bin_forbidden)
        picking.action_assign()
        self.assertEqual(move.move_line_ids.package_id, package)
        self.assertEqual(move.move_line_ids.result_package_id, package)
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_another_pallet_of_the_product_is_refused_and_recorded(self):
        self._pallet_derogation_on_forbidden_chamber()
        other, package = self._pallet("PAL-CHAMBER-OTHER")
        picking, _move = self._whole_pallet_move(package, self.bin_forbidden)
        with self.assertRaises(ValidationError) as caught:
            picking.action_assign()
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

    def _assign_pallet_into(self, pallet_category, dest):
        """Une palette entière de catégorie ``pallet_category`` vers ``dest``."""
        pallet, package = self._pallet("PAL-CHAMBER-SANITARY")
        pallet.sanitary_category_id = pallet_category
        picking, move = self._whole_pallet_move(package, dest)
        return pallet, picking, move

    def _expected_pallet_refusal(self, pallet, zone):
        return (
            f"Cannot move product '{self.fish.display_name}' (storage category: "
            f"{pallet.sanitary_category_id.name}) into zone '{zone.display_name}' "
            f"(zone category: {zone.wms_zone_category_id.name}). "
            "These storage categories are incompatible."
        )

    def test_pallet_category_prevails_over_the_product_category(self):
        """La palette porte une catégorie autre que celle de son article : la
        palette décide, comme pour le moteur de proposition."""
        pallet, picking, _move = self._assign_pallet_into(
            self.cat_produce, self.bin_compatible
        )
        with self.assertRaises(ValidationError) as caught:
            picking.action_assign()
        self.assertEqual(
            str(caught.exception),
            self._expected_pallet_refusal(pallet, self.chamber_compatible),
        )
        [refusal] = self._committed_refusals()
        self.assertEqual(refusal["pallet_name"], pallet.display_name)

    def test_pallet_category_applies_when_the_product_has_none(self):
        self.fish.product_tmpl_id.wms_zone_category_id = False
        pallet, picking, _move = self._assign_pallet_into(
            self.cat_produce, self.bin_compatible
        )
        with self.assertRaises(ValidationError) as caught:
            picking.action_assign()
        self.assertEqual(
            str(caught.exception),
            self._expected_pallet_refusal(pallet, self.chamber_compatible),
        )

    def test_compatible_pallet_category_passes(self):
        self.fish.product_tmpl_id.wms_zone_category_id = False
        _pallet, picking, move = self._assign_pallet_into(
            self.cat_fish, self.bin_compatible
        )
        picking.action_assign()
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_pallet_with_a_nested_package_is_checked(self):
        """Les cartons sont dans un colis rangé dans celui de la palette : la
        palette entière entre en chambre, sa catégorie compte."""
        self.fish.product_tmpl_id.wms_zone_category_id = False
        pallet, outer = self._pallet("PAL-CHAMBER-OUTER")
        pallet.sanitary_category_id = self.cat_produce
        inner = self.env["stock.package"].create({"name": "PAL-CHAMBER-INNER"})
        inner.parent_package_id = outer
        self.env["stock.quant"]._update_available_quantity(
            self.fish, self.stock, 1.0, package_id=inner
        )
        quants = self.env["stock.quant"].search([("package_id", "=", inner.id)])
        with self.assertRaises(ValidationError) as caught:
            quants.move_quants(location_dest_id=self.bin_compatible)
        self.assertEqual(
            str(caught.exception),
            self._expected_pallet_refusal(pallet, self.chamber_compatible),
        )

    def test_every_pallet_of_a_nested_chain_is_checked(self):
        """Une palette rangée dans une autre : les deux entrent en chambre,
        l'extérieure incompatible refuse le mouvement même si l'intérieure
        est compatible."""
        self.fish.product_tmpl_id.wms_zone_category_id = False
        outer_pallet, outer = self._pallet("PAL-CHAMBER-OUTER-KO")
        outer_pallet.sanitary_category_id = self.cat_produce
        inner_pallet, inner = self._pallet("PAL-CHAMBER-INNER-OK")
        inner_pallet.sanitary_category_id = self.cat_fish
        inner.parent_package_id = outer
        self.env["stock.quant"]._update_available_quantity(
            self.fish, self.stock, 1.0, package_id=inner
        )
        quants = self.env["stock.quant"].search([("package_id", "=", inner.id)])
        with self.assertRaises(ValidationError) as caught:
            quants.move_quants(location_dest_id=self.bin_compatible)
        self.assertEqual(
            str(caught.exception),
            self._expected_pallet_refusal(outer_pallet, self.chamber_compatible),
        )

    def test_inner_package_leaving_its_pallet_is_judged_alone(self):
        """Seul le colis intérieur part, la palette qui le contenait reste :
        elle n'entre pas en chambre et sa catégorie ne compte pas. Le colis
        part en vrac : sa catégorie est celle de l'article, compatible."""
        pallet, outer = self._pallet("PAL-CHAMBER-STAYS")
        pallet.sanitary_category_id = self.cat_produce
        inner = self.env["stock.package"].create({"name": "PAL-CHAMBER-LEAVES"})
        inner.parent_package_id = outer
        Quant = self.env["stock.quant"]
        Quant._update_available_quantity(self.fish, self.stock, 1.0, package_id=inner)
        Quant._update_available_quantity(self.fish, self.stock, 1.0, package_id=outer)
        leaving = Quant.search([("package_id", "=", inner.id)])
        leaving.move_quants(location_dest_id=self.bin_compatible)
        # Le quant d'origine est remplacé à l'arrivée : le stock se relit
        # par son colis.
        self.assertEqual(inner.location_id, self.bin_compatible)
        self.assertFalse(inner.parent_package_id)
        self.assertEqual(
            Quant.search([("package_id", "=", outer.id)]).location_id, self.stock
        )

    def test_container_assigned_after_the_line_check_is_checked_at_done(self):
        """Le colis de la ligne est rangé après coup dans une palette
        incompatible : la validation la voit, une fois le colis rangé. À la
        réservation, la ligne part en vrac : l'article, compatible, passe."""
        pallet, outer = self._pallet("PAL-CHAMBER-LATE-CONTAINER")
        pallet.sanitary_category_id = self.cat_produce
        inner = self.env["stock.package"].create({"name": "PAL-CHAMBER-LATE-INNER"})
        self.env["stock.quant"]._update_available_quantity(self.fish, self.stock, 1.0)
        move = self._make_move(self.bin_compatible)
        move._action_confirm()
        move._action_assign()
        move.move_line_ids.result_package_id = inner
        inner.package_dest_id = outer
        move.picked = True
        with self.assertRaises(ValidationError) as caught:
            move._action_done()
        self.assertEqual(
            str(caught.exception),
            self._expected_pallet_refusal(pallet, self.chamber_compatible),
        )

    def test_compatible_nested_pallet_passes(self):
        self.fish.product_tmpl_id.wms_zone_category_id = False
        pallet, outer = self._pallet("PAL-CHAMBER-OUTER-OK")
        pallet.sanitary_category_id = self.cat_fish
        inner = self.env["stock.package"].create({"name": "PAL-CHAMBER-INNER-2"})
        inner.parent_package_id = outer
        self.env["stock.quant"]._update_available_quantity(
            self.fish, self.stock, 1.0, package_id=inner
        )
        quants = self.env["stock.quant"].search([("package_id", "=", inner.id)])
        quants.move_quants(location_dest_id=self.bin_compatible)
        self.assertEqual(inner.location_id, self.bin_compatible)
        self.assertEqual(outer.location_id, self.bin_compatible)

    def _repack_line(
        self, receiving_name, source_category=None, receiving_category=None
    ):
        """Une palette réservée vers une alvéole de chambre Fish, versée dans
        une autre palette : la ligne de reconditionnement (Fish → Produce par
        défaut)."""
        moved, source = self._pallet("PAL-CHAMBER-REPACK-SRC")
        moved.sanitary_category_id = source_category or self.cat_fish
        receiving, receiving_package = self._pallet(receiving_name)
        receiving.sanitary_category_id = receiving_category or self.cat_produce
        # Le client de la palette qui reçoit : wms_pallet refuse d'y verser
        # la marchandise d'un autre propriétaire.
        self.env["stock.quant"]._update_available_quantity(
            self.fish, self.stock, 1.0, package_id=source, owner_id=self.owner
        )
        move = self._make_move(self.bin_compatible)
        move._action_confirm()
        move._action_assign()
        self.assertEqual(move.move_line_ids.package_id, source)
        return move, receiving, receiving_package

    def test_repack_into_an_incompatible_receiving_pallet_is_refused(self):
        move, receiving, receiving_package = self._repack_line("PAL-REPACK-KO")
        with self.assertRaises(ValidationError) as caught:
            move.move_line_ids.result_package_id = receiving_package
            move.move_line_ids.flush_recordset()
        self.assertEqual(
            str(caught.exception),
            self._expected_pallet_refusal(receiving, self.chamber_compatible),
        )
        [refusal] = self._committed_refusals()
        self.assertEqual(refusal["pallet_name"], receiving.display_name)

    def test_repack_into_a_derogated_receiving_pallet_is_accepted(self):
        move, receiving, receiving_package = self._repack_line("PAL-REPACK-DEROG")
        self._derogation(
            self.chamber_compatible, pallet_ref=f"wms.pallet,{receiving.id}"
        )
        move.move_line_ids.result_package_id = receiving_package
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_repack_from_an_incompatible_source_into_a_compatible_pallet(self):
        """La palette source n'entre pas dans la chambre : seule compte celle
        qui reçoit la marchandise."""
        move, _receiving, receiving_package = self._repack_line(
            "PAL-REPACK-OK", self.cat_produce, self.cat_fish
        )
        move.move_line_ids.result_package_id = receiving_package
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_unpack_of_an_incompatible_product_from_a_compatible_pallet(self):
        """Déballée, la marchandise arrive en vrac : sa propre catégorie compte,
        pas celle de la palette dont elle sort."""
        pallet, package = self._pallet("PAL-CHAMBER-UNPACK")
        pallet.sanitary_category_id = self.cat_fish
        self.env["stock.quant"]._update_available_quantity(
            self.fish, self.stock, 1.0, package_id=package
        )
        move = self._make_move(self.bin_compatible)
        move._action_confirm()
        move._action_assign()
        line = move.move_line_ids
        self.assertEqual(line.package_id, package)
        self.assertFalse(line.result_package_id)
        # L'article est reclassé Produce après la réservation : l'en-tête ne
        # le revoit pas, la validation de la ligne déballée doit le voir.
        self.fish.product_tmpl_id.wms_zone_category_id = self.cat_produce
        move.picked = True
        with self.assertRaises(ValidationError) as caught:
            move._action_done()
        self.assertEqual(
            str(caught.exception),
            f"Cannot move product '{self.fish.display_name}' (storage category: "
            f"{self.cat_produce.name}) into zone "
            f"'{self.chamber_compatible.display_name}' (zone category: "
            f"{self.cat_fish.name}). These storage categories are incompatible.",
        )

    def test_pallet_derogation_on_chamber_lets_that_pallet_into_a_bin(self):
        pallet, package = self._pallet("PAL-CHAMBER-1")
        move = self._reserved_move(self.bin_later, package=package, owner=self.owner)
        self.chamber_later.wms_zone_category_id = self.cat_produce
        with self.assertRaises(ValidationError):
            move._action_assign()
        self._derogation(self.chamber_later, pallet_ref=f"wms.pallet,{pallet.id}")
        move._action_assign()
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")

    # Recatégorisation d'une chambre qui porte des palettes (décision du
    # 22 octobre 2026) : la catégorie de la palette prime celle de l'article.

    def _stored_pallet(self, name, location, category=None):
        pallet, package = self._pallet(name)
        if category:
            pallet.sanitary_category_id = category
        self.env["stock.quant"]._update_available_quantity(
            self.fish, location, 1.0, package_id=package
        )
        return pallet

    def test_reclassification_over_an_incompatible_pallet_lists_it(self):
        pallet = self._stored_pallet("PAL-RECLASS-1", self.bin_later)
        with self.assertRaises(ValidationError) as caught:
            self.chamber_later.wms_zone_category_id = self.cat_produce
        message = str(caught.exception)
        self.assertIn(self.chamber_later.display_name, message)
        self.assertIn(self.cat_produce.name, message)
        self.assertIn(
            f"pallet {pallet.display_name} ({self.fish.display_name}) "
            f"in {self.bin_later.display_name}",
            message,
        )
        self.chamber_later.invalidate_recordset()
        self.assertFalse(self.chamber_later.wms_zone_category_id)

    def test_pallet_derogation_lets_the_reclassification_through(self):
        pallet = self._stored_pallet("PAL-RECLASS-2", self.bin_later)
        self._derogation(self.chamber_later, pallet_ref=f"wms.pallet,{pallet.id}")
        self.chamber_later.wms_zone_category_id = self.cat_produce
        self.assertEqual(self.chamber_later.wms_zone_category_id, self.cat_produce)

    def test_derogation_of_another_pallet_does_not_cover_it(self):
        pallet = self._stored_pallet("PAL-RECLASS-3", self.bin_later)
        other, _package = self._pallet("PAL-RECLASS-OTHER")
        self._derogation(self.chamber_later, pallet_ref=f"wms.pallet,{other.id}")
        with self.assertRaises(ValidationError) as caught:
            self.chamber_later.wms_zone_category_id = self.cat_produce
        self.assertIn(pallet.display_name, str(caught.exception))
        self.assertNotIn(other.display_name, str(caught.exception))

    def test_pallet_category_decides_the_reclassification(self):
        pallet = self._stored_pallet(
            "PAL-RECLASS-4", self.bin_later, category=self.cat_produce
        )
        with self.assertRaises(ValidationError) as caught:
            self.chamber_later.wms_zone_category_id = self.cat_fish
        self.assertIn(pallet.display_name, str(caught.exception))
        self.chamber_later.wms_zone_category_id = self.cat_produce
        self.assertEqual(self.chamber_later.wms_zone_category_id, self.cat_produce)


@tagged("at_install", "-post_install")
class TestZoneChamberReclassification(ZoneChamberCommon):
    """Décision du 22 octobre 2026 : une chambre ne se recatégorise par-dessus
    du stock incompatible que sous dérogation écrite, avec la règle et les
    dérogations du contrôle des mouvements ; sans elle, le refus liste la
    marchandise incompatible et son emplacement."""

    def _store(self, location, product=None):
        self.env["stock.quant"]._update_available_quantity(
            product or self.fish, location, 1.0
        )

    def _raw_line(self, location, product=None):
        product = product or self.fish
        return f"{product.display_name} (no pallet) in {location.display_name}"

    def test_reclassification_over_incompatible_stock_refused(self):
        self._store(self.bin_later)
        with self.assertRaises(ValidationError) as caught:
            self.chamber_later.wms_zone_category_id = self.cat_produce
        message = str(caught.exception)
        self.assertIn(self.chamber_later.display_name, message)
        self.assertIn(self.cat_produce.name, message)
        self.assertIn(self._raw_line(self.bin_later), message)
        self.chamber_later.invalidate_recordset()
        self.assertFalse(self.chamber_later.wms_zone_category_id)

    def test_stock_on_the_chamber_itself_is_checked(self):
        self._store(self.chamber_compatible)
        with self.assertRaises(ValidationError) as caught:
            self.chamber_compatible.write(
                {"wms_zone_category_id": self.cat_produce.id}
            )
        self.assertIn(self._raw_line(self.chamber_compatible), str(caught.exception))

    def test_product_derogation_lets_the_reclassification_through(self):
        self._store(self.bin_later)
        self._derogation(self.chamber_later, product_id=self.fish.id)
        self.chamber_later.wms_zone_category_id = self.cat_produce
        self.assertEqual(self.chamber_later.wms_zone_category_id, self.cat_produce)

    def test_draft_derogation_does_not_count(self):
        self._store(self.bin_later)
        requester = new_test_user(
            self.env,
            login="wms_chamber_request",
            groups="stock.group_stock_user,wms_security.group_derogation_request",
        )
        draft = self.env(user=requester)["wms.zone.derogation"].create(
            {
                "product_id": self.fish.id,
                "location_id": self.chamber_later.id,
                "justification": "Pending request.",
            }
        )
        self.assertEqual(draft.state, "draft")
        with self.assertRaises(ValidationError):
            self.chamber_later.wms_zone_category_id = self.cat_produce

    def test_compatible_category_accepted(self):
        self._store(self.bin_later)
        self.chamber_later.wms_zone_category_id = self.cat_fish
        self.assertEqual(self.chamber_later.wms_zone_category_id, self.cat_fish)

    def test_empty_chamber_accepted(self):
        self.chamber_compatible.wms_zone_category_id = self.cat_produce
        self.assertEqual(
            self.chamber_compatible.wms_zone_category_id, self.cat_produce
        )

    def test_category_removed_accepted(self):
        self._store(self.bin_forbidden)
        self.chamber_forbidden.wms_zone_category_id = False
        self.assertFalse(self.chamber_forbidden.wms_zone_category_id)

    def test_archived_category_counts_as_none(self):
        archived = create_zone_category(
            self.env, "Archived (chamber)", "TEST_CH_ARCHIVED", self.cat_fish
        )
        archived.active = False
        self._store(self.bin_later)
        self.chamber_later.wms_zone_category_id = archived
        self.assertEqual(self.chamber_later.wms_zone_category_id, archived)

    def test_other_fields_unchanged(self):
        self._store(self.bin_forbidden)
        self.chamber_forbidden.name = "Chamber Forbidden (renamed)"
        self.assertEqual(self.chamber_forbidden.name, "Chamber Forbidden (renamed)")

    def test_storable_goods_without_category_follow_the_move_rule(self):
        """Même règle que le mouvement : une marchandise stockée sans catégorie
        active n'entre pas dans une zone catégorisée."""
        bare = self.env["product.product"].create(
            {"name": "Bare (chamber)", "is_storable": True}
        )
        self._store(self.bin_later, product=bare)
        with self.assertRaises(ValidationError) as caught:
            self.chamber_later.wms_zone_category_id = self.cat_fish
        self.assertIn(self._raw_line(self.bin_later, bare), str(caught.exception))
