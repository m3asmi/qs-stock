# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La réception d'une palette ne change que par le serveur.

``wms.pallet.picking_id`` dit quelles palettes une réception attend : la fiche
de contrôle d'un reliquat les liste, le contrôle des manques s'y fie, et la
facturation en tire la valeur déclarée. Un magasinier qui la vide ou la change
par RPC retire une palette annoncée de tout cela. Le lien ne change donc que par
le code serveur (``_wms_link_reception``), le superutilisateur ou un responsable
du stock ; réécrire la même réception reste permis.
"""
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged

from ..models.wms_pallet import RECEPTION_LINK_GUARD_KEY


@tagged("at_install", "-post_install")
class TestReceptionLinkGuard(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client garde lien"})
        category_vals = {"name": "PEC garde lien"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_LINK_GUARD"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Produit garde lien",
                "type": "consu",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        picking_type_in = cls.env["stock.picking.type"].search(
            [("warehouse_id", "=", warehouse.id), ("code", "=", "incoming")],
            limit=1,
        )
        cls.picking, cls.other_picking = cls.env["stock.picking"].create(
            [
                {
                    "picking_type_id": picking_type_in.id,
                    "location_id": cls.env.ref("stock.stock_location_suppliers").id,
                    "location_dest_id": cls.env.ref("stock.stock_location_stock").id,
                    "wms_valeur_declaree": 0.0,
                }
                for _i in range(2)
            ]
        )
        cls.pallets = cls.env["wms.pallet"].create(
            [
                {
                    "owner_id": cls.owner.id,
                    "product_id": cls.product.id,
                    "sanitary_category_id": cls.category.id,
                    "carton_qty": 1,
                    "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "picking_id": picking.id,
                }
                for picking in (cls.picking, cls.picking, cls.env["stock.picking"])
            ]
        )
        cls.linked = cls.pallets[:2]
        cls.free = cls.pallets[2]
        cls.operator = cls._user("wms_link_guard_operator", "stock.group_stock_user")
        cls.manager = cls._user("wms_link_guard_manager", "stock.group_stock_manager")

    @classmethod
    def _user(cls, login, group):
        return cls.env["res.users"].create(
            {
                "name": login,
                "login": login,
                "group_ids": [(6, 0, cls.env.ref(group).ids)],
            }
        )

    def test_operator_cannot_clear_the_reception(self):
        with self.assertRaises(AccessError):
            self.linked[0].with_user(self.operator).write({"picking_id": False})
        self.assertEqual(self.linked[0].picking_id, self.picking)

    def test_operator_cannot_move_a_pallet_to_another_reception(self):
        with self.assertRaises(AccessError):
            self.linked.with_user(self.operator).write(
                {"picking_id": self.other_picking.id}
            )
        with self.assertRaises(AccessError):
            self.free.with_user(self.operator).write({"picking_id": self.picking.id})
        self.assertEqual(self.linked.picking_id, self.picking)
        self.assertFalse(self.free.picking_id)

    def test_one_changed_pallet_refuses_the_whole_write(self):
        with self.assertRaises(AccessError):
            self.pallets.with_user(self.operator).write({"picking_id": self.picking.id})
        self.assertFalse(self.free.picking_id)

    def test_operator_may_rewrite_the_same_reception(self):
        self.linked.with_user(self.operator).write(
            {"picking_id": self.picking.id, "carton_qty": 2}
        )
        self.free.with_user(self.operator).write({"picking_id": False})
        self.assertEqual(self.linked.picking_id, self.picking)
        self.assertEqual(set(self.linked.mapped("carton_qty")), {2})

    def test_forged_context_does_not_open_the_guard(self):
        for forged in (True, "1", "RECEPTION_LINK_GUARD"):
            with self.assertRaises(AccessError):
                self.linked[0].with_user(self.operator).with_context(
                    **{RECEPTION_LINK_GUARD_KEY: forged}
                ).write({"picking_id": False})
        self.assertEqual(self.linked[0].picking_id, self.picking)

    def test_manager_may_change_the_reception(self):
        self.linked[0].with_user(self.manager).write({"picking_id": False})
        self.free.with_user(self.manager).write({"picking_id": self.other_picking.id})
        self.assertFalse(self.linked[0].picking_id)
        self.assertEqual(self.free.picking_id, self.other_picking)

    def test_superuser_may_change_the_reception(self):
        self.linked[0].write({"picking_id": self.other_picking.id})
        self.assertEqual(self.linked[0].picking_id, self.other_picking)

    def _pallet_vals(self, **overrides):
        return dict(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "carton_qty": 1,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
            },
            **overrides,
        )

    def _pallet_count(self):
        return self.env["wms.pallet"].search_count([])

    def test_operator_cannot_create_a_pallet_on_a_reception(self):
        before = self._pallet_count()
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].with_user(self.operator).create(
                self._pallet_vals(picking_id=self.picking.id)
            )
        self.assertEqual(self._pallet_count(), before)

    def test_operator_cannot_create_on_a_reception_by_context_default(self):
        """Le bouton « Palettes » de la réception, ou un appel RPC, passe
        ``default_picking_id`` : la valeur par défaut est une création liée."""
        before = self._pallet_count()
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].with_user(self.operator).with_context(
                default_picking_id=self.picking.id
            ).create(self._pallet_vals())
        self.assertEqual(self._pallet_count(), before)

    def test_operator_creates_a_free_pallet_the_server_links(self):
        """Palette saisie à la main, puis rattachée par le serveur (fiche de
        contrôle d'un arrivage non annoncé)."""
        pallet = self.env["wms.pallet"].with_user(self.operator).create(
            self._pallet_vals()
        )
        self.assertFalse(pallet.picking_id)
        pallet._wms_link_reception(self.picking.with_user(self.operator))
        self.assertEqual(pallet.picking_id, self.picking)

    def test_manager_may_create_a_pallet_on_a_reception(self):
        Pallet = self.env["wms.pallet"].with_user(self.manager)
        direct = Pallet.create(self._pallet_vals(picking_id=self.picking.id))
        by_default = Pallet.with_context(
            default_picking_id=self.other_picking.id
        ).create(self._pallet_vals())
        self.assertEqual(direct.picking_id, self.picking)
        self.assertEqual(by_default.picking_id, self.other_picking)

    def test_server_code_links_for_an_operator(self):
        """Matérialisation, confirmation d'un listing, reliquat : le serveur
        rattache les palettes au nom de l'opérateur qui valide."""
        operator_pallets = self.pallets.with_user(self.operator)
        operator_pallets._wms_link_reception(self.other_picking.with_user(self.operator))
        self.assertEqual(self.pallets.picking_id, self.other_picking)
        self.assertNotIn(
            RECEPTION_LINK_GUARD_KEY,
            operator_pallets.env.context,
            "la capacité ne survit pas à l'écriture",
        )
        with self.assertRaises(AccessError):
            operator_pallets.write({"picking_id": self.picking.id})

    # Supprimer une réception vide le lien de ses palettes par la clé étrangère
    # (ON DELETE SET NULL), hors de la garde d'écriture : la suppression d'une
    # réception qui porte des palettes suit donc la même règle que le lien.
    def test_operator_cannot_delete_a_reception_with_pallets(self):
        # Guide A.2 : le refus dit qui peut supprimer.
        with self.assertRaisesRegex(
            AccessError,
            "Only a stock manager can delete a reception that carries pallets.",
        ):
            self.picking.with_user(self.operator).unlink()
        self.assertTrue(self.picking.exists())
        self.assertEqual(self.linked.picking_id, self.picking)

    def test_operator_may_delete_a_reception_without_pallets(self):
        self.other_picking.with_user(self.operator).unlink()
        self.assertFalse(self.other_picking.exists())
        self.assertEqual(self.linked.picking_id, self.picking)

    def test_manager_may_delete_a_reception_with_pallets(self):
        self.picking.with_user(self.manager).unlink()
        self.assertFalse(self.picking.exists())
        self.assertFalse(self.linked.exists().picking_id)
        self.assertEqual(len(self.linked.exists()), 2)
