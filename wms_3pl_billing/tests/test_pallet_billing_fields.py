# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Le client et les dates d'une palette reçue ne changent que par un responsable.

L'assiette facturable d'un client se lit sur ``wms.pallet`` : son propriétaire,
sa date de réception et sa date de sortie. Un opérateur qui les réécrit par RPC
fait passer la marchandise d'un client dans le stock d'un autre (et sur sa
facture), ou sort une palette de la facture du mois. Seuls les flux du serveur
(réception, sortie, retour) posent ces valeurs ; un responsable du stock peut
les corriger.
"""
from datetime import datetime

from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from ..models.wms_billing_stock_basis import _EXIT_STAMP_CONTEXT_KEY
from .common_received_pallets import create_received_pallets
from .test_wms_3pl_billing import _wms_category_vals

RECEIVED_AT = datetime(2026, 5, 10, 8, 0, 0)


@tagged("at_install", "-post_install")
class TestPalletBillingFields(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.client_a = cls.env["res.partner"].create({"name": "Client A protégé"})
        cls.client_b = cls.env["res.partner"].create({"name": "Client B protégé"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article protégé",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.base_vals = base_vals = {
            "owner_id": cls.client_a.id,
            "product_id": cls.product.id,
            "carton_qty": 1,
            "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
            "reception_datetime": RECEIVED_AT,
            "company_id": cls.env.company.id,
        }
        cls.stored, cls.depleted, cls.announced = create_received_pallets(
            cls.env["wms.pallet"],
            [base_vals, base_vals, dict(base_vals, state="draft")],
        )
        cls.depleted._apply_open_state(0)
        cls.operator = cls._user("wms_protected_operator", "wms_security.group_cariste")
        cls.manager = cls._user("wms_protected_manager", "stock.group_stock_manager")

    @classmethod
    def _user(cls, login, group):
        return cls.env["res.users"].create(
            {
                "name": login,
                "login": login,
                "group_ids": [(6, 0, cls.env.ref(group).ids)],
            }
        )

    def test_operator_cannot_move_a_received_pallet_to_another_client(self):
        """Le scénario de la sonde : repasser la palette en brouillon pour en
        changer le client, puis la ranger de nouveau."""
        self.assertEqual(self.depleted.state, "depleted")
        for pallet in self.stored | self.depleted:
            with self.subTest(state=pallet.state):
                as_operator = pallet.with_user(self.operator)
                with self.assertRaises(AccessError):
                    as_operator.write({"state": "draft"})
                with self.assertRaises(ValidationError):
                    as_operator.write({"owner_id": self.client_b.id})
                self.assertEqual(pallet.owner_id, self.client_a)
                self.assertNotEqual(pallet.state, "draft")

    def test_operator_still_corrects_the_client_of_an_announced_pallet(self):
        """Une palette annoncée n'a jamais été reçue : sa saisie se corrige."""
        self.announced.with_user(self.operator).write({"owner_id": self.client_b.id})
        self.assertEqual(self.announced.owner_id, self.client_b)

    def test_operator_cannot_write_the_reception_or_exit_date(self):
        as_operator = self.stored.with_user(self.operator)
        forged = as_operator.with_context(**{_EXIT_STAMP_CONTEXT_KEY: True})
        for pallet, vals in (
            (as_operator, {"reception_datetime": datetime(2026, 12, 31, 8, 0, 0)}),
            (as_operator, {"wms_exit_datetime": datetime(2020, 1, 1, 8, 0, 0)}),
            (forged, {"wms_exit_datetime": datetime(2020, 1, 1, 8, 0, 0)}),
        ):
            with self.subTest(vals=vals, context=dict(pallet.env.context)):
                with self.assertRaises(AccessError):
                    pallet.write(vals)
        self.assertEqual(self.stored.reception_datetime, RECEIVED_AT)
        self.assertFalse(self.stored.wms_exit_datetime)

    def test_stock_manager_changes_the_client_and_the_dates(self):
        as_manager = self.stored.with_user(self.manager)
        as_manager.write({"state": "draft"})
        as_manager.write({"owner_id": self.client_b.id})
        as_manager.write({"state": "stored"})
        self.env.cr.flush()
        self.assertEqual(self.stored.owner_id, self.client_b)
        trace = self.stored.message_ids.filtered(
            lambda message: self.client_a.name in str(message.body)
            and self.client_b.name in str(message.body)
        )
        self.assertTrue(trace, "the chatter names the former and the new client")
        corrected = datetime(2026, 5, 11, 9, 0, 0)
        exited = datetime(2026, 6, 1, 9, 0, 0)
        as_manager.write({"reception_datetime": corrected})
        as_manager.write({"wms_exit_datetime": exited})
        self.assertEqual(self.stored.reception_datetime, corrected)
        self.assertEqual(self.stored.wms_exit_datetime, exited)

    def test_reception_exit_and_return_still_set_the_dates_for_an_operator(self):
        """Les chemins du serveur, sous les droits d'un opérateur."""
        date_done = datetime(2026, 5, 12, 14, 30, 0)
        announced = self.announced.with_user(self.operator)
        # Le rangement de ``wms_reception_control._wms_store_received_pallets``.
        announced._wms_store_received(date_done)
        self.assertEqual(self.announced.reception_datetime, date_done)
        # Le crochet de mouvement : la palette vidée sort, puis revient.
        announced._apply_open_state(0)
        self.assertEqual(self.announced.state, "depleted")
        self.assertTrue(self.announced.wms_exit_datetime)
        announced._apply_open_state(1)
        self.assertEqual(self.announced.state, "stored")
        self.assertFalse(self.announced.wms_exit_datetime)

    def test_a_forged_stamp_key_does_not_skip_the_exit_date(self):
        """La clé de l'horodatage est une chaîne qu'un appel RPC peut poser :
        elle ne dispense plus une sortie de sa date."""
        forged = self.stored.with_user(self.operator).with_context(
            **{_EXIT_STAMP_CONTEXT_KEY: True}
        )
        forged._apply_open_state(0)
        self.assertEqual(self.stored.state, "depleted")
        self.assertTrue(self.stored.wms_exit_datetime)

    def test_operator_cannot_set_a_received_state_by_hand(self):
        """Écrire « épuisée » sur une palette rangée la sortirait de la facture
        des mois suivants, sa marchandise toujours en place."""
        exited_at = self.depleted.wms_exit_datetime
        self.assertTrue(exited_at)
        forged_key = {"_wms_pallet_stock_state_capability": True}
        for pallet, state in (
            (self.stored, "depleted"),
            (self.stored, "shipped"),
            (self.depleted, "stored"),
            (self.depleted, "shipped"),
        ):
            for context in ({}, forged_key):
                with self.subTest(pallet=pallet.state, state=state, context=context):
                    with self.assertRaises(AccessError):
                        pallet.with_user(self.operator).with_context(
                            **context
                        ).write({"state": state})
        self.assertEqual(self.stored.state, "stored")
        self.assertFalse(self.stored.wms_exit_datetime)
        self.assertEqual(self.depleted.state, "depleted")
        self.assertEqual(self.depleted.wms_exit_datetime, exited_at)

    def test_carton_count_still_depletes_the_pallet_for_an_operator(self):
        self.stored.with_user(self.operator)._apply_open_state(0)
        self.assertEqual(self.stored.state, "depleted")
        self.assertTrue(self.stored.wms_exit_datetime)

    def test_reception_clears_an_exit_date_given_to_a_draft_pallet(self):
        """Une date de sortie posée sur un brouillon (à sa création, que write
        ne garde pas) ne survit pas à sa réception : la palette reçue reste
        dans l'assiette des mois suivants."""
        self.announced.sudo().write({"wms_exit_datetime": datetime(2020, 1, 1)})
        self.announced.with_user(self.operator)._wms_store_received(
            datetime(2026, 5, 12, 14, 30)
        )
        self.assertFalse(self.announced.wms_exit_datetime)

    def test_operator_cannot_create_a_pallet_with_an_exit_date(self):
        """Créée avec une date de sortie, une palette la garderait jusqu'à sa
        réception et sortirait de l'assiette sans jamais être sortie."""
        vals = {
            "owner_id": self.client_a.id,
            "product_id": self.product.id,
            "carton_qty": 1,
            "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
            "company_id": self.env.company.id,
            "wms_exit_datetime": datetime(2020, 1, 1),
        }
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].with_user(self.operator).create(vals)
        without_date = dict(vals)
        del without_date["wms_exit_datetime"]
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].with_user(self.operator).with_context(
                default_wms_exit_datetime="2020-01-01 00:00:00"
            ).create(without_date)
        created = self.env["wms.pallet"].with_user(self.manager).create(vals)
        self.assertEqual(created.wms_exit_datetime, datetime(2020, 1, 1))

    def test_rewriting_an_unchanged_state_keeps_the_exit_date(self):
        """Réécrire l'état inchangé d'une palette n'efface pas une date de
        sortie posée par un responsable."""
        exited = datetime(2026, 6, 1, 9, 0, 0)
        self.stored.with_user(self.manager).write({"wms_exit_datetime": exited})
        self.stored.with_user(self.operator).write({"state": "stored"})
        self.assertEqual(self.stored.wms_exit_datetime, exited)
        exited_at = self.depleted.wms_exit_datetime
        self.depleted.with_user(self.operator).write({"state": "depleted"})
        self.assertEqual(self.depleted.wms_exit_datetime, exited_at)

    def test_stock_manager_sets_a_received_state(self):
        self.stored.with_user(self.manager).write({"state": "shipped"})
        self.assertEqual(self.stored.state, "shipped")
        self.assertTrue(self.stored.wms_exit_datetime)

    def test_operator_cannot_relink_a_received_pallet_to_another_package(self):
        """Rattachée à un colis vide, la palette serait relue épuisée par le
        recalcul de l'entame, et sortie de la facture des mois suivants."""
        package = self.stored.package_id
        empty = self.env["stock.package"].create({"name": "Colis vide protégé"})
        with self.assertRaises(AccessError):
            self.stored.with_user(self.operator).write({"package_id": empty.id})
        with self.assertRaises(AccessError):
            empty.with_user(self.operator).write(
                {"wms_pallet_id": [(4, self.stored.id)]}
            )
        self.assertEqual(self.stored.package_id, package)
        self.assertEqual(self.stored.state, "stored")

    def test_operator_still_packs_an_announced_pallet(self):
        """Le listing, la réception et le stock initial posent le colis d'une
        palette encore en brouillon, au nom de l'opérateur."""
        package = self.env["stock.package"].create({"name": "Colis annoncé protégé"})
        self.announced.with_user(self.operator).write({"package_id": package.id})
        self.assertEqual(self.announced.package_id, package)

    def test_stock_manager_relinks_a_received_pallet(self):
        package = self.env["stock.package"].create(
            {"name": "Colis responsable", "location_id": self.stored.location_id.id}
        )
        self.stored.with_user(self.manager).write({"package_id": package.id})
        self.assertEqual(self.stored.package_id, package)

    def _vals(self, **extra):
        return {
            "owner_id": self.client_a.id,
            "product_id": self.product.id,
            "carton_qty": 1,
            "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
            "reception_datetime": RECEIVED_AT,
            "company_id": self.env.company.id,
            **extra,
        }

    def _received_with_goods(self):
        """Une palette reçue comme le font la réception et le stock initial :
        annoncée, sa marchandise posée dans son colis, puis rangée.

        Rangée avant d'avoir du stock, la palette n'aurait pas d'emplacement :
        celui de son colis vient de ses quants, et le premier vidage des
        écritures le recalcule vide. La contrainte de rangement tombe alors
        (cohabitation avec l10n_ma, dont un point de sauvegarde vide les
        écritures, 2 novembre 2026)."""
        (pallet,) = create_received_pallets(
            self.env["wms.pallet"], [dict(self.base_vals, state="draft")]
        )
        self._with_goods(pallet)
        pallet._wms_store_received(RECEIVED_AT)
        self.assertEqual(pallet.state, "stored")
        self.assertTrue(pallet.location_id)
        return pallet

    def _with_goods(self, pallet):
        """Une vraie entrée en stock : un mouvement fait pose la marchandise
        dans le colis de la palette, au stock de sa société."""
        stock = (
            self.env["stock.warehouse"]
            .search([("company_id", "=", pallet.company_id.id)], limit=1)
            .lot_stock_id
        )
        self.env["stock.quant"].with_context(inventory_mode=True).create(
            {
                "product_id": self.product.id,
                "location_id": stock.id,
                "package_id": pallet.package_id.id,
                "owner_id": pallet.owner_id.id,
                "inventory_quantity": pallet.carton_qty,
            }
        )._apply_inventory()
        return pallet

    def test_operator_cannot_create_a_received_pallet(self):
        """Sonde : créée « rangée » et antidatée, une palette est facturée (au
        tarif tardif) sans être jamais arrivée ; créée « expédiée », elle n'a
        aucune date de sortie et reste dans l'assiette de tous les mois."""
        pallets = self.env["wms.pallet"].with_user(self.operator)
        for state in ("stored", "shipped", "depleted"):
            with self.subTest(state=state):
                with self.assertRaises(AccessError):
                    create_received_pallets(pallets, [self._vals(state=state)])
            with self.subTest(state=state, context="default_state"):
                package = self.env["stock.package"].create(
                    {"location_id": self.stored.location_id.id}
                )
                with self.assertRaises(AccessError):
                    pallets.with_context(default_state=state).create(
                        dict(self._vals(), package_id=package.id)
                    )
        announced = pallets.create(self._vals())
        self.assertEqual(announced.state, "draft")

    def test_stock_manager_creates_a_received_pallet(self):
        """Un responsable peut créer une palette reçue ; sortie, elle porte
        sa date de sortie, sans quoi elle serait facturée tous les mois."""
        stored, shipped = create_received_pallets(
            self.env["wms.pallet"].with_user(self.manager),
            [self._vals(), self._vals(state="shipped")],
        )
        self.assertEqual(stored.state, "stored")
        self.assertFalse(stored.wms_exit_datetime)
        self.assertEqual(shipped.state, "shipped")
        self.assertTrue(shipped.wms_exit_datetime)

    def test_operator_cannot_receive_or_ship_an_announced_pallet_by_hand(self):
        """Sonde : « expédiée » ou « épuisée » écrite sur une palette annoncée,
        jamais reçue ; « rangée » sans passer par la réception."""
        forged_key = {"_wms_pallet_stock_state_capability": True}
        for state in ("stored", "shipped", "depleted"):
            for context in ({}, forged_key):
                with self.subTest(state=state, context=context):
                    with self.assertRaises(AccessError):
                        self.announced.with_user(self.operator).with_context(
                            **context
                        ).write({"state": state})
        self.assertEqual(self.announced.state, "draft")
        self.assertFalse(self.announced.wms_exit_datetime)

    def test_operator_cannot_rewrite_a_received_pallet_put_back_to_draft(self):
        """Sonde : un responsable repasse une palette reçue en brouillon ;
        l'opérateur en change le client et la date de réception, puis la
        range de nouveau, ou l'écrit épuisée."""
        pallet = self._received_with_goods()
        pallet.with_user(self.manager).write({"state": "draft"})
        as_operator = pallet.with_user(self.operator)
        for vals in (
            {"owner_id": self.client_b.id},
            {"reception_datetime": datetime(2026, 6, 29, 9, 0, 0)},
            {"state": "stored"},
            {"state": "depleted"},
        ):
            with self.subTest(vals=vals):
                with self.assertRaises(AccessError):
                    as_operator.write(vals)
        self.assertEqual(pallet.owner_id, self.client_a)
        self.assertEqual(pallet.reception_datetime, RECEIVED_AT)
        self.assertEqual(pallet.state, "draft")
        as_manager = pallet.with_user(self.manager)
        as_manager.write({"owner_id": self.client_b.id})
        as_manager.write({"state": "stored"})
        self.assertEqual(pallet.owner_id, self.client_b)
        self.assertEqual(pallet.state, "stored")

    def test_operator_cannot_detach_the_package_of_a_reset_pallet(self):
        """Relecture : détacher le colis d'une palette reçue ramenée en
        brouillon la ferait passer pour annoncée, client et date rouverts,
        puis rattacher le colis."""
        pallet = self._received_with_goods()
        package = pallet.package_id
        pallet.with_user(self.manager).write({"state": "draft"})
        with self.assertRaises(AccessError):
            pallet.with_user(self.operator).write({"package_id": False})
        self.assertEqual(pallet.package_id, package)
        pallet.with_user(self.manager).write({"package_id": False})
        self.assertFalse(pallet.package_id)

    def test_new_reception_keeps_the_date_of_a_reset_pallet(self):
        """Relecture : une palette reçue ramenée en brouillon, reprise par
        l'opérateur dans une nouvelle réception, garde sa date de réception ;
        une palette annoncée prend celle de la réception."""
        pallet = self._received_with_goods()
        pallet.with_user(self.manager).write({"state": "draft"})
        received_again = datetime(2026, 6, 29, 9, 0, 0)
        (pallet | self.announced).with_user(self.operator)._wms_store_received(
            received_again
        )
        self.assertEqual(pallet.state, "stored")
        self.assertEqual(pallet.reception_datetime, RECEIVED_AT)
        self.assertEqual(self.announced.state, "stored")
        self.assertEqual(self.announced.reception_datetime, received_again)

    def test_a_gone_pallet_keeps_an_exit_date(self):
        """Sortie sans date de sortie, une palette resterait dans l'assiette
        de tous les mois suivants."""
        with self.assertRaises(ValidationError):
            self.depleted.with_user(self.manager).write({"wms_exit_datetime": False})
        with self.assertRaises(ValidationError):
            self.stored.with_user(self.manager).write(
                {"state": "shipped", "wms_exit_datetime": False}
            )
        self.assertTrue(self.depleted.wms_exit_datetime)
        self.assertEqual(self.stored.state, "stored")
