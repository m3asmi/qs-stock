# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Fiche E.1 du guide MKZ : ce que promet le blocage d'un emplacement compté.

Les règles viennent d'OCA ``stock_inventory_lockdown`` et de ce module ; ces
tests vérifient les promesses de la fiche, avec ses messages en français.
"""

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user

LOCATION_REFUSAL = "Un inventaire est en cours à cet emplacement"
MOVE_REFUSAL = (
    r"Ajustement d'inventaire en cours sur le ou les emplacements suivants :"
    r"(.|\n)*Aucun mouvement de produit vers ou depuis ces emplacements n'est "
    r"autorisé tant que l'ajustement n'est pas terminé\."
)
APPLY_REFUSAL = (
    "Seul un responsable de stock applique un écart d'inventaire : le magasinier "
    "compte, un responsable applique."
)


class TestInventoryLockdownCard(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["stock_inventory_lockdown", "wms_security"], ["fr_FR"]
        )
        cls.env = cls.env(context=dict(cls.env.context, lang="fr_FR"))
        cls.storekeeper = new_test_user(
            cls.env,
            login="magasinier_blocage",
            groups="stock.group_stock_user,wms_security.group_cariste",
        )
        cls.manager = new_test_user(
            cls.env,
            login="responsable_blocage",
            groups="stock.group_stock_user,wms_security.group_responsable_logistique",
        )
        vals = {"name": "Article bloqué", "is_storable": True}
        # `wms_onssa_ma`, quand il est installé, exige la catégorie sanitaire de
        # toute marchandise stockable.
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            category = cls.env["wms.zone.category"].search([], limit=1)
            if not category:
                category = cls.env["wms.zone.category"].create(
                    {"name": "Catégorie Blocage Test", "code": "BLOCAGE_TEST"}
                )
            vals["wms_zone_category_id"] = category.id
        cls.product = cls.env["product.product"].create(vals)
        cls.location = cls.env["stock.location"].create(
            {
                "name": "Position comptée",
                "usage": "internal",
                "location_id": cls.env.ref("stock.stock_location_stock").id,
            }
        )
        cls.env["stock.quant"]._update_available_quantity(
            cls.product, cls.location, 10
        )
        cls.adjustment = cls.env["stock.inventory"].create(
            {
                "name": "Inventaire bloquant",
                "location_ids": [fields.Command.set(cls.location.ids)],
                "product_selection": "manual",
                "product_ids": [fields.Command.set(cls.product.ids)],
            }
        )
        cls.adjustment.action_state_to_in_progress()

    def _move_out(self):
        return self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 4,
                "location_id": self.location.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
            }
        )

    def test_a_sublocation_cannot_be_created_but_the_location_can_be_renamed(self):
        self.assertEqual(self.adjustment.state, "in_progress")
        with self.assertRaisesRegex(ValidationError, LOCATION_REFUSAL):
            self.env["stock.location"].create(
                {
                    "name": "Sous-position",
                    "usage": "internal",
                    "location_id": self.location.id,
                }
            )
        self.location.name = "Position comptée renommée"
        self.env.flush_all()
        self.assertEqual(self.location.name, "Position comptée renommée")

    def test_a_transfer_is_prepared_and_reserved_but_not_validated(self):
        move = self._move_out()
        # Préparer et réserver restent permis pendant le comptage.
        move._action_confirm()
        move._action_assign()
        self.env.flush_all()
        self.assertEqual(move.state, "assigned")
        self.assertEqual(move.move_line_ids.location_id, self.location)
        move.picked = True
        with self.assertRaisesRegex(ValidationError, MOVE_REFUSAL):
            move._action_done()

    def test_a_storekeeper_count_is_refused_at_application_in_french(self):
        quant = (
            self.env["stock.quant"]
            .search(
                [
                    ("product_id", "=", self.product.id),
                    ("location_id", "=", self.location.id),
                ]
            )
            .with_user(self.storekeeper)
            .with_context(inventory_mode=True)
        )
        quant.inventory_quantity = 7
        with self.assertRaisesRegex(UserError, APPLY_REFUSAL):
            quant.action_apply_inventory()
        self.assertEqual(quant.inventory_quantity, 7)

    def test_only_a_manager_deletes_an_adjustment(self):
        draft = (
            self.env["stock.inventory"]
            .with_user(self.storekeeper)
            .create({"name": "Brouillon à supprimer"})
        )
        with self.assertRaises(AccessError):
            draft.unlink()
        self.assertTrue(draft.exists())
        draft.with_user(self.manager).unlink()
        self.assertFalse(draft.exists())
