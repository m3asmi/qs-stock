# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""TASK-055 — wms_valeur_declaree devient un agrégat calculé des palettes.

INV-034 : la valeur déclarée d'une réception est exactement la somme des
``declared_value`` de ses palettes. Les réceptions sans palette liée
conservent leur valeur historique telle quelle (migration conservatrice,
pas de perte de donnée).
"""
import contextlib

from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user

from odoo.addons.wms_reception_valuation.models.stock_picking import (
    StockPicking as ValuationPicking,
)


def _wms_category_vals(env):
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(
        "wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False
    )
    return {"wms_zone_category_id": category.id} if category else {}


class TestDeclaredValueAggregate(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.wms_taux_assurance = 0.17
        cls.owner = cls.env["res.partner"].create({"name": "Client Agrégat"})
        category_vals = {"name": "PEC agrégat"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_AGG"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Produit agrégat",
                "type": "consu",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.picking_type_in = cls.env["stock.picking.type"].search(
            [("warehouse_id", "=", cls.warehouse.id), ("code", "=", "incoming")],
            limit=1,
        )
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")

    def _picking(self, valeur_declaree=None):
        vals = {
            "picking_type_id": self.picking_type_in.id,
            "location_id": self.supplier_location.id,
            "location_dest_id": self.stock_location.id,
        }
        if valeur_declaree is not None:
            vals["wms_valeur_declaree"] = valeur_declaree
        return self.env["stock.picking"].create(vals)

    def _pallet(self, picking, declared_value, weight=0.0, unit_price_kg=0.0):
        vals = {
            "owner_id": self.owner.id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "carton_qty": 1,
            "dimension_id": self.dimension.id,
        }
        if "picking_id" in self.env["wms.pallet"]._fields:
            vals["picking_id"] = picking.id
        if "valuation_mode" in self.env["wms.pallet"]._fields:
            vals["valuation_mode"] = "declared_value"
            vals["declared_value"] = declared_value
        else:
            vals["declared_value"] = declared_value
        return self.env["wms.pallet"].create(vals)

    # ── INV-034 ──────────────────────────────────────────────────────────

    def test_aggregate_equals_sum_of_pallets(self):
        picking = self._picking()
        self._pallet(picking, 850.0)
        self._pallet(picking, 720.0)
        picking.invalidate_recordset()
        self.assertAlmostEqual(picking.wms_valeur_declaree, 1570.0, places=2)

    def test_aggregate_updates_when_pallet_value_changes(self):
        picking = self._picking()
        pallet = self._pallet(picking, 850.0)
        pallet.declared_value = 900.0
        picking.invalidate_recordset()
        self.assertAlmostEqual(picking.wms_valeur_declaree, 900.0, places=2)

    def test_cancelled_pallet_leaves_the_aggregate(self):
        """Une palette annoncée puis annulée n'est jamais entrée : elle ne
        compte ni dans la valeur de la réception ni dans son assurance."""
        picking = self._picking()
        self._pallet(picking, 10000.0)
        gone = self._pallet(picking, 5000.0)
        self.assertAlmostEqual(picking.wms_valeur_declaree, 15000.0, places=2)

        gone._wms_cancel_announced()

        self.assertEqual(gone.state, "cancelled")
        self.assertAlmostEqual(picking.wms_valeur_declaree, 10000.0, places=2)
        self.assertAlmostEqual(picking.wms_montant_assurance, 17.0, places=2)

    def test_pallet_reception_value_is_never_written_by_hand(self):
        """Avec des palettes liées, la valeur de la réception est leur somme :
        une écriture directe (RPC, import) qui s'en écarte est refusée avant
        comme après la validation, au responsable des tarifs aussi. Elle
        ramènerait sinon une réception sous le seuil de la validation finale."""
        picking = self._picking()
        self._pallet(picking, 2000000.0)
        groups = [
            self.env.ref("stock.group_stock_user").id,
            self.env.ref("wms_security.group_tariff_validate").id,
        ]
        for login, group_ids in (
            ("wms_aggregate_operator@example.com", groups[:1]),
            ("wms_aggregate_tariffs@example.com", groups),
        ):
            user = self.env["res.users"].create(
                {"name": login, "login": login, "group_ids": [(6, 0, group_ids)]}
            )
            with self.assertRaises(UserError):
                picking.with_user(user).write({"wms_valeur_declaree": 1.0})
            # Réécrire la somme elle-même ne change rien : permis.
            picking.with_user(user).write({"wms_valeur_declaree": 2000000.0})
        picking.invalidate_recordset()
        self.assertAlmostEqual(picking.wms_valeur_declaree, 2000000.0, places=2)

    def test_value_and_pallet_written_together_are_checked_after(self):
        """Relecture : l'ancienne somme écrite avec une palette relevée dans la
        même écriture laissait la réception à 1, sa palette à 2 000 000."""
        picking = self._picking()
        pallet = self._pallet(picking, 1.0)
        user = self.env["res.users"].create(
            {
                "name": "wms_aggregate_combined@example.com",
                "login": "wms_aggregate_combined@example.com",
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_user").id])],
            }
        )
        with contextlib.suppress(UserError):
            picking.with_user(user).write(
                {
                    "wms_valeur_declaree": 1.0,
                    "wms_pallet_ids": [(1, pallet.id, {"declared_value": 2000000.0})],
                }
            )
        self._assert_value_is_pallet_sum(picking)

    def test_value_and_pallets_given_at_creation_are_checked(self):
        """Relecture : une réception créée avec sa valeur et une palette de
        2 000 000 ne garde pas la valeur de 1 fournie."""
        manager = self.env["res.users"].create(
            {
                "name": "wms_aggregate_create@example.com",
                "login": "wms_aggregate_create@example.com",
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_manager").id])],
            }
        )
        pallet_vals = {
            "owner_id": self.owner.id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "carton_qty": 1,
            "dimension_id": self.dimension.id,
            "declared_value": 2000000.0,
        }
        picking = self.env["stock.picking"]
        with contextlib.suppress(UserError):
            picking = picking.with_user(manager).create(
                {
                    "picking_type_id": self.picking_type_in.id,
                    "location_id": self.supplier_location.id,
                    "location_dest_id": self.stock_location.id,
                    "wms_valeur_declaree": 1.0,
                    "wms_pallet_ids": [(0, 0, pallet_vals)],
                }
            )
        if picking:
            self._assert_value_is_pallet_sum(picking.sudo())

    def test_value_given_as_context_default_is_checked(self):
        """Relecture : une valeur par défaut du contexte suit le même chemin
        qu'une valeur fournie ; elle ne passe pas à côté de la garde."""
        manager = self.env["res.users"].create(
            {
                "name": "wms_aggregate_default@example.com",
                "login": "wms_aggregate_default@example.com",
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_manager").id])],
            }
        )
        picking = self.env["stock.picking"]
        with contextlib.suppress(UserError):
            picking = (
                picking.with_user(manager)
                .with_context(default_wms_valeur_declaree=1.0)
                .create(
                    {
                        "picking_type_id": self.picking_type_in.id,
                        "location_id": self.supplier_location.id,
                        "location_dest_id": self.stock_location.id,
                        "wms_pallet_ids": [
                            (
                                0,
                                0,
                                {
                                    "owner_id": self.owner.id,
                                    "product_id": self.product.id,
                                    "sanitary_category_id": self.category.id,
                                    "carton_qty": 1,
                                    "dimension_id": self.dimension.id,
                                    "declared_value": 2000000.0,
                                },
                            )
                        ],
                    }
                )
            )
        if picking:
            self._assert_value_is_pallet_sum(picking.sudo())

    def test_same_sum_keeps_the_typed_value(self):
        """Relecture : réécrire la somme des palettes ne remplace pas la
        valeur saisie du camion."""
        picking = self._picking(300.0)
        self._pallet(picking, 200.0)
        picking.invalidate_recordset()
        typed = picking.wms_valeur_saisie
        picking.write({"wms_valeur_declaree": 200.0})
        picking.invalidate_recordset()
        self.assertEqual(picking.wms_valeur_saisie, typed)

    def test_same_sum_in_a_mixed_batch_keeps_the_typed_value(self):
        """Relecture : écrite à un lot mêlé, la somme des palettes ne remplace
        pas la valeur saisie de la réception qui l'a déjà."""
        with_pallets = self._picking(300.0)
        self._pallet(with_pallets, 200.0)
        without = self._picking(50.0)
        with_pallets.invalidate_recordset()
        typed = with_pallets.wms_valeur_saisie
        (with_pallets | without).write({"wms_valeur_declaree": 200.0})
        (with_pallets | without).invalidate_recordset()
        self.assertEqual(with_pallets.wms_valeur_saisie, typed)
        self.assertAlmostEqual(without.wms_valeur_declaree, 200.0, places=2)

    def test_pallet_hidden_by_company_rules_still_counts(self):
        """Relecture : une palette d'une autre société, liée à la réception et
        cachée à l'utilisateur, compte quand même dans la garde."""
        company_b = self.env["res.company"].create({"name": "Société B agrégat"})
        picking = self._picking()
        hidden = self._pallet(picking, 2000000.0)
        hidden.sudo().company_id = company_b
        user = self.env["res.users"].create(
            {
                "name": "wms_aggregate_company_a@example.com",
                "login": "wms_aggregate_company_a@example.com",
                "company_id": self.company.id,
                "company_ids": [(6, 0, self.company.ids)],
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_user").id])],
            }
        )
        with self.assertRaises(UserError):
            picking.with_user(user).write({"wms_valeur_declaree": 1.0})

    def _assert_value_is_pallet_sum(self, picking):
        """Refusée ou recalculée, la réception n'est jamais laissée à une
        valeur qui n'est pas la somme de ses palettes."""
        picking.invalidate_recordset()
        self.assertAlmostEqual(
            picking.wms_valeur_declaree,
            sum(picking._wms_valued_pallets().mapped("declared_value")),
            places=2,
        )

    def test_same_sum_is_accepted_on_a_validated_reception(self):
        """Relecture : réécrire la somme de ses palettes sur une réception
        validée ne change rien et reste permis."""
        picking = self._picking()
        self._pallet(picking, 850.0)
        # Validée sans passer par le circuit de validation, hors sujet ici.
        self.env.cr.execute(
            "UPDATE stock_picking SET state = 'done' WHERE id = %s", [picking.id]
        )
        picking.invalidate_recordset(["state"])
        user = self.env["res.users"].create(
            {
                "name": "wms_aggregate_done@example.com",
                "login": "wms_aggregate_done@example.com",
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_user").id])],
            }
        )
        picking.with_user(user).write({"wms_valeur_declaree": 850.0})
        with self.assertRaises(UserError):
            picking.with_user(user).write({"wms_valeur_declaree": 900.0})

    # ── Migration conservatrice : pas de palette ⇒ valeur préservée ───────

    def test_reception_without_pallets_preserves_legacy_value(self):
        """Une réception historique sans palette garde sa valeur saisie."""
        picking = self._picking(valeur_declaree=1234.56)
        self.assertAlmostEqual(picking.wms_valeur_declaree, 1234.56, places=2)
        picking.invalidate_recordset()
        self.assertAlmostEqual(picking.wms_valeur_declaree, 1234.56, places=2)

    # ── TASK-038 : le contrôle à la validation reste actif ─────────────────

    def test_button_validate_still_blocks_zero_declared_value(self):
        picking = self._picking(valeur_declaree=0.0)
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 1.0,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        with self.assertRaises(ValidationError):
            picking.action_confirm()

    # ── Recette MKZ (MKZ/IN/00003) : le refus dit où saisir la valeur ──────

    def _line(self, picking):
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 1.0,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.stock_location.id,
            }
        )

    def test_refusal_with_pallets_sends_to_each_pallet(self):
        """La valeur d'une réception palettisée est leur somme, en lecture
        seule : le refus envoie aux palettes, que le coordinateur modifie
        depuis le bouton « Palettes »."""
        picking = self._picking()
        self._line(picking)
        pallet = self._pallet(picking, 0.0)
        with self.assertRaises(ValidationError) as refusal:
            picking.action_confirm()
        message = str(refusal.exception.args[0])
        self.assertIn("« Palettes »", message)
        self.assertIn("chaque palette", message)
        self.assertNotIn("Valeur & Assurance", message)

        coordinator = new_test_user(
            self.env, "coord.valeur",
            groups="wms_security.group_coordinateur_logistique",
        )
        action = picking.with_user(coordinator).action_view_wms_pallets()
        self.assertEqual(self.env["wms.pallet"].search(action["domain"]), pallet)
        with Form(pallet.with_user(coordinator)) as form:
            form.declared_value = 1500.0
        picking.action_confirm()
        self.assertNotEqual(picking.state, "draft")

    # ── Décision de Rachid du 4 novembre 2026 : chaque palette est valorisée ──

    def test_a_pallet_at_zero_is_refused_beside_a_valued_one(self):
        """1000 + 0 : le total est positif, la palette à zéro est refusée et
        nommée ; 1000 + 500 passe. Le zéro reste permis en brouillon."""
        picking = self._picking()
        self._line(picking)
        self._pallet(picking, 1000.0)
        empty = self._pallet(picking, 0.0)
        picking.invalidate_recordset()
        self.assertAlmostEqual(picking.wms_valeur_declaree, 1000.0, places=2)
        self.assertEqual(picking.state, "draft")
        with self.assertRaises(ValidationError) as refusal:
            picking.action_confirm()
        message = str(refusal.exception.args[0])
        self.assertIn(empty.name, message)
        self.assertIn("« Palettes »", message)
        self.assertEqual(picking.state, "draft")
        empty.declared_value = 500.0
        picking.action_confirm()
        self.assertNotEqual(picking.state, "draft")

    def test_a_pallet_at_zero_is_refused_at_validation(self):
        """Même règle à « Valider » : une palette remise à zéro après la
        confirmation est refusée, avant toute écriture de stock."""
        picking = self._picking()
        self._line(picking)
        self._pallet(picking, 1000.0)
        second = self._pallet(picking, 500.0)
        picking.action_confirm()
        second.declared_value = 0.0
        # La garde de ce module est appelée directement : les modules installés
        # après lui (fiche de contrôle, scan) refusent avant elle une réception
        # que ce test ne contrôle pas.
        with self.assertRaises(UserError) as refusal:
            ValuationPicking.button_validate(picking)
        self.assertIn(second.name, str(refusal.exception.args[0]))
        self.assertNotEqual(picking.state, "done")

    def test_refusal_without_pallets_sends_to_its_tab(self):
        picking = self._picking(valeur_declaree=0.0)
        self._line(picking)
        with self.assertRaises(ValidationError) as refusal:
            picking.action_confirm()
        message = str(refusal.exception.args[0])
        self.assertIn("« Valeur & Assurance »", message)
        self.assertNotIn("« Palettes »", message)
