# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les destinataires de l'alerte DLC, réglés dans les paramètres d'Inventaire.

Décision du 9 octobre 2026 : chaque alerte reçoit ses destinataires dans les
réglages, renseignés à la mise en service. Rempli, le réglage remplace le
contact de l'entrepôt ; vide, ou sans contact interne valable, l'alerte part
comme avant. L'activité « Alerte DLC » garde son responsable.
"""

from datetime import timedelta

from lxml import etree

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user

from .test_wms_stock_snapshot import SnapshotFixtureMixin, _wms_category_vals

# La clé brute, telle que la lit la vérification de mise en service.
RECIPIENTS_KEY = "wms_stock_snapshot.dlc_recipient_ids"
LOGGER = "odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot"


class TestDlcAlertRecipients(SnapshotFixtureMixin, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()
        cls.product_dlc = cls.env["product.product"].create(
            {
                "name": "Article DLC destinataires",
                "type": "consu",
                "tracking": "lot",
                "use_expiration_date": True,
                "categ_id": cls.product.categ_id.id,
                **_wms_category_vals(cls.env, xmlid="wms_onssa_ma.cat_paoa_04"),
            }
        )
        cls.planner = new_test_user(
            cls.env,
            login="planificateur_dlc",
            email="planificateur.dlc@example.com",
            groups="stock.group_stock_user",
        )

    def _set_recipients(self, partners):
        self.env["ir.config_parameter"].sudo().set_str(
            RECIPIENTS_KEY, ",".join(str(partner_id) for partner_id in partners.ids)
        )

    def _warehouse(self):
        return self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )

    def _today_recipient(self):
        """Le destinataire d'avant le réglage, recalculé ici à part."""
        return self._warehouse().partner_id or self.env.company.partner_id

    def _outsiders(self):
        """Un contact du portail, un contact sans utilisateur, et un contact
        qu'un utilisateur interne partage avec un utilisateur du portail."""
        portal = new_test_user(
            self.env, login="portail_alerte_dlc", groups="base.group_portal"
        )
        shared = new_test_user(
            self.env, login="interne_partage_dlc", groups="base.group_user"
        )
        new_test_user(
            self.env,
            login="portail_partage_dlc",
            groups="base.group_portal",
            partner_id=shared.partner_id.id,
        )
        lone = self.env["res.partner"].create(
            {"name": "Contact sans utilisateur", "email": "sans.compte@example.com"}
        )
        return portal.partner_id | lone | shared.partner_id

    def _lot(self, name):
        return self.env["stock.lot"].create(
            {
                "name": name,
                "product_id": self.product_dlc.id,
                "company_id": self.env.company.id,
                "expiration_date": fields.Datetime.now() + timedelta(days=2),
            }
        )

    def _alert_mail(self, lot):
        self.Snapshot.action_run_dlc_alert()
        mail = self.env["mail.mail"].search(
            [("model", "=", "stock.lot"), ("res_id", "=", lot.id)]
        )
        self.assertEqual(len(mail), 1, "un courriel par lot")
        return mail

    def test_the_setting_replaces_the_warehouse_contact(self):
        self._set_recipients(self.planner.partner_id)
        mail = self._alert_mail(self._lot("LOT-DLC-REGLE"))
        self.assertEqual(mail.recipient_ids, self.planner.partner_id)

    def test_the_activity_keeps_its_responsible(self):
        """Le réglage change le courriel, pas le responsable de l'activité."""
        responsible = self._today_recipient().user_ids[:1] or self.env.user
        self._set_recipients(self.planner.partner_id)
        lot = self._lot("LOT-DLC-ACTIVITE")
        self.Snapshot.action_run_dlc_alert()
        activity = self.env["mail.activity"].search(
            [("res_model", "=", "stock.lot"), ("res_id", "=", lot.id)]
        )
        self.assertEqual(activity.user_id, responsible)

    def test_an_empty_setting_keeps_the_warehouse_contact(self):
        self._warehouse().partner_id = self.env["res.partner"].create(
            {"name": "Contact de l'entrepôt", "email": "entrepot.dlc@example.com"}
        )
        self._set_recipients(self.env["res.partner"])
        mail = self._alert_mail(self._lot("LOT-DLC-VIDE"))
        self.assertEqual(mail.recipient_ids, self._warehouse().partner_id)

    def test_without_warehouse_contact_the_company_receives_it(self):
        self._warehouse().partner_id = False
        self._set_recipients(self.env["res.partner"])
        mail = self._alert_mail(self._lot("LOT-DLC-SOCIETE"))
        self.assertEqual(mail.recipient_ids, self.env.company.partner_id)

    def test_the_settings_refuse_a_contact_outside_the_company(self):
        for outsider in self._outsiders():
            with self.subTest(contact=outsider.name), self.assertRaises(
                ValidationError
            ):
                self.env["res.config.settings"].create(
                    {"wms_dlc_recipient_ids": [(6, 0, outsider.ids)]}
                )

    def test_a_stored_outsider_is_skipped_with_a_warning(self):
        outsiders = self._outsiders()
        self._set_recipients(outsiders | self.planner.partner_id)
        lot = self._lot("LOT-DLC-EXTERNE")
        with self.assertLogs(LOGGER, "WARNING") as logs:
            mail = self._alert_mail(lot)
        self.assertEqual(mail.recipient_ids, self.planner.partner_id)
        for outsider in outsiders:
            self.assertIn(outsider.name, "\n".join(logs.output))

    def test_a_setting_without_internal_contact_keeps_the_warehouse_contact(self):
        self._set_recipients(self._outsiders())
        lot = self._lot("LOT-DLC-SANS-INTERNE")
        with self.assertLogs(LOGGER, "WARNING"):
            mail = self._alert_mail(lot)
        self.assertEqual(mail.recipient_ids, self._today_recipient())

    def test_the_inventory_settings_show_the_recipients(self):
        arch = etree.fromstring(
            self.env["res.config.settings"].get_view(view_type="form")["arch"]
        )
        self.assertTrue(
            arch.xpath("//app[@name='stock']//field[@name='wms_dlc_recipient_ids']"),
            "le réglage figure dans les paramètres d'Inventaire",
        )
        form = Form(self.env["res.config.settings"])
        form.wms_dlc_recipient_ids.add(self.planner.partner_id)
        form.save().execute()
        self.assertEqual(
            self.env["ir.config_parameter"].sudo().get_str(RECIPIENTS_KEY),
            str(self.planner.partner_id.id),
        )
        self.assertEqual(
            self.env["res.config.settings"].create({}).wms_dlc_recipient_ids,
            self.planner.partner_id,
        )
