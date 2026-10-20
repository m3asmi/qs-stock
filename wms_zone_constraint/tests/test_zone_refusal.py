# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Refus en zone interdite : une trace qui survit au refus, un relevé qui part une fois.

Odoo 20 ne détourne ``registry.cursor()`` que pour ``HttpCase``
(odoo/tests/common.py:2615) : dans ce ``TransactionCase``, la trace part donc
par une vraie transaction séparée, validée pour de bon. Les tests la relisent
par une autre connexion — la preuve qu'elle a survécu à l'annulation de la
tentative — puis l'effacent par le même chemin.
"""
from unittest.mock import patch

import psycopg2

from odoo import api, fields
from odoo.exceptions import ValidationError
from odoo.fields import Command
from odoo.tests.common import TransactionCase, new_test_user, tagged

from odoo.addons.base.models.ir_mail_server import MailDeliveryException
from odoo.addons.mail.tests.common import MockEmail

from .common import create_zone_category

_PARAM = "wms_zone_constraint.refusal_recipient_ids"
_STOCK_MOVE_LOGGER = "odoo.addons.wms_zone_constraint.models.stock_move"
_REFUSAL_LOGGER = "odoo.addons.wms_zone_constraint.models.wms_zone_refusal"


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestZoneRefusal(MockEmail, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Catégories avec code, déclarées incompatibles par le mécanisme
        # générique : valables avec ou sans wms_onssa_ma, qui exige le code
        # des catégories et une catégorie sur tout produit stockable.
        cls.cat_fish = create_zone_category(
            cls.env, "Fish (refusal)", "TEST_REFUSAL_FISH"
        )
        cls.cat_produce = create_zone_category(
            cls.env, "Produce (refusal)", "TEST_REFUSAL_PRODUCE", cls.cat_fish
        )

        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.stock = warehouse.lot_stock_id
        cls.picking_type = warehouse.int_type_id
        cls.zone_produce = cls._zone("Zone Produce (refusal)", cls.cat_produce)
        # Libre au départ : les tests d'assignation et de validation la rendent
        # interdite une fois la ligne posée, pour que seul le contrôle de l'étape
        # la voie.
        cls.zone_later = cls._zone("Zone Later Forbidden (refusal)")

        cls.fish = cls.env["product.template"].create(
            {
                "name": "Fish (refusal)",
                "type": "consu",
                "is_storable": True,
                "tracking": "lot",
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                "wms_zone_category_id": cls.cat_fish.id,
            }
        ).product_variant_id
        cls.lot = cls.env["stock.lot"].create(
            {"name": "LOT-REFUSAL-1", "product_id": cls.fish.id}
        )
        cls.package = cls.env["stock.package"].create({"name": "PAL-REFUSAL-1"})
        cls.operator = new_test_user(
            cls.env, login="wms_refusal_operator", groups="stock.group_stock_user"
        )
        cls.manager = new_test_user(
            cls.env,
            login="wms_refusal_manager",
            groups="stock.group_stock_manager",
            email="manager.refusal@example.com",
        )

    @classmethod
    def _zone(cls, name, category=None):
        return cls.env["stock.location"].create(
            {
                "name": name,
                "location_id": cls.stock.location_id.id,
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": category.id if category else False,
            }
        )

    def setUp(self):
        super().setUp()
        self.addCleanup(self._delete_committed_refusals)

    # ── Outils ──────────────────────────────────────────────────────────

    def _committed_refusals(self):
        """Les traces de cet article validées, lues par une autre connexion."""
        with self.registry.cursor() as cr:
            env = api.Environment(cr, api.SUPERUSER_ID, {})
            return env["wms.zone.refusal"].search_read(
                [("product_id", "=", self.fish.id)], order="id"
            )

    def _delete_committed_refusals(self):
        with self.registry.cursor() as cr:
            env = api.Environment(cr, api.SUPERUSER_ID, {})
            env["wms.zone.refusal"].search([("product_id", "=", self.fish.id)]).unlink()

    def _expected_refusal(self, zone):
        """Le message d'aujourd'hui, mot pour mot."""
        return (
            f"Cannot move product '{self.fish.display_name}' (storage category: "
            f"{self.cat_fish.name}) into zone '{zone.display_name}' "
            f"(zone category: {zone.wms_zone_category_id.name}). "
            "These storage categories are incompatible."
        )

    def _picking(self, dest):
        return (
            self.env["stock.picking"]
            .with_user(self.operator)
            .create(
                {
                    "picking_type_id": self.picking_type.id,
                    "location_id": self.stock.id,
                    "location_dest_id": dest.id,
                }
            )
        )

    def _move_vals(self, picking, dest):
        return {
            "picking_id": picking.id,
            "product_id": self.fish.id,
            "product_uom_qty": 1.0,
            "uom_id": self.fish.uom_id.id,
            "location_id": self.stock.id,
            "location_dest_id": dest.id,
        }

    def _reserved_move(self):
        """Un mouvement réservé vers la zone encore libre, sur le lot et la palette."""
        self.env["stock.quant"]._update_available_quantity(
            self.fish, self.stock, 5.0, lot_id=self.lot
        )
        picking = self._picking(self.zone_later)
        move = (
            self.env["stock.move"]
            .with_user(self.operator)
            .create(self._move_vals(picking, self.zone_later))
        )
        move._action_confirm()
        move._action_assign()
        move.move_line_ids.result_package_id = self.package
        return move

    def _assert_recorded(self, refusal, zone, picking):
        """La trace dit qui, quand, quoi, d'où, vers où, et pourquoi."""
        self.assertTrue(refusal["refusal_date"])
        self.assertEqual(refusal["user_id"], self.operator.id)
        self.assertEqual(refusal["user_name"], self.operator.name)
        self.assertEqual(refusal["product_id"], self.fish.id)
        self.assertEqual(refusal["product_name"], self.fish.display_name)
        self.assertEqual(refusal["location_id"], self.stock.id)
        self.assertEqual(refusal["location_name"], self.stock.display_name)
        self.assertEqual(refusal["location_dest_id"], zone.id)
        self.assertEqual(refusal["location_dest_name"], zone.display_name)
        self.assertEqual(refusal["picking_name"], picking.name)
        self.assertEqual(refusal["company_id"], self.env.company.id)
        self.assertEqual(refusal["reason"], self._expected_refusal(zone))
        self.assertFalse(refusal["notified"])

    def _refusal(self, **values):
        """Une trace écrite dans la transaction du test, la seule que voit le relevé."""
        base = {
            "refusal_date": fields.Datetime.now(),
            "user_id": self.operator.id,
            "user_name": self.operator.name,
            "product_id": self.fish.id,
            "product_name": self.fish.display_name,
            "location_id": self.stock.id,
            "location_name": self.stock.display_name,
            "location_dest_id": self.zone_produce.id,
            "location_dest_name": self.zone_produce.display_name,
            "company_id": self.env.company.id,
            "reason": self._expected_refusal(self.zone_produce),
        }
        return self.env["wms.zone.refusal"].create(dict(base, **values))

    def _forget_other_refusals(self):
        """Écarte les traces que d'autres tests ont validées pour de bon."""
        self.env["wms.zone.refusal"].search([("notified", "=", False)]).notified = True

    # ── La trace ────────────────────────────────────────────────────────

    def test_log_refusal_writes_the_given_values_in_its_own_transaction(self):
        values = {
            "refusal_date": fields.Datetime.now(),
            "user_id": self.operator.id,
            "user_name": self.operator.name,
            "product_id": self.fish.id,
            "product_name": self.fish.display_name,
            "lot_name": "LOT-GIVEN",
            "pallet_name": "PAL-GIVEN",
            "location_id": self.stock.id,
            "location_name": self.stock.display_name,
            "location_dest_id": self.zone_produce.id,
            "location_dest_name": self.zone_produce.display_name,
            "picking_name": "WH/INT/GIVEN",
            "reason": "Refused for the test.",
        }
        refusal_id = self.env["wms.zone.refusal"]._wms_log_refusal(values)
        # Lue par une autre connexion : la trace est validée, hors de la
        # transaction du test qui, elle, ne l'est jamais.
        [refusal] = self._committed_refusals()
        self.assertEqual(refusal["id"], refusal_id)
        for name, value in values.items():
            self.assertEqual(refusal[name], value, name)
        self.assertFalse(refusal["notified"])

    def test_move_constraint_refusal_unchanged_and_recorded(self):
        picking = self._picking(self.zone_produce)
        with self.assertRaises(ValidationError) as caught:
            self.env["stock.move"].with_user(self.operator).create(
                self._move_vals(picking, self.zone_produce)
            )
        self.assertIs(type(caught.exception), ValidationError)
        self.assertEqual(
            str(caught.exception), self._expected_refusal(self.zone_produce)
        )
        # La tentative est annulée, sa trace demeure.
        self.assertFalse(picking.move_ids)
        [refusal] = self._committed_refusals()
        self._assert_recorded(refusal, self.zone_produce, picking)

    def test_assign_refusal_unchanged_and_recorded(self):
        move = self._reserved_move()
        self.zone_later.wms_zone_category_id = self.cat_produce
        with self.assertRaises(ValidationError) as caught:
            move._action_assign()
        self.assertIs(type(caught.exception), ValidationError)
        self.assertEqual(str(caught.exception), self._expected_refusal(self.zone_later))
        [refusal] = self._committed_refusals()
        self._assert_recorded(refusal, self.zone_later, move.picking_id)
        self.assertEqual(refusal["lot_name"], self.lot.name)
        self.assertEqual(refusal["pallet_name"], self.package.name)

    def test_done_refusal_unchanged_and_recorded(self):
        move = self._reserved_move()
        move.picked = True
        self.zone_later.wms_zone_category_id = self.cat_produce
        with self.assertRaises(ValidationError) as caught:
            move._action_done()
        self.assertIs(type(caught.exception), ValidationError)
        self.assertEqual(str(caught.exception), self._expected_refusal(self.zone_later))
        self.assertNotEqual(move.state, "done")
        [refusal] = self._committed_refusals()
        self._assert_recorded(refusal, self.zone_later, move.picking_id)
        self.assertEqual(refusal["lot_name"], self.lot.name)

    def test_move_line_constraint_refusal_unchanged_and_recorded(self):
        picking = self._picking(self.zone_later)
        move = (
            self.env["stock.move"]
            .with_user(self.operator)
            .create(self._move_vals(picking, self.zone_later))
        )
        with self.assertRaises(ValidationError) as caught:
            self.env["stock.move.line"].with_user(self.operator).create(
                {
                    "move_id": move.id,
                    "product_id": self.fish.id,
                    "uom_id": self.fish.uom_id.id,
                    "quantity": 1.0,
                    "lot_id": self.lot.id,
                    "result_package_id": self.package.id,
                    "location_id": self.stock.id,
                    "location_dest_id": self.zone_produce.id,
                }
            )
        self.assertIs(type(caught.exception), ValidationError)
        self.assertEqual(
            str(caught.exception), self._expected_refusal(self.zone_produce)
        )
        self.assertFalse(move.move_line_ids)
        [refusal] = self._committed_refusals()
        self._assert_recorded(refusal, self.zone_produce, picking)
        self.assertEqual(refusal["lot_name"], self.lot.name)
        self.assertEqual(refusal["pallet_name"], self.package.name)

    def test_logging_failure_keeps_the_original_refusal(self):
        picking = self._picking(self.zone_produce)
        cursor_down = psycopg2.OperationalError("connection pool exhausted")
        with (
            patch.object(self.registry, "cursor", side_effect=cursor_down),
            self.assertLogs(_STOCK_MOVE_LOGGER, "ERROR") as logs,
            self.assertRaises(ValidationError) as caught,
        ):
            self.env["stock.move"].with_user(self.operator).create(
                self._move_vals(picking, self.zone_produce)
            )
        self.assertIs(type(caught.exception), ValidationError)
        self.assertEqual(
            str(caught.exception), self._expected_refusal(self.zone_produce)
        )
        self.assertIs(logs.records[0].exc_info[1], cursor_down)
        self.assertFalse(self._committed_refusals())

    # ── Le relevé ───────────────────────────────────────────────────────

    def test_digest_sends_each_refusal_once_to_the_setting(self):
        Refusal = self.env["wms.zone.refusal"]
        self._forget_other_refusals()
        self.env["ir.config_parameter"].set_str(_PARAM, str(self.manager.partner_id.id))
        first = self._refusal(picking_name="WH/INT/REF1")
        second = self._refusal(picking_name="WH/INT/REF2", lot_name="LOT-B")

        with self.mock_mail_gateway():
            mail = Refusal._cron_wms_refusal_digest()
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail.state, "sent")
        self.assertEqual(mail.recipient_ids, self.manager.partner_id)
        self.assertIn("WH/INT/REF1", mail.body_html)
        self.assertIn("WH/INT/REF2", mail.body_html)
        self.assertIn("LOT-B", mail.body_html)
        self.assertTrue(first.notified)
        self.assertTrue(second.notified)

        self.assertFalse(Refusal._cron_wms_refusal_digest(), "nothing new, no digest")

        third = self._refusal(picking_name="WH/INT/REF3")
        with self.mock_mail_gateway():
            mail = Refusal._cron_wms_refusal_digest()
        self.assertIn("WH/INT/REF3", mail.body_html)
        self.assertNotIn("WH/INT/REF1", mail.body_html)
        self.assertTrue(third.notified)

    def test_digest_that_fails_to_leave_keeps_its_refusals(self):
        """Un relevé dont l'envoi échoue ne marque rien : le suivant reprend tout."""
        Refusal = self.env["wms.zone.refusal"]
        self._forget_other_refusals()
        self.env["ir.config_parameter"].set_str(_PARAM, str(self.manager.partner_id.id))
        refusal = self._refusal(picking_name="WH/INT/REF6")

        def _delivery_fails(*args, **kwargs):
            raise MailDeliveryException("Serveur de courriel injoignable")

        with self.mock_mail_gateway():
            self.send_email_mocked.side_effect = _delivery_fails
            failed = Refusal._cron_wms_refusal_digest()
        self.assertEqual(failed.state, "exception")
        self.assertFalse(refusal.notified)

        with self.mock_mail_gateway():
            mail = Refusal._cron_wms_refusal_digest()
        self.assertNotEqual(mail, failed)
        self.assertEqual(mail.state, "sent")
        self.assertIn("WH/INT/REF6", mail.body_html)
        self.assertTrue(refusal.notified)

    def test_digest_without_setting_goes_to_the_company(self):
        self._forget_other_refusals()
        self.env["ir.config_parameter"].set_str(_PARAM, "")
        self._refusal(picking_name="WH/INT/REF4")
        mail = self.env["wms.zone.refusal"]._cron_wms_refusal_digest()
        self.assertEqual(mail.recipient_ids, self.env.company.partner_id)

    def test_each_company_receives_only_its_own_refusals(self):
        """La tâche planifiée voit les refus de toutes les sociétés : un relevé
        par société, aux seuls destinataires réglés autorisés sur elle, et
        chacun ne marque que les siens."""
        Refusal = self.env["wms.zone.refusal"]
        self._forget_other_refusals()
        company_a = self.env.company
        company_b = self.env["res.company"].create(
            {"name": "Société B (refus)", "email": "societe-b.refus@example.com"}
        )
        manager_a = new_test_user(
            self.env,
            login="wms_refusal_manager_a_only",
            groups="stock.group_stock_manager",
            email="manager.a.refusal@example.com",
            company_id=company_a.id,
            company_ids=[Command.set(company_a.ids)],
        )
        self.env["ir.config_parameter"].set_str(_PARAM, str(manager_a.partner_id.id))
        refusal_a = self._refusal(picking_name="WH/INT/REF-A")
        refusal_b = self._refusal(
            picking_name="WH/INT/REF-B-SECRET", company_id=company_b.id
        )

        with self.mock_mail_gateway():
            mails = Refusal._cron_wms_refusal_digest()

        self.assertEqual(len(mails), 2, "un relevé par société")
        mail_a = mails.filtered(lambda mail: "WH/INT/REF-A" in mail.body_html)
        mail_b = mails - mail_a
        self.assertEqual(mail_a.recipient_ids, manager_a.partner_id)
        self.assertNotIn("WH/INT/REF-B-SECRET", mail_a.body_html)
        self.assertIn("WH/INT/REF-B-SECRET", mail_b.body_html)
        self.assertNotIn(manager_a.partner_id, mail_b.recipient_ids)
        self.assertEqual(mail_b.recipient_ids, company_b.partner_id)
        self.assertTrue(refusal_a.notified)
        self.assertTrue(refusal_b.notified)

    def test_a_refusal_of_a_vanished_company_goes_to_no_other(self):
        """La société d'un refus n'existe plus : il ne part pas dans le relevé
        de la société de la tâche, il reste non signalé, journalisé."""
        Refusal = self.env["wms.zone.refusal"]
        self._forget_other_refusals()
        self.env["ir.config_parameter"].set_str(_PARAM, str(self.manager.partner_id.id))
        self.env.cr.execute("SELECT COALESCE(MAX(id), 0) + 1000 FROM res_company")
        vanished_id = self.env.cr.fetchone()[0]
        orphan = self._refusal(picking_name="WH/INT/REF-ORPHAN", company_id=vanished_id)
        legacy = self._refusal(picking_name="WH/INT/REF-LEGACY", company_id=0)

        with self.mock_mail_gateway(), self.assertLogs(_REFUSAL_LOGGER, "WARNING"):
            mails = Refusal._cron_wms_refusal_digest()

        self.assertEqual(len(mails), 1)
        self.assertIn("WH/INT/REF-LEGACY", mails.body_html)
        self.assertNotIn("WH/INT/REF-ORPHAN", mails.body_html)
        self.assertTrue(legacy.notified)
        self.assertFalse(orphan.notified)

    def test_a_failed_digest_keeps_only_its_company_refusals(self):
        """L'échec du relevé d'une société ne marque rien chez elle, et
        n'empêche pas l'autre de partir."""
        Refusal = self.env["wms.zone.refusal"]
        self._forget_other_refusals()
        company_b = self.env["res.company"].create(
            {"name": "Société B (échec)", "email": "societe-b.echec@example.com"}
        )
        # Le gestionnaire de A seule reçoit A ; B part au contact de B.
        self.env["ir.config_parameter"].set_str(_PARAM, str(self.manager.partner_id.id))
        self.assertNotIn(company_b, self.manager.company_ids)
        refusal_a = self._refusal(picking_name="WH/INT/REF-A2")
        refusal_b = self._refusal(picking_name="WH/INT/REF-B2", company_id=company_b.id)

        with self.mock_mail_gateway():
            send_current = self.send_email_mocked.side_effect

            def _b_fails(model, message, **kwargs):
                if "societe-b.echec@example.com" in (message["To"] or ""):
                    raise MailDeliveryException("Serveur de courriel injoignable")
                return send_current(model, message, **kwargs)

            self.send_email_mocked.side_effect = _b_fails
            Refusal._cron_wms_refusal_digest()
        self.assertTrue(refusal_a.notified)
        self.assertFalse(refusal_b.notified)

    # ── Le réglage ──────────────────────────────────────────────────────

    def test_setting_round_trip(self):
        Settings = self.env["res.config.settings"]
        manager_partner = self.manager.partner_id
        Settings.create(
            {"wms_zone_refusal_recipient_ids": [Command.set(manager_partner.ids)]}
        ).set_values()
        self.assertEqual(
            self.env["ir.config_parameter"].get_str(_PARAM), str(manager_partner.id)
        )
        self.assertEqual(
            Settings.create({}).wms_zone_refusal_recipient_ids, manager_partner
        )
        views = Settings.get_views([(False, "form")])["views"]
        self.assertIn('name="wms_zone_refusal_recipient_ids"', views["form"]["arch"])

    def test_external_partner_refused_on_save_and_skipped_when_stored(self):
        portal = new_test_user(
            self.env, login="wms_refusal_portal", groups="base.group_portal"
        )
        contact = self.env["res.partner"].create(
            {"name": "Contact without user (refusal)"}
        )
        # Un contact à la fois d'un utilisateur interne et d'un utilisateur du
        # portail : le relevé partirait aussi à l'accès du portail.
        mixed = new_test_user(
            self.env, login="wms_refusal_mixed", groups="stock.group_stock_user"
        ).partner_id
        self.env["res.users"].create(
            {
                "name": "Mixed portal (refusal)",
                "login": "wms_refusal_mixed_portal",
                "partner_id": mixed.id,
                "group_ids": [Command.set(self.env.ref("base.group_portal").ids)],
            }
        )
        self.assertEqual(sorted(mixed.user_ids.mapped("share")), [False, True])
        for outsider in (portal.partner_id, contact, mixed):
            with self.assertRaises(ValidationError):
                self.env["res.config.settings"].create(
                    {"wms_zone_refusal_recipient_ids": [Command.set(outsider.ids)]}
                )
        stored = ",".join(
            str(partner.id)
            for partner in (portal.partner_id, contact, mixed, self.manager.partner_id)
        )
        self.env["ir.config_parameter"].set_str(_PARAM, stored)
        with self.assertLogs(_REFUSAL_LOGGER, "WARNING"):
            recipients = self.env["wms.zone.refusal"]._wms_refusal_recipients()
        self.assertEqual(recipients, self.manager.partner_id)

    # ── Les droits ──────────────────────────────────────────────────────

    def test_stock_managers_read_the_list_and_change_nothing(self):
        refusal = self._refusal(picking_name="WH/INT/REF5")
        as_manager = refusal.with_user(self.manager)
        self.assertEqual(as_manager.picking_name, "WH/INT/REF5")
        for operation in ("create", "write", "unlink"):
            self.assertFalse(as_manager.has_access(operation), operation)
        self.assertFalse(refusal.with_user(self.operator).has_access("read"))

    def test_a_manager_of_another_company_sees_none_of_its_refusals(self):
        refusal = self._refusal(picking_name="WH/INT/REF7")
        other = self.env["res.company"].create({"name": "Autre société (refus)"})
        outsider = new_test_user(
            self.env,
            login="wms_refusal_other_manager",
            groups="stock.group_stock_manager",
            company_id=other.id,
            company_ids=[Command.set(other.ids)],
        )
        Refusal = self.env["wms.zone.refusal"]
        self.assertFalse(
            Refusal.with_user(outsider).search([("id", "=", refusal.id)])
        )
        self.assertEqual(
            Refusal.with_user(self.manager).search([("id", "=", refusal.id)]), refusal
        )
        arch = (
            self.env["wms.zone.refusal"]
            .with_user(self.manager)
            .get_views([(False, "list")])["views"]["list"]["arch"]
        )
        self.assertIn('name="user_name"', arch)
