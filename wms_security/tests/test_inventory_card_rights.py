# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Fiche E.1 du guide client : qui applique un écart et qui supprime un ajustement.

Le blocage des emplacements comptés vient d'OCA ``stock_inventory_lockdown``,
que seul le module client installe : ses promesses se testent dans le dépôt du client.
"""

from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, new_test_user

APPLY_REFUSAL = (
    "Seul un responsable de stock applique un écart d'inventaire : le magasinier "
    "compte, un responsable applique."
)


class TestInventoryCardRights(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(["wms_security"], ["fr_FR"])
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
        vals = {"name": "Article compté", "is_storable": True}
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
        # OCA ne supprime qu'un ajustement en brouillon, pour tout profil.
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
