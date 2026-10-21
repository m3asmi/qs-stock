# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le stock d'un contact ne change pas de client.

Le portail, la facturation et la ségrégation lisent le partenaire commercial du
propriétaire. Rattacher à un autre client un contact qui détient du stock ou des
palettes ferait passer sa marchandise à ce client : le changement est refusé à
tout utilisateur, le superutilisateur excepté.
"""

from datetime import datetime

from odoo.exceptions import UserError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import TransactionCase


# at_install : la règle de ce module seul, sans les gardes des modules
# installés après lui (comme test_company_move).
@tagged("at_install", "-post_install")
class TestOwnerReparent(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Partner = cls.env["res.partner"]
        cls.client_a = Partner.create({"name": "Client A rattachement"})
        cls.client_b = Partner.create({"name": "Client B rattachement"})
        cls.contact_stock = Partner.create(
            {"name": "Contact au stock", "parent_id": cls.client_a.id}
        )
        cls.contact_pallet = Partner.create(
            {"name": "Contact à la palette", "parent_id": cls.client_a.id}
        )
        cls.contact_empty = Partner.create(
            {"name": "Contact sans stock", "parent_id": cls.client_a.id}
        )
        cls.contact_zero = Partner.create(
            {"name": "Contact au stock soldé", "parent_id": cls.client_a.id}
        )
        cls.colleague = Partner.create(
            {"name": "Collègue du client A", "parent_id": cls.client_a.id}
        )
        category_vals = {"name": "Catégorie rattachement"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_OWNER_REPARENT"
        category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article rattachement",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )
        stock = cls.env.ref("stock.stock_location_stock")
        Quant = cls.env["stock.quant"]
        Quant._update_available_quantity(cls.product, stock, 5, owner_id=cls.contact_stock)
        Quant._update_available_quantity(cls.product, stock, 3, owner_id=cls.contact_zero)
        Quant._update_available_quantity(cls.product, stock, -3, owner_id=cls.contact_zero)
        cls.env["wms.pallet"].create(
            {
                "owner_id": cls.contact_pallet.id,
                "product_id": cls.product.id,
                "sanitary_category_id": category.id,
                "carton_qty": 10,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "reception_datetime": datetime(2026, 10, 1, 8, 0),
            }
        )
        cls.contact_manager = new_test_user(
            cls.env, login="owner_reparent_contacts", groups="base.group_partner_manager"
        )
        cls.stock_manager = new_test_user(
            cls.env, login="owner_reparent_stock", groups="stock.group_stock_manager"
        )

    def _assert_refused(self, user, partner, parent, owner):
        with self.assertRaises(UserError) as caught:
            partner.with_user(user).write({"parent_id": parent.id if parent else False})
        self.assertIn(partner.name, str(caught.exception))
        self.assertIn(owner.name, str(caught.exception))
        self.assertEqual(partner.commercial_partner_id, self.client_a)
        self.assertEqual(self.contact_stock.commercial_partner_id, self.client_a)

    def test_contact_owning_stock_cannot_move_to_another_client(self):
        self._assert_refused(
            self.contact_manager, self.contact_stock, self.client_b, self.contact_stock
        )
        self._assert_refused(
            self.stock_manager, self.contact_stock, self.client_b, self.contact_stock
        )

    def test_contact_owning_a_pallet_cannot_move_to_another_client(self):
        self._assert_refused(
            self.contact_manager, self.contact_pallet, self.client_b, self.contact_pallet
        )
        self._assert_refused(
            self.stock_manager, self.contact_pallet, self.client_b, self.contact_pallet
        )

    def test_contact_owning_stock_cannot_be_detached(self):
        self._assert_refused(self.contact_manager, self.contact_stock, None, self.contact_stock)

    def test_client_whose_contact_owns_stock_cannot_join_another_client(self):
        # Seul le contact au stock détient encore quelque chose sous le client A.
        self.contact_pallet.write({"parent_id": False})
        self._assert_refused(
            self.stock_manager, self.client_a, self.client_b, self.contact_stock
        )

    def test_archived_contact_owning_stock_still_counts(self):
        self.contact_pallet.write({"parent_id": False})
        self.contact_stock.active = False
        self._assert_refused(
            self.contact_manager, self.client_a, self.client_b, self.contact_stock
        )

    def test_contact_without_stock_moves_freely(self):
        for partner in (self.contact_empty, self.contact_zero):
            partner.with_user(self.contact_manager).write({"parent_id": self.client_b.id})
            self.assertEqual(partner.commercial_partner_id, self.client_b)

    def test_move_within_the_same_client_is_accepted(self):
        self.contact_stock.with_user(self.stock_manager).write(
            {"parent_id": self.colleague.id}
        )
        self.assertEqual(self.contact_stock.commercial_partner_id, self.client_a)

    def test_unchanged_commercial_partner_written_with_a_new_parent_is_refused(self):
        """Relecture : écrit avec le nouveau parent, l'ancien partenaire
        commercial ne masque pas le changement de client."""
        with self.assertRaises(UserError):
            self.contact_stock.with_user(self.contact_manager).write(
                {"parent_id": self.client_b.id, "commercial_partner_id": self.client_a.id}
            )
        self.assertEqual(self.contact_stock.commercial_partner_id, self.client_a)

    def test_contact_of_a_gone_pallet_moves_freely(self):
        """Une palette expédiée ou épuisée ne porte plus rien : son contact
        peut changer de client."""
        pallet = self.env["wms.pallet"].search([("owner_id", "=", self.contact_pallet.id)])
        for state in ("shipped", "depleted"):
            with self.subTest(state=state):
                # État posé tel quel : les gardes de sortie sont hors sujet ici.
                self.env.cr.execute(
                    "UPDATE wms_pallet SET state = %s WHERE id = %s", [state, pallet.id]
                )
                pallet.invalidate_recordset(["state"])
                self.contact_pallet.with_user(self.contact_manager).write(
                    {"parent_id": self.client_b.id}
                )
                self.assertEqual(self.contact_pallet.commercial_partner_id, self.client_b)
                self.contact_pallet.write({"parent_id": self.client_a.id})

    def test_superuser_may_correct_the_parent(self):
        self.contact_stock.write({"parent_id": self.client_b.id})
        self.assertEqual(self.contact_stock.commercial_partner_id, self.client_b)
