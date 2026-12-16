# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""« Terminer » dans la campagne du socle (cohabitation avec l10n_ma, 2 novembre 2026)."""

from odoo.exceptions import AccessError, UserError

from odoo.addons.wms_security.tests.test_inventory_finish_rights import (
    TestInventoryFinishRights,
)


class TestInventoryFinishRightsBridged(TestInventoryFinishRights):
    """Les neuf cas de wms_security, avec le socle : aucun contrôle de droit ne
    se perd. Le comptage donne le motif que le socle exige, et le seuil de
    recomptage est relevé pour que ces cas n'exigent pas de valideur."""

    # Odoo ne lance d'ordinaire que les méthodes définies dans la classe
    # (odoo/tests/loader.py) : les neuf cas hérités tournent ici.
    allow_inherited_tests_method = True
    skip_under_bridge = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.adjustment.company_id
        cls.company.qs_inventory_recount_threshold = 100.0
        cls.reason = cls.env["qs.stock.variance.reason"].create(
            {"name": "Écart constaté", "company_id": cls.company.id}
        )

    def _count(self, quant, quantity, reason=True):
        vals = {"inventory_quantity": quantity}
        if reason:
            vals["qs_variance_reason_id"] = self.reason.id
        quant.with_context(inventory_mode=True).write(vals)

    def _quant(self, quantity, **kwargs):
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.location, quantity, **kwargs
        )
        domain = [
            ("product_id", "=", self.product.id),
            ("location_id", "=", self.location.id),
        ]
        for field in ("owner_id", "package_id"):
            domain.append((field, "=", kwargs.get(field, self.env["res.partner"]).id))
        return self.env["stock.quant"].search(domain)

    def _variances(self):
        return self.adjustment.sudo().qs_variance_line_ids

    def _assert_nothing_applied(self, quantity=10):
        self.assertEqual(self.adjustment.state, "in_progress")
        self.assertEqual(self.quant.quantity, quantity)
        self.assertTrue(self.quant.inventory_quantity_set)
        self.assertEqual(self.quant.current_inventory_id, self.adjustment)
        self.assertFalse(self._variances())
        self.assertFalse(self.adjustment.stock_move_ids)

    def test_one_variance_per_counted_quant_linked_by_owner_and_package(self):
        owner_a = self.env["res.partner"].create({"name": "Client A"})
        owner_b = self.env["res.partner"].create({"name": "Client B"})
        package = self.env["stock.package"].create({"name": "Colis client A"})
        self.adjustment.action_state_to_draft()
        quant_a = self._quant(5, owner_id=owner_a, package_id=package)
        quant_b = self._quant(5, owner_id=owner_b)
        self.adjustment.action_state_to_in_progress()
        quants = self.quant | quant_a | quant_b
        self.assertEqual(self.adjustment.stock_quant_ids, quants)
        self._counted(7)
        self._count(quant_a.with_user(self.storekeeper), 4)
        self._count(quant_b.with_user(self.storekeeper), 3)

        self.adjustment.with_user(self.manager).action_state_to_done()

        self.assertEqual(self.adjustment.state, "done")
        self.assertEqual(quants.mapped("quantity"), [7, 4, 3])
        variances = self._variances()
        self.assertEqual(len(variances), 3)
        self.assertEqual(len(variances.move_id), 3)
        expected = {
            self.quant: (self.env["res.partner"], self.env["stock.package"], -3),
            quant_a: (owner_a, package, -1),
            quant_b: (owner_b, self.env["stock.package"], -2),
        }
        for quant, (owner, pack, diff) in expected.items():
            with self.subTest(quant=quant.id):
                variance = variances.filtered(lambda v, q=quant: v.counted_qty == q.quantity)
                self.assertEqual(len(variance), 1)
                self.assertEqual(variance.variance_qty, diff)
                line = variance.move_id.move_line_ids
                self.assertEqual(line.owner_id, owner)
                self.assertEqual(line.package_id, pack)
                self.assertEqual(line.inventory_adjustment_id, self.adjustment)
        self.assertEqual(self.adjustment.stock_move_ids, variances.move_id.move_line_ids)
        for reference in variances.move_id.mapped("reference"):
            self.assertTrue(reference.startswith("Inventaire position: "))
            self.assertNotIn("Inventaire position: Inventaire position", reference)
        self.assertFalse(quants.filtered("inventory_quantity_set"))
        self.assertFalse(quants.current_inventory_id)

    def _earlier_line(self, campaign_name, reference, age):
        """Une ligne d'inventaire faite plus tôt (+1 au stock), rattachée à une
        autre campagne, datée de ``age`` par rapport à la transaction."""
        campaign = self.env["stock.inventory"].create({"name": campaign_name})
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 1,
                "location_id": self.product.property_stock_inventory.id,
                "location_dest_id": self.location.id,
                "is_inventory": True,
            }
        )
        move._action_confirm()
        move.quantity = 1
        move.picked = True
        move._action_done()
        move.move_line_ids.inventory_adjustment_id = campaign
        move.reference = reference
        self.env.cr.execute(
            "UPDATE stock_move_line SET create_date = now() + %s::interval"
            " WHERE id IN %s",
            [age, tuple(move.move_line_ids.ids)],
        )
        move.move_line_ids.invalidate_recordset(["create_date"])
        return campaign, move

    def _assert_untouched(self, campaign, move, reference):
        self.assertEqual(move.move_line_ids.inventory_adjustment_id, campaign)
        self.assertEqual(move.reference, reference)

    def test_an_earlier_line_keeps_its_link_and_reference(self):
        # OCA rattache la ligne de même article et emplacement la plus récente
        # par date de création. Créée dans la même transaction, la ligne
        # antérieure partage cette date avec celles de l'application ; la voici
        # plus récente d'une seconde, pour qu'OCA la choisisse à coup sûr.
        earlier, move = self._earlier_line(
            "Campagne précédente", "Référence d'origine", "1 second"
        )
        self.assertEqual(self.quant.quantity, 11)

        self._counted(7)
        self.adjustment.with_user(self.manager).action_state_to_done()

        self.assertEqual(self.adjustment.state, "done")
        self._assert_untouched(earlier, move, "Référence d'origine")
        applied = self._variances().move_id
        self.assertEqual(len(applied), 1)
        self.assertEqual(applied.move_line_ids.inventory_adjustment_id, self.adjustment)
        self.assertEqual(self.adjustment.stock_move_ids, applied.move_line_ids)
        self.assertEqual(applied.reference.count("Inventaire position: "), 1)

    def test_a_line_from_an_earlier_day_keeps_its_link_without_a_new_move(self):
        # Sous from_inverse_qty, Odoo ne crée pas de mouvement pour un comptage
        # égal au stock ; OCA prend alors la dernière ligne existante, ici
        # celle de la veille.
        earlier, move = self._earlier_line(
            "Campagne de la veille", "Référence de la veille", "-1 day"
        )

        self._counted(11)
        self.adjustment.with_user(self.manager).with_context(
            from_inverse_qty=True
        ).action_state_to_done()

        self.assertEqual(self.adjustment.state, "done")
        self.assertEqual(len(self._variances()), 1)
        self.assertFalse(self._variances().move_id)
        self._assert_untouched(earlier, move, "Référence de la veille")
        self.assertFalse(self.adjustment.stock_move_ids)

    def test_the_line_oca_sees_is_kept_not_a_newer_one_of_another_company(self):
        # OCA cherche sous l'utilisateur : la ligne plus récente d'une société
        # que le responsable ne voit pas n'est pas celle qu'il rattache.
        earlier, move = self._earlier_line(
            "Campagne de la veille", "Référence de la veille", "-1 day"
        )
        hidden_campaign, hidden = self._earlier_line(
            "Campagne de l'autre société", "Référence de l'autre société", "-1 hour"
        )
        other = self.env["res.company"].create({"name": "Société invisible"})
        self.env.cr.execute(
            "UPDATE stock_move_line SET company_id = %s WHERE id IN %s",
            [other.id, tuple(hidden.move_line_ids.ids)],
        )
        hidden.move_line_ids.invalidate_recordset(["company_id"])
        self.assertNotIn(other, self.manager.company_ids)

        self._counted(12)
        self.adjustment.with_user(self.manager).with_context(
            from_inverse_qty=True
        ).action_state_to_done()

        self.assertEqual(self.adjustment.state, "done")
        self._assert_untouched(earlier, move, "Référence de la veille")
        self._assert_untouched(hidden_campaign, hidden, "Référence de l'autre société")
        self.assertFalse(self.adjustment.stock_move_ids)

    def test_a_manager_who_is_not_a_variance_validator_is_refused(self):
        self.company.qs_inventory_recount_threshold = 5.0
        self._counted(7)
        # Au-delà du seuil : un recomptage, puis un valideur qui n'a pas compté.
        self._count(self.quant.with_user(self.storekeeper), 7)
        self.assertTrue(self.quant.qs_recount_user_id)
        self.assertFalse(
            self.manager.has_group(
                "qs_stock_inventory_variance.group_inventory_variance_validator"
            )
        )
        with self.assertRaises(AccessError):
            self.adjustment.with_user(self.manager).action_state_to_done()
        self._assert_nothing_applied()

    def test_a_variance_without_reason_is_refused(self):
        self._count(self.quant.with_user(self.storekeeper), 7, reason=False)
        with self.assertRaisesRegex(UserError, "variance reason"):
            self.adjustment.with_user(self.manager).action_state_to_done()
        self._assert_nothing_applied()

    def test_outside_3pl_the_socle_still_refuses_unapplied_counts(self):
        # Hors 3PL, rien n'est appliqué par wms : le socle garde sa règle.
        self.company.wms_3pl = False
        self._counted(7)
        with self.assertRaisesRegex(UserError, "still has counted lines"):
            self.adjustment.with_user(self.manager).action_state_to_done()
        self._assert_nothing_applied()
