# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La proposition d'emplacement dans l'écran de scan (écart 3.3-1).

Le classement lui-même est prouvé par les tests de ``wms_location_engine`` ;
ici, le moteur est simulé pour prouver le branchement : quelle palette lui est
confiée, quand, et ce que l'écran en montre.
"""

from unittest.mock import patch

from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestScanSuggestion(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client scan suggestion"})
        category_vals = {"name": "PEC scan suggestion"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_SCAN_SUGGESTION"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        product_vals = {"name": "Article scan suggestion", "is_storable": True}
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            product_vals["wms_zone_category_id"] = cls.category.id
        cls.product = cls.env["product.product"].create(product_vals)
        cls.package = cls.env["stock.package"].create({"name": "PAL-SUGG-1"})
        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": 10,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": cls.package.id,
            }
        )
        cls.bare_package = cls.env["stock.package"].create({"name": "COLIS-NU-1"})
        cls.target = cls.env["stock.location"].create(
            {
                "name": "C1_R01_E1_P01",
                "usage": "internal",
                "location_id": cls.env.ref("stock.stock_location_stock").id,
            }
        )
        cls.engine_class = type(cls.env["wms.location.engine"])
        cls.second, cls.third = cls.env["stock.location"].create(
            [
                {
                    "name": name,
                    "usage": "internal",
                    "location_id": cls.env.ref("stock.stock_location_stock").id,
                }
                for name in ("C1_R01_E1_P02", "C1_R01_E1_P03")
            ]
        )

    def _wizard(self, code, **vals):
        return self.env["wiz.stock.barcodes.read.picking"].new(
            {"picking_type_code": code, **vals}
        )

    def _patched_engine(self):
        suggest = patch.object(
            self.engine_class,
            "suggest_location_with_reason",
            return_value=(self.target, "zone réservée au client"),
        )
        # The screen asks the engine once: no second ``explain``.
        explain = patch.object(
            self.engine_class, "explain", side_effect=AssertionError("explain")
        )
        return suggest, explain

    def _patched_three(self, locations, reason="Classement : premier."):
        """The engine's ranked proposals, and a capacity hint naming each."""
        suggest = patch.object(
            self.engine_class,
            "suggest_location_with_reason",
            return_value=(locations, reason),
        )
        hint = patch.object(
            self.engine_class,
            "wms_capacity_hint",
            autospec=True,
            side_effect=lambda engine, pallet, location: "%s : 2 places libres"
            % location.name,
        )
        return suggest, hint

    def test_three_ranked_suggestions_with_their_capacity(self):
        """CDC v3 §4.2 : les trois meilleurs emplacements, dans l'ordre du
        moteur, chacun avec son indication de capacité ; le premier garde
        son motif. Un seul appel au moteur, pour trois."""
        ranked = self.target | self.second | self.third
        suggest_patch, hint_patch = self._patched_three(ranked)
        with suggest_patch as suggest, hint_patch:
            wizard = self._wizard("incoming", result_package_id=self.package.id)
            self.assertEqual(wizard.wms_suggested_location_id, self.target)
            self.assertEqual(wizard.wms_suggested_location_2_id, self.second)
            self.assertEqual(wizard.wms_suggested_location_3_id, self.third)
            self.assertEqual(
                (
                    wizard.wms_suggested_capacity,
                    wizard.wms_suggested_capacity_2,
                    wizard.wms_suggested_capacity_3,
                ),
                (
                    "C1_R01_E1_P01 : 2 places libres",
                    "C1_R01_E1_P02 : 2 places libres",
                    "C1_R01_E1_P03 : 2 places libres",
                ),
            )
            self.assertEqual(wizard.wms_suggestion_reason, "Classement : premier.")
        suggest.assert_called_once()
        self.assertEqual(suggest.call_args.args[0], self.pallet)
        self.assertEqual(suggest.call_args.kwargs, {"limit": 3})

    def test_the_second_suggestion_retained_sets_the_destination(self):
        """Retenir la deuxième vaut ce que « Utiliser la proposition » fait
        pour la première : la destination, et le scan de cet emplacement."""
        ranked = self.target | self.second | self.third
        suggest_patch, hint_patch = self._patched_three(ranked)
        with suggest_patch, hint_patch:
            wizard = self._wizard("incoming", result_package_id=self.package.id)
            wizard.wms_level_label = "C1-R01-E1"
            wizard.action_wms_use_suggestion_2()
            self.assertEqual(wizard.location_dest_id, self.second)
            self.assertEqual(wizard.wms_scanned_location_dest_id, self.second)
            self.assertFalse(wizard.wms_level_label)
            wizard.action_wms_use_suggestion_3()
            self.assertEqual(wizard.location_dest_id, self.third)
            self.assertEqual(wizard.wms_scanned_location_dest_id, self.third)
            wizard.action_wms_use_suggestion()
            self.assertEqual(wizard.location_dest_id, self.target)
            self.assertEqual(wizard.wms_scanned_location_dest_id, self.target)

    def test_fewer_candidates_show_those_found(self):
        suggest_patch, hint_patch = self._patched_three(self.target | self.second)
        with suggest_patch, hint_patch:
            wizard = self._wizard("incoming", result_package_id=self.package.id)
            self.assertEqual(wizard.wms_suggested_location_id, self.target)
            self.assertEqual(wizard.wms_suggested_location_2_id, self.second)
            self.assertFalse(wizard.wms_suggested_location_3_id)
            self.assertFalse(wizard.wms_suggested_capacity_3)
            # An empty rank's button changes nothing.
            wizard.location_dest_id = self.second
            wizard.action_wms_use_suggestion_3()
            self.assertEqual(wizard.location_dest_id, self.second)

    def test_no_candidate_keeps_the_engine_message(self):
        suggest_patch, hint_patch = self._patched_three(
            self.env["stock.location"], "Aucun emplacement compatible."
        )
        with suggest_patch, hint_patch as hint:
            wizard = self._wizard("incoming", result_package_id=self.package.id)
            self.assertFalse(wizard.wms_suggested_location_id)
            self.assertFalse(wizard.wms_suggested_location_2_id)
            self.assertFalse(wizard.wms_suggested_capacity)
            self.assertEqual(
                wizard.wms_suggestion_reason, "Aucun emplacement compatible."
            )
        hint.assert_not_called()

    def test_fields_reach_the_picking_scan_wizard(self):
        fields = self.env["wiz.stock.barcodes.read.picking"]._fields
        self.assertIn("wms_suggested_location_id", fields)
        self.assertIn("wms_suggestion_reason", fields)

    def test_a_scanned_pallet_gets_a_suggestion_and_its_reason(self):
        suggest_patch, explain_patch = self._patched_engine()
        with suggest_patch as suggest, explain_patch:
            wizard = self._wizard("incoming", result_package_id=self.package.id)
            self.assertEqual(wizard.wms_suggested_location_id, self.target)
            self.assertEqual(wizard.wms_suggestion_reason, "zone réservée au client")
        # Le moteur reçoit la palette du colis scanné, pas un article seul.
        self.assertEqual(suggest.call_args.args[0], self.pallet)

    def test_the_source_package_is_used_when_no_result_package(self):
        suggest_patch, explain_patch = self._patched_engine()
        with suggest_patch, explain_patch:
            wizard = self._wizard("incoming", package_id=self.package.id)
            self.assertEqual(wizard.wms_suggested_location_id, self.target)

    def test_nothing_is_suggested_outside_a_reception(self):
        suggest_patch, explain_patch = self._patched_engine()
        with suggest_patch as suggest, explain_patch:
            wizard = self._wizard("outgoing", package_id=self.package.id)
            self.assertFalse(wizard.wms_suggested_location_id)
            self.assertFalse(wizard.wms_suggested_location_2_id)
            self.assertFalse(wizard.wms_suggested_location_3_id)
            self.assertFalse(wizard.wms_suggested_capacity)
            self.assertFalse(wizard.wms_suggestion_reason)
        suggest.assert_not_called()

    def test_without_a_pallet_the_reason_says_why(self):
        suggest_patch, explain_patch = self._patched_engine()
        with suggest_patch as suggest, explain_patch:
            wizard = self._wizard("incoming", result_package_id=self.bare_package.id)
            self.assertFalse(wizard.wms_suggested_location_id)
            self.assertIn("aucune palette", wizard.wms_suggestion_reason)
        suggest.assert_not_called()

    def test_no_reason_before_a_package_is_scanned(self):
        """Recette client du 28 octobre 2026 : l'écran ouvert sur une réception
        disait « le colis scanné ne correspond à aucune palette » avant tout
        scan."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.warehouse0").in_type_id.id,
                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": self.env.ref("stock.stock_location_stock").id,
            }
        )
        action = picking.action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].browse(action["res_id"])
        suggest_patch, explain_patch = self._patched_engine()
        with suggest_patch as suggest, explain_patch:
            self.assertEqual(screen.picking_type_code, "incoming")
            self.assertFalse(screen.result_package_id or screen.package_id)
            self.assertFalse(screen.wms_suggestion_reason)
            self.assertFalse(screen.wms_suggested_location_id)
            # Un article lu sans colis n'est pas un colis scanné.
            alone = self._wizard("incoming", product_id=self.product.id)
            self.assertFalse(alone.wms_suggestion_reason)
            self.assertFalse(alone.wms_suggested_location_id)
        suggest.assert_not_called()

    def test_the_button_copies_the_suggestion_into_the_destination(self):
        suggest_patch, explain_patch = self._patched_engine()
        with suggest_patch, explain_patch:
            wizard = self._wizard("incoming", result_package_id=self.package.id)
            wizard.action_wms_use_suggestion()
            self.assertEqual(wizard.location_dest_id, self.target)

    def test_fields_and_button_are_rendered_on_the_scan_screen(self):
        arch = self.env["wiz.stock.barcodes.read.picking"].get_view(
            self.env.ref("stock_barcodes.view_stock_barcodes_read_picking_form").id
        )["arch"]
        for name in (
            "wms_suggested_location_id",
            "wms_suggestion_reason",
            "action_wms_use_suggestion",
            "wms_suggested_location_2_id",
            "wms_suggested_location_3_id",
            "wms_suggested_capacity",
            "wms_suggested_capacity_2",
            "wms_suggested_capacity_3",
            "action_wms_use_suggestion_2",
            "action_wms_use_suggestion_3",
        ):
            self.assertIn(name, arch)
        # Une information qui n'interrompt pas l'opérateur : role="status".
        self.assertIn('role="status"', arch)
        # TASK-032 : motif en taille normale, plus "small" — lisible au
        # terminal mobile sans plisser les yeux.
        self.assertNotIn("d-block small", arch)
        # TASK-032 : le bouton devient une vraie cible tactile, pas un
        # lien discret.
        self.assertIn("btn btn-secondary w-100", arch)
        self.assertNotIn("btn-link p-0", arch)
