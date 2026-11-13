# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une réception sans listing reçoit chaque palette dans son colis.

Arrivage non annoncé : les palettes sont créées à la main et la fiche de
contrôle fait foi. Que la réception soit née vide (ses lignes de stock naissent
de la fiche) ou que l'opérateur y ait tapé ses lignes (elles sont refaites
palette par palette), chaque palette contrôlée y reçoit, comme sur une
réception annoncée, son propre colis nommé d'après elle : elle prend ainsi son
emplacement et peut être étiquetée.
"""

from datetime import date, datetime

from freezegun import freeze_time

from odoo import Command
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestUnannouncedReception(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.in_type = cls.env.ref("stock.warehouse0").in_type_id
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "Unannounced Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Unannounced Category", "code": "UNANNOUNCED_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Unannounced Product",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.chamber = cls.env["stock.location"].create(
            {
                "name": "Unannounced Chamber",
                "location_id": cls.stock_location.id,
                "usage": "internal",
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")

    def _reception(self, typed=0.0, value=200.0, pallet_value=100.0):
        """Réception sans listing et sa fiche : deux palettes saisies à la main.

        Sans ``typed``, la réception naît vide. Avec, l'opérateur y a tapé sa
        demande et une ligne de cette quantité vers la destination, sans lot
        ni colis. La première palette est contrôlée avec un emplacement validé,
        la seconde sans : elle va à la destination de la réception.
        """
        vals = {
            "picking_type_id": self.in_type.id,
            "location_id": self.supplier.id,
            "location_dest_id": self.stock_location.id,
            "owner_id": self.owner.id,
        }
        if "wms_valeur_declaree" in self.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = value
        if typed:
            vals["move_ids"] = [
                Command.create(
                    {
                        "product_id": self.product.id,
                        "product_uom_qty": typed,
                        "uom_id": self.product.uom_id.id,
                        "location_id": self.supplier.id,
                        "location_dest_id": self.stock_location.id,
                    }
                )
            ]
        picking = self.env["stock.picking"].create(vals)
        if typed:
            picking.action_confirm()
            picking.move_ids._set_quantity_done(typed)
        lines = self._count(
            picking,
            ((10, self.chamber), (6, self.env["stock.location"])),
            pallet_value,
        )
        # Décision du 12 novembre 2026 : le colis naît avec la ligne de
        # contrôle, vide jusqu'à la validation.
        self.assertEqual(len(lines.pallet_id.package_id), 2, "un colis par ligne")
        self.assertFalse(lines.pallet_id.package_id.quant_ids, "rien n'est reçu")
        return picking, lines

    def _count(self, picking, counted, pallet_value=100.0):
        """Fiche de contrôle : une palette par (cartons, emplacement validé)."""
        control = self.env["wms.reception.control"].create(
            {"picking_id": picking.id, "owner_id": self.owner.id}
        )
        lines = self.env["wms.reception.control.line"]
        for index, (cartons, location) in enumerate(counted, start=1):
            pallet = self.env["wms.pallet"].create(
                {
                    "owner_id": self.owner.id,
                    "product_id": self.product.id,
                    "sanitary_category_id": self.category.id,
                    "dimension_id": self.dimension.id,
                    "carton_qty": cartons,
                    "declared_value": pallet_value,
                }
            )
            lot = self.env["stock.lot"].create(
                {"name": "%s-%s" % (picking.name, index), "product_id": self.product.id}
            )
            lines |= lines.create(
                {
                    "control_id": control.id,
                    "pallet_id": pallet.id,
                    "product_id": self.product.id,
                    "quantity": cartons,
                    "uom_id": self.product.uom_id.id,
                    "carton_qty": cartons,
                    "lot_id": lot.id,
                    "expiry_date": date(2027, 12, 31),
                    "validated_location_id": location.id,
                }
            )
        return lines

    def _approve_tiers(self, picking):
        """Le circuit d'approbation est joué, pas neutralisé."""
        reviewers = []
        for level, tier_group, stock_group in (
            ("n2", "group_n2_chef_entrepot", "stock.group_stock_user"),
            ("n3", "group_n3_resp_logistique", "stock.group_stock_manager"),
        ):
            login = "unannounced_reviewer_%s" % level
            reviewer = self.env["res.users"].search([("login", "=", login)])
            if not reviewer:
                groups = self.env.ref(stock_group) | self.env.ref(
                    "wms_picking_workflow.%s" % tier_group
                )
                reviewer = self.env["res.users"].create(
                    {
                        "name": "Unannounced reviewer %s" % level,
                        "login": login,
                        "group_ids": [(6, 0, groups.ids)],
                    }
                )
            reviewers.append(reviewer)
        picking.with_user(reviewers[0]).request_validation()
        for reviewer in reviewers:
            picking.with_user(reviewer).validate_tier()
        picking.invalidate_recordset(["validation_status", "validated"])
        self.assertEqual(picking.validation_status, "validated")

    def _assert_packed(self, picking, lines):
        """Une ligne de stock par palette, dans son colis nommé d'après elle."""
        self.assertEqual(len(lines.pallet_id.package_id), 2, "un colis par palette")
        for line in lines:
            package = line.pallet_id.package_id
            self.assertEqual(package.name, line.pallet_id.name)
            received = picking.move_line_ids.filtered(
                lambda move_line, package=package: (
                    move_line.result_package_id == package
                )
            )
            self.assertEqual(sum(received.mapped("quantity")), line.carton_qty)
            self.assertEqual(received.lot_id, line.lot_id)
            self.assertEqual(
                received.location_dest_id,
                line.validated_location_id or picking.location_dest_id,
            )

    def _assert_stored(self, picking, lines):
        """Chaque palette est rangée dans son colis, là où la fiche l'a placée."""
        self.assertEqual(picking.state, "done")
        checked, unplaced = lines
        self.assertEqual(checked.pallet_id.location_id, self.chamber)
        self.assertEqual(
            unplaced.pallet_id.location_id,
            self.stock_location,
            "sans emplacement validé : la destination de la réception",
        )
        for line in lines:
            pallet = line.pallet_id
            self.assertEqual(pallet.package_id.name, pallet.name)
            quant = pallet.package_id.quant_ids
            self.assertEqual(
                quant.quantity, line.carton_qty, "la quantité reçue est celle comptée"
            )
            self.assertEqual(quant.lot_id, line.lot_id)
            self.assertEqual(quant.owner_id, self.owner)
            self.assertEqual(pallet.state, "stored", "la palette reçue est rangée")

    def _assert_received_once(self, picking, lines):
        """Valider en deux temps ne double ni ligne, ni colis, ni stock."""
        pallets = lines.pallet_id
        self.assertEqual(len(picking.move_line_ids), 2, "une ligne par palette")
        self.assertEqual(picking.move_line_ids.result_package_id, pallets.package_id)
        self.assertEqual(
            self.env["stock.package"].search_count(
                [("name", "in", pallets.mapped("name"))]
            ),
            2,
            "un seul colis par palette",
        )
        stock = self.env["stock.quant"].search(
            [
                ("product_id", "=", self.product.id),
                ("location_id.usage", "=", "internal"),
            ]
        )
        self.assertEqual(sum(stock.mapped("quantity")), 16, "seul le compté entre")

    def _validate_counted_short(self):
        """Réception tapée pour trois palettes (22), dont deux comptées (16).

        La troisième palette, saisie sur la réception, n'est pas sur la fiche.
        Comptée court, la réception tapée garde l'assistant de reliquat d'Odoo.
        """
        picking, lines = self._reception(typed=22.0)
        if not picking._has_reception_tier_process():
            self.skipTest("Validating a reception requires the tier workflow")
        missing = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": self.dimension.id,
                "carton_qty": 6,
                "declared_value": 100.0,
                "picking_id": picking.id,
            }
        )
        return picking, lines, missing, self._validate_short(picking)

    def _validate_short(self, picking):
        """Valider une réception comptée court : l'assistant de reliquat s'ouvre."""
        self._approve_tiers(picking)
        action = picking.button_validate()
        self.assertIsInstance(action, dict, "le manque ouvre l'assistant")
        self.assertEqual(action["res_model"], "stock.backorder.confirmation")
        return Form.from_action(self.env, action).save()

    def test_operator_validation_links_the_pallets(self):
        """Un magasinier valide : le serveur rattache les palettes contrôlées à
        la réception et la palette manquante au reliquat, bien que lui-même ne
        puisse pas changer la réception d'une palette."""
        if "picking_id" not in self.env["wms.pallet"]._fields:
            self.skipTest("wms_reception_valuation n'est pas installé")
        picking, lines = self._reception(typed=22.0)
        if not picking._has_reception_tier_process():
            self.skipTest("Validating a reception requires the tier workflow")
        missing = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": self.dimension.id,
                "carton_qty": 6,
                "declared_value": 100.0,
                "picking_id": picking.id,
            }
        )
        self.assertFalse(lines.pallet_id.picking_id, "palettes saisies sans réception")
        self._approve_tiers(picking)
        operator = self.env["res.users"].search(
            [("login", "=", "unannounced_reviewer_n2")]
        )
        self.assertFalse(operator.has_group("stock.group_stock_manager"))
        action = picking.with_user(operator).button_validate()
        Form.from_action(self.env(user=operator), action).save().process()
        self.assertEqual(lines.pallet_id.picking_id, picking)
        self.assertTrue(picking.backorder_ids)
        self.assertEqual(missing.picking_id, picking.backorder_ids)

    def _short_without_pallet(self, pallet_value=100.0):
        """Tapée pour 22 cartons et 300 ; 10 + 6 comptés ; 6 manquent, sans palette."""
        picking, _lines = self._reception(
            typed=22.0, value=300.0, pallet_value=pallet_value
        )
        if not picking._has_reception_tier_process():
            self.skipTest("Validating a reception requires the tier workflow")
        return picking, self._validate_short(picking)

    def test_each_controlled_pallet_gets_its_own_package(self):
        picking, lines = self._reception()
        self.assertFalse(picking.move_ids, "la réception non annoncée naît vide")
        picking._materialize_reception_control_moves()
        self._assert_packed(picking, lines)

    def test_validated_pallets_are_stored_at_their_location(self):
        picking, lines = self._reception()
        if not picking._has_reception_tier_process():
            self.skipTest("Validating a reception requires the tier workflow")
        self._approve_tiers(picking)
        picking.button_validate()
        self._assert_stored(picking, lines)

    def test_typed_lines_are_rebuilt_pallet_by_pallet(self):
        picking, lines = self._reception(typed=16.0)
        typed = picking.move_line_ids
        self.assertEqual(len(typed), 1)
        picking._materialize_reception_control_moves()
        self.assertFalse(typed.exists(), "la ligne tapée cède la place aux palettes")
        self._assert_packed(picking, lines)

    def test_typed_reception_is_aligned_on_its_control(self):
        picking, lines = self._reception(typed=16.0)
        if not picking._has_reception_tier_process():
            self.skipTest("Validating a reception requires the tier workflow")
        self._approve_tiers(picking)
        self.assertIs(
            picking.button_validate(), True, "tout est arrivé : aucun reliquat proposé"
        )
        self._assert_stored(picking, lines)

    def test_typed_reception_dates_its_pallets_at_validation(self):
        """Sans listing aussi, une palette se facture depuis son arrivée
        (décision du 9 octobre 2026) : saisie le 1er, reçue le 4, elle est
        datée de la validation de sa réception."""
        with freeze_time("2026-09-01 10:00:00"):
            picking, lines = self._reception(typed=16.0)
        if not picking._has_reception_tier_process():
            self.skipTest("Validating a reception requires the tier workflow")
        with freeze_time("2026-09-04 16:45:00"):
            self._approve_tiers(picking)
            picking.button_validate()
        self._assert_stored(picking, lines)
        self.assertEqual(picking.date_done, datetime(2026, 9, 4, 16, 45))
        self.assertEqual(
            set(lines.pallet_id.mapped("reception_datetime")), {picking.date_done}
        )

    def test_counted_short_with_backorder(self):
        picking, lines, missing, wizard = self._validate_counted_short()
        wizard.process()
        self._assert_stored(picking, lines)
        self._assert_received_once(picking, lines)
        backorder = picking.backorder_ids
        self.assertEqual(
            backorder.move_ids.product_uom_qty, 6.0, "le reliquat porte le manque"
        )
        self.assertEqual(missing.picking_id, backorder, "la palette manquante suit")
        self.assertFalse(missing.package_id, "elle n'est pas reçue")
        self.assertEqual(
            backorder.wms_valeur_declaree, 100.0, "le reliquat vaut sa palette"
        )

    def test_counted_short_without_backorder(self):
        picking, lines, missing, wizard = self._validate_counted_short()
        wizard.process_cancel_backorder()
        self._assert_stored(picking, lines)
        self._assert_received_once(picking, lines)
        self.assertFalse(picking.backorder_ids, "le manque n'est plus attendu")
        self.assertFalse(missing.package_id, "la palette manquante n'est pas reçue")

    def test_backorder_without_pallet_is_worth_the_rest_of_the_typed_value(self):
        picking, wizard = self._short_without_pallet()
        wizard.process()
        backorder = picking.backorder_ids
        self.assertEqual(picking.wms_valeur_declaree, 200.0, "ses palettes reçues")
        self.assertEqual(backorder.wms_valeur_declaree, 100.0, "300 tapés - 200 reçus")
        self.assertEqual(backorder.wms_valeur_saisie, 100.0)

    def test_backorder_takes_the_missing_share_once_pallets_reach_the_value(self):
        picking, wizard = self._short_without_pallet(pallet_value=160.0)
        wizard.process()
        self.assertEqual(picking.wms_valeur_declaree, 320.0)
        self.assertEqual(
            picking.backorder_ids.wms_valeur_declaree, 81.82, "300 × 6 / 22"
        )

    def test_corrected_backorder_value_feeds_the_next_short_count(self):
        picking, wizard = self._short_without_pallet()
        wizard.process()
        backorder = picking.backorder_ids
        backorder.wms_valeur_declaree = 150.0
        self.assertEqual(backorder.wms_valeur_saisie, 150.0, "la correction est gardée")
        self._count(backorder, ((4, self.env["stock.location"]),))
        self._validate_short(backorder).process()
        self.assertEqual(backorder.wms_valeur_declaree, 100.0, "sa palette reçue")
        self.assertEqual(
            backorder.backorder_ids.wms_valeur_declaree,
            50.0,
            "le reste de la valeur corrigée",
        )

    def test_short_count_without_backorder_is_worth_its_pallets(self):
        picking, wizard = self._short_without_pallet()
        wizard.process_cancel_backorder()
        self.assertFalse(picking.backorder_ids)
        self.assertEqual(picking.wms_valeur_declaree, 200.0)
