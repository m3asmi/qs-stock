# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Les tâches planifiées du relevé travaillent pour chaque société.

Une tâche tourne sous OdooBot, sans sociétés autorisées dans son contexte :
``env.company`` y est la société principale de cet utilisateur. Les relevés
quotidien et mensuel et l'alerte de seuil ne travaillaient que pour elle ; une
deuxième société n'avait ni relevé ni alerte.
"""
from datetime import timedelta
from unittest import SkipTest

from odoo import Command, fields
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged

from .test_wms_stock_snapshot import SnapshotFixtureMixin, _wms_category_vals


def run_as_cron(env, xmlid):
    """Comme le planificateur : l'utilisateur de la tâche, sans contexte."""
    cron = env.ref(xmlid)
    cron_env = env(user=cron.user_id.id, context={})
    return cron_env["ir.actions.server"].browse(cron.ir_actions_server_id.id).run()


@tagged("post_install", "-at_install")
class TestSnapshotCronsPerCompany(SnapshotFixtureMixin, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()
        cls.Snapshot = cls.env["wms.stock.snapshot"]
        cls.Mail = cls.env["mail.mail"]
        cls.Params = cls.env["ir.config_parameter"].sudo()
        cls.company_a = cls.env["res.company"].create({"name": "Relevé société A"})
        cls.company_b = cls.env["res.company"].create({"name": "Relevé société B"})
        cls.env.user.company_ids = [Command.link(cls.company_a.id), Command.link(cls.company_b.id)]

    def _receive(self, company, qty, done_at=None):
        """Une entrée faite dans le stock de ``company``, au nom du client.

        Un mouvement sans opération : le relevé ne lit que les lignes faites,
        et les gardes de validation d'une réception ne sont pas l'objet ici.
        """
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
        move = self.env["stock.move"].with_company(company).create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": qty,
                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": warehouse.lot_stock_id.id,
                "company_id": company.id,
            }
        )
        move._action_confirm()
        move.quantity = qty
        move.move_line_ids.owner_id = self.owner
        move.picked = True
        move._action_done()
        if done_at:
            move.move_line_ids.write({"date": done_at})
        return move

    def _rows(self, company, snapshot_type):
        return self.Snapshot.search(
            [
                ("owner_id", "=", self.owner.id),
                ("company_id", "=", company.id),
                ("snapshot_type", "=", snapshot_type),
            ]
        )

    def test_daily_cron_snapshots_every_company(self):
        self._receive(self.company_a, 3.0)
        self._receive(self.company_b, 7.0)

        run_as_cron(self.env, "wms_stock_snapshot.ir_cron_wms_snapshot_daily")

        self.assertEqual(sum(self._rows(self.company_a, "daily").mapped("qty")), 3.0)
        self.assertEqual(sum(self._rows(self.company_b, "daily").mapped("qty")), 7.0)

    def test_monthly_cron_snapshots_every_company(self):
        month_end = self.Snapshot._wms_monthly_snapshot_date()
        done_at = fields.Datetime.to_datetime(month_end) - timedelta(days=3)
        self._receive(self.company_a, 3.0, done_at)
        self._receive(self.company_b, 7.0, done_at)

        run_as_cron(self.env, "wms_stock_snapshot.ir_cron_wms_snapshot_monthly")

        rows_b = self._rows(self.company_b, "monthly")
        self.assertEqual(rows_b.mapped("date"), [month_end])
        self.assertEqual(sum(rows_b.mapped("qty")), 7.0)
        self.assertEqual(sum(self._rows(self.company_a, "monthly").mapped("qty")), 3.0)

    def test_daily_cron_twice_adds_nothing(self):
        self._receive(self.company_b, 7.0)
        run_as_cron(self.env, "wms_stock_snapshot.ir_cron_wms_snapshot_daily")
        first = self._rows(self.company_b, "daily")
        self.assertTrue(first)

        run_as_cron(self.env, "wms_stock_snapshot.ir_cron_wms_snapshot_daily")

        self.assertEqual(self._rows(self.company_b, "daily"), first)

    def test_manager_reaches_only_his_companies(self):
        self._receive(self.company_a, 3.0)
        self._receive(self.company_b, 7.0)
        manager = new_test_user(
            self.env,
            login="releve_gestionnaire_a",
            groups="stock.group_stock_manager",
            company_id=self.company_a.id,
            company_ids=[Command.set(self.company_a.ids)],
        )

        self.Snapshot.with_user(manager).with_context(
            allowed_company_ids=self.company_a.ids
        ).action_run_daily_snapshot()

        self.assertTrue(self._rows(self.company_a, "daily"))
        self.assertFalse(self._rows(self.company_b, "daily"))


@tagged("post_install", "-at_install")
class TestThresholdAlertPerCompany(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if "wms.tariff.config" not in cls.env or "wms.pallet" not in cls.env:
            raise SkipTest("wms_3pl_billing n'est pas installé")
        cls.Snapshot = cls.env["wms.stock.snapshot"]
        cls.Mail = cls.env["mail.mail"]
        cls.Params = cls.env["ir.config_parameter"].sudo()
        cls.company_a = cls.env["res.company"].create({"name": "Seuil société A"})
        cls.company_b = cls.env["res.company"].create({"name": "Seuil société B"})
        cls.env.user.company_ids = [Command.link(cls.company_a.id), Command.link(cls.company_b.id)]
        cls.owner = cls.env["res.partner"].create({"name": "Client au forfait des deux sociétés"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article seuil sociétés",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        for company in (cls.company_a, cls.company_b):
            cls._forfait(company, threshold=1)
            cls._store(company, 3)

    @classmethod
    def _forfait(cls, company, threshold):
        contract = cls.env["contract.contract"].create(
            {
                "name": f"Forfait {company.name}",
                "partner_id": cls.owner.id,
                "company_id": company.id,
                "date_start": fields.Date.today() - timedelta(days=30),
            }
        )
        cls.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "forfait",
                "forfait_threshold": threshold,
            }
        ).action_validate()

    @classmethod
    def _store(cls, company, count):
        location = cls.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        ).lot_stock_id
        packages = cls.env["stock.package"].with_company(company).create(
            [{"name": f"PACK-SEUIL-{company.id}-{i}"} for i in range(count)]
        )
        cls.env["stock.quant"].with_company(company).create(
            [
                {
                    "product_id": cls.product.id,
                    "location_id": location.id,
                    "quantity": 1.0,
                    "package_id": package.id,
                }
                for package in packages
            ]
        )
        now = fields.Datetime.now()
        cls.env["wms.pallet"].with_company(company).create(
            [
                {
                    "owner_id": cls.owner.id,
                    "product_id": cls.product.id,
                    "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "carton_qty": 1,
                    "package_id": package.id,
                    "reception_datetime": now - timedelta(seconds=count - i),
                    "declared_value": 100.0,
                    "state": "stored",
                    "company_id": company.id,
                }
                for i, package in enumerate(packages)
            ]
        )

    def _alerts(self):
        return self.Mail.search(
            [("model", "=", "res.partner"), ("res_id", "=", self.owner.id)]
        )

    def test_each_company_alerts_its_overrun(self):
        run_as_cron(self.env, "wms_stock_snapshot.ir_cron_wms_threshold_alert_daily")

        subjects = self._alerts().mapped("subject")
        self.assertEqual(len(subjects), 2, subjects)
        self.assertTrue(any(self.company_a.name in subject for subject in subjects))
        self.assertTrue(any(self.company_b.name in subject for subject in subjects))

    def test_second_run_the_same_day_sends_nothing(self):
        run_as_cron(self.env, "wms_stock_snapshot.ir_cron_wms_threshold_alert_daily")
        before = self._alerts()
        self.assertEqual(len(before), 2)

        run_as_cron(self.env, "wms_stock_snapshot.ir_cron_wms_threshold_alert_daily")

        self.assertEqual(self._alerts(), before)

    def test_recipients_are_those_allowed_on_the_company(self):
        user_a = new_test_user(
            self.env,
            login="seuil_direction_a",
            email="direction.a@example.com",
            company_id=self.company_a.id,
            company_ids=[Command.set(self.company_a.ids)],
        )
        user_b = new_test_user(
            self.env,
            login="seuil_direction_b",
            email="direction.b@example.com",
            company_id=self.company_b.id,
            company_ids=[Command.set(self.company_b.ids)],
        )
        self.Params.set_str(
            self.Snapshot.ALERT_RECIPIENTS_PARAM,
            f"{user_a.partner_id.id},{user_b.partner_id.id}",
        )

        run_as_cron(self.env, "wms_stock_snapshot.ir_cron_wms_threshold_alert_daily")

        self.assertEqual(len(self._alerts()), 2)
        for mail in self._alerts():
            if self.company_b.name in mail.subject:
                self.assertEqual(mail.recipient_ids, user_b.partner_id)
            else:
                self.assertEqual(mail.recipient_ids, user_a.partner_id)
