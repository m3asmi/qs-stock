# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les gardes du stock fait ne valent que pour une société logistique 3PL.

Une base peut porter des sociétés d'autres métiers : une société dont
``res.company.wms_3pl`` n'est pas coché corrige son stock fait, applique son
inventaire et supprime ses lots comme avec Odoo seul. La société principale de
la base de test, cochée par l'installation, garde les gardes.
"""

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, new_test_user

MESSAGE = "Only a stock manager"


def _product_vals(env, name, **vals):
    vals = {"name": name, "is_storable": True, **vals}
    # `wms_onssa_ma`, quand il est installé, exige la catégorie sanitaire de
    # toute marchandise stockable.
    if "wms_zone_category_id" in env["product.product"]._fields:
        category = env["wms.zone.category"].search([], limit=1)
        if not category:
            category = env["wms.zone.category"].create(
                {"name": "Catégorie Société Test", "code": "SOCIETE_TEST"}
            )
        vals["wms_zone_category_id"] = category.id
    return vals


class TestCompanyScope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_3pl = cls.env.company
        # Odoo crée l'entrepôt, ses emplacements et ses types d'opération à la
        # création de la société.
        cls.company_other = cls.env["res.company"].create({"name": "Société hors 3PL"})
        cls.storekeeper = new_test_user(
            cls.env,
            login="magasinier_societes",
            groups="stock.group_stock_user",
            company_id=cls.company_3pl.id,
            company_ids=[Command.set((cls.company_3pl | cls.company_other).ids)],
        )
        cls.product = cls.env["product.product"].create(
            _product_vals(cls.env, "Article sociétés")
        )
        cls.lot_product = cls.env["product.product"].create(
            _product_vals(cls.env, "Article lots sociétés", tracking="lot")
        )
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")

    def _env(self, company):
        return self.env(context=dict(self.env.context, allowed_company_ids=company.ids))

    def _as_storekeeper(self, records, company):
        return records.with_user(self.storekeeper).with_context(
            allowed_company_ids=company.ids
        )

    def _stock(self, company):
        return (
            self.env["stock.warehouse"]
            .search([("company_id", "=", company.id)], limit=1)
            .lot_stock_id
        )

    def _done_line(self, company):
        move = self._env(company)["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 4.0,
                "reference": "Réception sociétés",
                "company_id": company.id,
                "location_id": self.supplier.id,
                "location_dest_id": self._stock(company).id,
            }
        )
        move._action_confirm()
        move.quantity = 4.0
        move.picked = True
        move._action_done()
        line = move.move_line_ids
        line.ensure_one()
        return line

    def _counted_quant(self, company, quantity=7):
        stock = self._stock(company)
        self.env["stock.quant"]._update_available_quantity(self.product, stock, 10)
        quant = self.env["stock.quant"].search(
            [("product_id", "=", self.product.id), ("location_id", "=", stock.id)]
        )
        quant = self._as_storekeeper(quant, company).with_context(inventory_mode=True)
        quant.inventory_quantity = quantity
        return quant

    def _lot(self, company, name):
        return self._env(company)["stock.lot"].create(
            {"name": name, "product_id": self.lot_product.id, "company_id": company.id}
        )

    def test_companies_are_flagged_as_expected(self):
        self.assertTrue(self.company_3pl.wms_3pl)
        self.assertFalse(self.company_other.wms_3pl)

    def test_stock_user_corrects_a_done_line_outside_3pl_only(self):
        line = self._done_line(self.company_other)
        self._as_storekeeper(line, self.company_other).write({"quantity": 3.0})
        self.assertEqual(line.quantity, 3.0)
        line = self._done_line(self.company_3pl)
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self._as_storekeeper(line, self.company_3pl).write({"quantity": 3.0})

    def test_done_3pl_stock_cannot_leave_its_company(self):
        """Passée dans une société hors 3PL, une ligne faite sortirait de la
        garde : son changement de société est lui-même refusé, et celui de son
        mouvement aussi."""
        line = self._done_line(self.company_3pl)
        both = self.company_3pl | self.company_other
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self._as_storekeeper(line, both).write(
                {"company_id": self.company_other.id}
            )
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self._as_storekeeper(line.move_id, both).write(
                {"company_id": self.company_other.id}
            )

    def test_done_stock_outside_3pl_cannot_enter_a_3pl_company(self):
        """Entrés dans la société 3PL, un mouvement fait et sa ligne y seraient
        corrigés sans responsable : leur passage y est lui-même refusé."""
        line = self._done_line(self.company_other)
        both = self.company_3pl | self.company_other
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self._as_storekeeper(line.move_id, both).write(
                {"company_id": self.company_3pl.id}
            )
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self._as_storekeeper(line, both).write(
                {"company_id": self.company_3pl.id, "quantity": 3.0}
            )

    def test_office_user_line_follows_its_destination_company(self):
        """Un profil sans rôle de stock, société 3PL active, crée une ligne
        destinée par le contexte à la société hors 3PL ; il ne peut pas la
        faire passer ensuite dans la société 3PL."""
        both = self.company_3pl | self.company_other
        office = new_test_user(
            self.env,
            login="bureau_societes",
            groups="base.group_user",
            company_id=self.company_3pl.id,
            company_ids=[Command.set(both.ids)],
        )
        stock = self._stock(self.company_other)
        lines = (
            self.env["stock.move.line"]
            .with_user(office)
            .with_context(
                allowed_company_ids=both.ids, default_company_id=self.company_other.id
            )
        )
        line = lines.create(
            {
                "product_id": self.product.id,
                "location_id": stock.id,
                "location_dest_id": stock.id,
                "quantity": 1.0,
            }
        )
        self.assertEqual(line.company_id, self.company_other)
        with self.assertRaisesRegex(AccessError, "Only a stock user"):
            line.write({"company_id": self.company_3pl.id})

    def test_office_user_cannot_reserve_3pl_stock_through_another_company(self):
        """Déclarée dans la société hors 3PL, une ligne sans mouvement
        réserverait le stock d'un emplacement 3PL : le rôle de stock est exigé
        par la société de l'emplacement aussi."""
        both = self.company_3pl | self.company_other
        office = new_test_user(
            self.env,
            login="bureau_reservation",
            groups="base.group_user",
            company_id=self.company_3pl.id,
            company_ids=[Command.set(both.ids)],
        )
        stock = self._stock(self.company_3pl)
        self.env["stock.quant"]._update_available_quantity(self.product, stock, 5)
        lines = (
            self.env["stock.move.line"]
            .with_user(office)
            .with_context(allowed_company_ids=both.ids)
        )
        with self.assertRaisesRegex(AccessError, "Only a stock user"):
            lines.create(
                {
                    "company_id": self.company_other.id,
                    "product_id": self.product.id,
                    "location_id": stock.id,
                    "location_dest_id": self._stock(self.company_other).id,
                    "quantity": 1.0,
                }
            )

    def test_office_user_cannot_reserve_3pl_stock_through_a_quant(self):
        """Le quant désigné mène la ligne dans un emplacement 3PL : elle est
        jugée là où le cœur l'a écrite."""
        both = self.company_3pl | self.company_other
        office = new_test_user(
            self.env,
            login="bureau_quant",
            # Un profil qui lit les mouvements sans rôle de stock (facturation).
            groups="base.group_user,account.group_account_invoice",
            company_id=self.company_3pl.id,
            company_ids=[Command.set(both.ids)],
        )
        stock = self._stock(self.company_3pl)
        self.env["stock.quant"]._update_available_quantity(self.product, stock, 5)
        quant = self.env["stock.quant"].search(
            [("product_id", "=", self.product.id), ("location_id", "=", stock.id)]
        )
        other_stock = self._stock(self.company_other)
        move = self._env(self.company_other)["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 1.0,
                "company_id": self.company_other.id,
                "location_id": other_stock.id,
                "location_dest_id": self.supplier.id,
            }
        )
        line = self._env(self.company_other)["stock.move.line"].create(
            {
                "move_id": move.id,
                "product_id": self.product.id,
                "location_id": other_stock.id,
                "location_dest_id": self.supplier.id,
            }
        )
        with self.assertRaisesRegex(AccessError, "Only a stock user"):
            line.with_user(office).with_context(allowed_company_ids=both.ids).write(
                {"quant_id": quant.id}
            )

    def test_done_line_outside_3pl_cannot_reach_a_3pl_location(self):
        line = self._done_line(self.company_other)
        both = self.company_3pl | self.company_other
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self._as_storekeeper(line, both).write(
                {"location_dest_id": self._stock(self.company_3pl).id}
            )

    def test_line_on_a_done_move_outside_3pl_cannot_reach_a_3pl_location(self):
        move = self._done_line(self.company_other).move_id
        both = self.company_3pl | self.company_other
        lines = self._as_storekeeper(self.env["stock.move.line"], both)
        with self.assertRaisesRegex(AccessError, MESSAGE):
            lines.create(
                {
                    "move_id": move.id,
                    "product_id": self.product.id,
                    "quantity": 1.0,
                    "location_id": self.supplier.id,
                    "location_dest_id": self._stock(self.company_3pl).id,
                }
            )

    def test_done_line_outside_3pl_cannot_take_a_3pl_quant(self):
        stock = self._stock(self.company_3pl)
        self.env["stock.quant"]._update_available_quantity(self.product, stock, 10)
        quant = self.env["stock.quant"].search(
            [("product_id", "=", self.product.id), ("location_id", "=", stock.id)]
        )
        line = self._done_line(self.company_other)
        both = self.company_3pl | self.company_other
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self._as_storekeeper(line, both).write({"quant_id": quant.id})

    def test_done_move_is_not_reopened_outside_3pl_either(self):
        """Rouvert, un mouvement fait se supprimerait : le refus vaut pour
        toute société."""
        line = self._done_line(self.company_other)
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self._as_storekeeper(line.move_id, self.company_other).write(
                {"state": "draft"}
            )

    def test_stock_user_cannot_move_a_3pl_lot_out_of_its_company(self):
        lot = self._lot(self.company_3pl, "LOT-3PL-SORTANT")
        both = self.company_3pl | self.company_other
        with self.assertRaisesRegex(UserError, "Only a stock manager can move a lot"):
            self._as_storekeeper(lot, both).write({"company_id": self.company_other.id})

    def test_stock_user_finishes_an_adjustment_outside_3pl_only(self):
        def adjustment(company):
            return self._env(company)["stock.inventory"].create(
                {"name": f"Ajustement {company.name}", "company_id": company.id}
            )

        other = adjustment(self.company_other)
        self._as_storekeeper(other, self.company_other).write({"state": "done"})
        self.assertEqual(other.state, "done")
        both = self.company_3pl | self.company_other
        own = adjustment(self.company_3pl)
        with self.assertRaisesRegex(UserError, "Only a stock manager can finish"):
            self._as_storekeeper(own, self.company_3pl).write({"state": "done"})
        with self.assertRaisesRegex(UserError, "Only a stock manager can finish"):
            self._as_storekeeper(own, both).write({"company_id": self.company_other.id})
        # Déjà terminé hors 3PL, il n'y entre pas sans responsable.
        with self.assertRaisesRegex(UserError, "Only a stock manager can finish"):
            self._as_storekeeper(other, both).write({"company_id": self.company_3pl.id})
        # Terminé en passant dans la société 3PL : jugé sur la société d'arrivée.
        draft = adjustment(self.company_other)
        with self.assertRaisesRegex(UserError, "Only a stock manager can finish"):
            self._as_storekeeper(draft, both).write(
                {"company_id": self.company_3pl.id, "state": "done"}
            )

    def test_stock_user_cannot_move_a_3pl_lot_out_through_its_product(self):
        lot = self._lot(self.company_3pl, "LOT-3PL-ARTICLE")
        product = self.env["product.product"].create(
            _product_vals(
                self.env,
                "Article lots hors 3PL",
                tracking="lot",
                company_id=self.company_other.id,
            )
        )
        both = self.company_3pl | self.company_other
        with self.assertRaisesRegex(UserError, "Only a stock manager can move a lot"):
            self._as_storekeeper(lot, both).write({"product_id": product.id})

    def test_product_manager_cannot_move_a_3pl_lot_out_through_the_product_company(
        self,
    ):
        """Le lot suit la société de son article sans passer par son écriture :
        changer la société de l'article ne le fait pas sortir de la société 3PL
        sans responsable de stock (relecture 14 de la tâche 321)."""
        product = self.env["product.product"].create(
            _product_vals(
                self.env,
                "Article lots société 3PL",
                tracking="lot",
                company_id=self.company_3pl.id,
                # Un article d'une société 3PL porte sa référence (CDC v3 §12.1).
                default_code="ART-LOTS-3PL",
            )
        )
        lot = self._env(self.company_3pl)["stock.lot"].create(
            {"name": "LOT-3PL-SOCIETE-ARTICLE", "product_id": product.id}
        )
        self.assertEqual(lot.company_id, self.company_3pl)
        both = self.company_3pl | self.company_other
        product_manager = new_test_user(
            self.env,
            login="gestionnaire_articles_societes",
            groups="product.group_product_manager,stock.group_stock_user",
            company_id=self.company_3pl.id,
            company_ids=[Command.set(both.ids)],
        )
        template = product.product_tmpl_id
        with self.assertRaisesRegex(UserError, "Only a stock manager can move a lot"):
            template.with_user(product_manager).with_context(
                allowed_company_ids=both.ids
            ).write({"company_id": self.company_other.id})
        self.assertEqual(lot.company_id, self.company_3pl)
        # Un responsable de stock le peut, comme sur le lot lui-même.
        manager = new_test_user(
            self.env,
            login="responsable_stock_societes",
            groups="product.group_product_manager,stock.group_stock_manager",
            company_id=self.company_3pl.id,
            company_ids=[Command.set(both.ids)],
        )
        template.with_user(manager).with_context(allowed_company_ids=both.ids).write(
            {"company_id": self.company_other.id}
        )
        self.assertEqual(lot.company_id, self.company_other)
        # Hors 3PL, l'article change de société comme avec Odoo seul.
        template.with_user(product_manager).with_context(
            allowed_company_ids=both.ids
        ).write({"company_id": False})
        self.assertFalse(lot.company_id)

    def test_shared_location_count_follows_the_current_company(self):
        """Sans société, le quant d'un emplacement partagé est corrigé dans la
        société courante : 3PL, la règle s'applique."""
        shared = self.env["stock.location"].create(
            {"name": "Emplacement partagé", "usage": "internal", "company_id": False}
        )
        self.env["stock.quant"]._update_available_quantity(self.product, shared, 10)
        quant = self.env["stock.quant"].search(
            [("product_id", "=", self.product.id), ("location_id", "=", shared.id)]
        )
        self.assertFalse(quant.company_id)
        quant = self._as_storekeeper(quant, self.company_3pl).with_context(
            inventory_mode=True
        )
        quant.inventory_quantity = 7
        with self.assertRaisesRegex(UserError, MESSAGE):
            quant._apply_inventory()

    def test_stock_user_applies_inventory_outside_3pl_only(self):
        quant = self._counted_quant(self.company_other)
        quant._apply_inventory()
        self.assertEqual(quant.quantity, 7)
        quant = self._counted_quant(self.company_3pl)
        with self.assertRaisesRegex(UserError, MESSAGE):
            quant._apply_inventory()

    def test_stock_user_deletes_a_lot_outside_3pl_only(self):
        lot = self._lot(self.company_other, "LOT-HORS-3PL")
        self._as_storekeeper(lot, self.company_other).unlink()
        self.assertFalse(lot.exists())
        lot = self._lot(self.company_3pl, "LOT-3PL")
        with self.assertRaisesRegex(UserError, "Only a stock manager can delete a lot"):
            self._as_storekeeper(lot, self.company_3pl).unlink()


class TestMark3plCompanies(TransactionCase):
    """``_wms_mark_3pl_companies``, appelée à l'installation et à la mise à
    niveau : la société unique devient 3PL, une société de plus sans activité
    d'entrepôt ne l'est pas."""

    def test_single_company_is_flagged(self):
        companies = self.env["res.company"].with_context(active_test=False).search([])
        if len(companies) != 1:
            self.skipTest("La base porte plusieurs sociétés : cas non applicable.")
        companies.wms_3pl = False
        marked = self.env["res.company"]._wms_mark_3pl_companies()
        self.assertEqual(marked, companies)
        self.assertTrue(companies.wms_3pl)

    def test_new_company_without_activity_stays_unflagged(self):
        other = self.env["res.company"].create({"name": "Société sans entrepôt 3PL"})
        marked = self.env["res.company"]._wms_mark_3pl_companies()
        self.assertNotIn(other, marked)
        self.assertFalse(other.wms_3pl)
