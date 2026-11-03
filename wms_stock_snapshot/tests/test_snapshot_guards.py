# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

"""Les portes des tâches planifiées, et l'ACL de l'assistant.

`action_run_monthly_snapshot` portait seule une garde ; les trois autres
points d'entrée étaient publics, donc appelables en RPC, sans aucun contrôle.
Deux d'entre eux écrivent à des tiers — l'alerte de péremption crée des
activités et envoie des courriels, l'alerte de seuil écrit à la direction et
au commercial.

Le message compte autant que le type : `AccessError` hérite de `UserError`,
et l'ACL du modèle lèverait le même type depuis `create()`. Sans vérifier le
message, un test serait satisfait par un refus d'ACL et ne prouverait pas que
c'est la garde de la porte qui a refusé.
"""

from lxml import etree

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged

from .test_wms_stock_snapshot import SnapshotFixtureMixin


@tagged("post_install", "-at_install")
class TestSnapshotGuards(TransactionCase):
    """Écart 14 — trois méthodes publiques restaient sans contrôle."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Snapshot = cls.env["wms.stock.snapshot"]
        cls.plain = cls.env["res.users"].create(
            {
                "name": "Magasinier",
                "login": "wms_guards_plain",
                "group_ids": [(4, cls.env.ref("stock.group_stock_user").id)],
            }
        )
        cls.manager = cls.env["res.users"].create(
            {
                "name": "Gestionnaire de stock",
                "login": "wms_guards_manager",
                "group_ids": [(4, cls.env.ref("stock.group_stock_manager").id)],
            }
        )

    def _assert_closed(self, method, fragment):
        with self.assertRaises(AccessError) as refus:
            getattr(self.Snapshot.with_user(self.plain), method)()
        self.assertIn(
            fragment,
            str(refus.exception),
            "seul le message atteste que c'est la garde de la porte qui a refusé",
        )

    def test_the_daily_entry_point_is_closed_to_a_plain_user(self):
        self._assert_closed("action_run_daily_snapshot", "relevé quotidien")

    def test_the_dlc_alert_is_closed_to_a_plain_user(self):
        """Elle crée des activités et envoie des courriels."""
        self._assert_closed("action_run_dlc_alert", "alerte de péremption")

    def test_the_threshold_alert_is_closed_to_a_plain_user(self):
        """Elle écrit à la direction et au commercial."""
        self._assert_closed("action_run_threshold_alert", "alerte de seuil")

    def test_the_monthly_entry_point_keeps_its_own_wording(self):
        """Le mensuel passe désormais par le même contrôle, sans changer de message.

        Un test existant s'appuie sur ce libellé ; le factoriser ne doit pas
        le déplacer.
        """
        self._assert_closed(
            "action_run_monthly_snapshot", "déclencher le relevé mensuel"
        )

    def test_a_manager_passes_the_guard(self):
        """Le contrôle laisse passer un gestionnaire, sans exécuter la porte.

        On éprouve le contrôle lui-même : appeler les portes ferait
        réellement partir des courriels.
        """
        self.assertIsNone(
            self.Snapshot.with_user(self.manager)._wms_check_snapshot_manager(
                "ne devrait pas être levé"
            )
        )

    def test_the_server_passes_the_guard(self):
        """Les tâches planifiées tournent en ``env.su`` et doivent passer."""
        self.assertTrue(self.Snapshot.env.su, "le test tourne en superutilisateur")
        self.assertIsNone(
            self.Snapshot._wms_check_snapshot_manager("ne devrait pas être levé")
        )

    def test_the_wizard_grants_no_more_than_the_model(self):
        """Écart B2 — l'ACL de l'assistant contredisait celle du modèle.

        L'assistant donnait `1,1,1,1` au magasinier, à qui le modèle refuse
        `create` : il ouvrait l'écran et échouait sur le `create` interne,
        sans message utile. Le refus doit arriver à l'ouverture.
        """
        with self.assertRaises(AccessError):
            self.env["wms.snapshot.wizard"].with_user(self.plain).create({})

    def test_a_manager_may_still_open_the_wizard(self):
        """Réduire l'assistant ne doit pas le fermer à ceux qui en ont besoin."""
        wizard = self.env["wms.snapshot.wizard"].with_user(self.manager).create({})
        self.assertTrue(wizard, "le gestionnaire ouvre l'assistant")


@tagged("post_install", "-at_install")
class TestManualSnapshotForManagers(SnapshotFixtureMixin, TransactionCase):
    """Fiche D.7 — le responsable logistique crée un relevé manuel.

    Le bouton « Créer un relevé manuel » est posé sur la liste par défaut du
    modèle. L'action des relevés ne nomme aucune vue : avec wms_3pl_billing
    installé, sa liste en lecture seule passait devant, au nom, et le bouton
    disparaissait pour tous, droits et menus pourtant en place. D'où
    post_install : le test voit les vues des modules qui dépendent de celui-ci.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()
        cls.wizard_action = cls.env.ref("wms_stock_snapshot.action_wms_snapshot_wizard")
        cls.responsable = cls._wms_user(
            "wms_d7_responsable", "wms_security.group_responsable_logistique"
        )
        cls.operateur = cls._wms_user("wms_d7_operateur", "wms_security.group_cariste")

    @classmethod
    def _wms_user(cls, login, group_xmlid):
        return cls.env["res.users"].create(
            {
                "name": login,
                "login": login,
                "group_ids": [(4, cls.env.ref(group_xmlid).id)],
            }
        )

    def _snapshot_list_arch(self, user):
        """La liste qu'ouvre le menu des relevés, telle que l'utilisateur la reçoit."""
        action = self.env.ref("wms_stock_snapshot.action_wms_stock_snapshot")
        views = self.env["wms.stock.snapshot"].with_user(user).get_views(
            [(action.view_id.id or False, "list")]
        )
        return views["views"]["list"]["arch"]

    def _sees_the_button(self, user):
        return 'name="%d"' % self.wizard_action.id in self._snapshot_list_arch(user)

    def test_the_logistics_manager_reaches_the_manual_snapshot(self):
        menu = self.env.ref("wms_stock_snapshot.menu_wms_stock_snapshot")
        self.assertIn(
            menu.id,
            self.env["ir.ui.menu"].with_user(self.responsable)._visible_menu_ids(),
            "le responsable logistique ouvre la liste des relevés",
        )
        self.assertTrue(
            self._sees_the_button(self.responsable),
            "la liste des relevés doit porter « Créer un relevé manuel » pour "
            "le responsable logistique",
        )

    def test_the_snapshot_list_offers_no_new_button(self):
        """Fiche D.7 — un relevé ne se tape pas à la main sur la liste.

        Le responsable a le droit de créer : Odoo laisse alors l'attribut
        absent, et le client affiche « Nouveau ». Une ligne quotidienne tapée
        avant la tâche du jour en prenait la place sans message, la tâche
        sautant une ligne déjà présente. Le module n'a pas de formulaire de
        relevé : la liste était le seul chemin vers une création à l'écran.
        """
        root = etree.fromstring(self._snapshot_list_arch(self.responsable))
        self.assertIn(
            (root.get("create") or "").lower(),
            ("0", "false"),
            "la liste des relevés ne doit pas proposer « Nouveau »",
        )
        self.assertTrue(
            self._sees_the_button(self.responsable),
            "« Créer un relevé manuel » reste sur la liste",
        )

    def _receive_without_picking(self, qty):
        """Un mouvement fait, hors réception : en post_install, la validation d'une
        réception exige une fiche de contrôle (wms_reception_control)."""
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": qty,
                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": self.location.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        move.move_line_ids.write({"quantity": qty, "owner_id": self.owner.id})
        move.picked = True
        move._action_done()

    def test_the_logistics_manager_creates_a_manual_snapshot(self):
        self._receive_without_picking(10.0)
        day = fields.Date.today()
        wizard = (
            self.env["wms.snapshot.wizard"]
            .with_user(self.responsable)
            .create({"date": day})
        )
        wizard.action_create_snapshot()
        self.assertTrue(
            self.Snapshot.search(
                [
                    ("date", "=", day),
                    ("owner_id", "=", self.owner.id),
                    ("snapshot_type", "=", "manual"),
                ]
            ),
            "le relevé manuel du responsable logistique est écrit",
        )

    def test_an_operator_cannot_create_a_manual_snapshot(self):
        self.assertFalse(
            self._sees_the_button(self.operateur),
            "le bouton reste réservé aux gestionnaires de stock",
        )
        with self.assertRaises(AccessError):
            self.env["wms.snapshot.wizard"].with_user(self.operateur).create({})
