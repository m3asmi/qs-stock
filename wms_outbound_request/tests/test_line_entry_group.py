# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Ajouter une ligne à la main relève d'un groupe dédié (décision du 2026-10-08).

Le groupe se voit sur la fiche utilisateur et s'y attribue seul, indépendamment
du niveau d'Exploitation : aucun niveau ne l'implique. Il est le seul droit qui
ouvre l'assistant « Add a Line » — le bouton comme l'accès serveur au modèle de
l'assistant —, à la place du niveau Coordinateur logistique et de
l'administrateur de l'inventaire.
"""

from lxml import etree

from odoo.exceptions import AccessError
from odoo.fields import Command
from odoo.tests import Form
from odoo.tests.common import TransactionCase

from .common import OutboundRequestCase

LINE_ENTRY = "wms_outbound_request.group_outbound_line_entry"


def _user(env, login, *xmlids):
    return env["res.users"].create(
        {
            "name": login,
            "login": "%s@line-entry.test" % login,
            "group_ids": [Command.set([env.ref(xmlid).id for xmlid in xmlids])],
        }
    )


class TestLineEntryGroup(TransactionCase):
    """Le groupe lui-même, sur la base telle que l'installation la livre."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.group = cls.env.ref(LINE_ENTRY)

    def test_it_has_its_own_line_on_the_user_form(self):
        """Odoo 20 montre un privilège comme un choix entre ses groupes, et un
        groupe sans privilège seulement en mode développeur : un privilège qui
        ne porte que ce groupe donne une ligne de la fiche, attribuable quel que
        soit le niveau choisi."""
        hierarchy = self.env["res.groups"]._get_view_group_hierarchy()
        shown = {
            privilege_id
            for category in hierarchy["categories"]
            for privilege_id in category["privilege_ids"]
        }
        privilege = self.group.privilege_id
        self.assertTrue(privilege)
        self.assertIn(privilege.id, shown)
        self.assertEqual(
            hierarchy["privileges"][privilege.id]["group_ids"], [self.group.id]
        )

    def test_no_exploitation_level_implies_it(self):
        exploitation = self.env.ref("wms_security.privilege_exploitation")
        levels = self.env["res.groups"].search(
            [("privilege_id", "=", exploitation.id)]
        )
        self.assertTrue(levels)
        for level in levels:
            self.assertNotIn(self.group, level.all_implied_ids, level.name)

    def test_a_new_installation_gives_it_to_nobody(self):
        """L'administrateur l'attribue ; l'installation ne le donne à personne."""
        self.assertFalse(self.group.with_context(active_test=False).all_user_ids)

    def test_it_is_the_only_right_on_the_wizard(self):
        """Ni le niveau Coordinateur logistique ni l'administrateur de l'inventaire."""
        accesses = self.env["ir.access"].search(
            [("model_id.model", "=", "wms.outbound.line.add")]
        )
        self.assertEqual(accesses.group_id, self.group)


class TestLineEntryRights(OutboundRequestCase):
    """Ce que le groupe permet, et ce que le niveau ne permet plus."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.add_action = cls.env.ref(
            "wms_outbound_request.wms_outbound_line_add_action"
        )
        # Un Opérateur, le plus bas des niveaux, à qui l'administrateur donne
        # le groupe.
        cls.operator = _user(
            cls.env, "operator", "wms_security.group_cariste", LINE_ENTRY
        )
        # Ceux qui ajoutaient une ligne avant le 2026-10-08, sans le groupe.
        cls.coordinator = _user(
            cls.env, "coordinator", "wms_security.group_coordinateur_logistique"
        )
        cls.stock_admin = _user(cls.env, "stock_admin", "stock.group_stock_manager")

    def _add_buttons(self, user):
        arch = etree.fromstring(
            self.env["wms.outbound.request"]
            .with_user(user)
            .get_view(view_type="form")["arch"]
        )
        return arch.xpath("//header/button[@name='%d']" % self.add_action.id)

    def _wizard_form(self, user, request):
        """L'assistant tel que le client web l'ouvre : vue, puis onchange."""
        return Form(
            self.env["wms.outbound.line.add"]
            .with_user(user)
            .with_context(default_request_id=request.id)
        )

    def test_an_operator_given_the_group_adds_a_line(self):
        request = self._make_request()
        self.assertEqual(len(self._add_buttons(self.operator)), 1)
        wizard_form = self._wizard_form(self.operator, request)
        wizard_form.product_id = self.product_a
        wizard_form.quantity = 5
        wizard_form.save().action_add()
        self.assertEqual(request.line_ids.state, "accepted")
        self.assertEqual(request.line_ids.quantity, 5)

    def test_a_coordinator_without_the_group_cannot_open_the_wizard(self):
        self._assert_cannot_open_the_wizard(self.coordinator)

    def test_an_inventory_administrator_without_the_group_cannot_either(self):
        self._assert_cannot_open_the_wizard(self.stock_admin)

    def _assert_cannot_open_the_wizard(self, user):
        """Le serveur refuse, pas seulement le bouton qui manque."""
        request = self._make_request()
        self.assertFalse(self._add_buttons(user), "pas de bouton")
        with self.assertRaises(AccessError):
            self._wizard_form(user, request)
        vals = {
            "request_id": request.id,
            "product_id": self.product_a.id,
            "quantity": 1,
        }
        with self.assertRaises(AccessError):
            self.env["wms.outbound.line.add"].with_user(user).create(vals)
        # Un assistant ouvert par un porteur du groupe ne s'exécute pas sous un
        # autre utilisateur ; vider le cache force la lecture contrôlée, comme
        # le fait un appel RPC.
        wizard = self.env["wms.outbound.line.add"].with_user(self.operator).create(vals)
        wizard.invalidate_recordset()
        with self.assertRaises(AccessError):
            wizard.with_user(user).action_add()
        self.assertFalse(request.line_ids)
