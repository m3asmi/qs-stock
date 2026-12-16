# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les éditions et courriels remis au client parlent sa langue et son heure.

Une date ISO, une heure UTC ou le nom de la société de l'administrateur ne
sont pas des erreurs de calcul, mais le client les lit : une expédition de
00:30 au Maroc le 1er du mois tombait dans le mois précédent.
"""
import io
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import openpyxl

from odoo.exceptions import AccessError
from odoo.service.model import call_kw
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user

from .test_carrier_note import _wms_category_vals

TZ = "Africa/Casablanca"
# 00:30 le 1er septembre 2026 à Casablanca, alors à UTC+1 (le fuseau du Maroc
# repasse à UTC+0 pendant le ramadan et, selon tzdata, à d'autres dates).
SHIPPED_UTC = datetime(2026, 8, 31, 23, 30)
SHIPPED_LOCAL = datetime(2026, 9, 1, 0, 30)


def _xlsx_values(content):
    sheet = openpyxl.load_workbook(io.BytesIO(content)).active
    return [cell.value for row in sheet.iter_rows() for cell in row]


@tagged("post_install", "-at_install", "wms_reports")
class TestReportsDisplay(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env.company.partner_id.tz = TZ
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Affichage", "is_company": True, "lang": "fr_FR"}
        )
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.location_stock = cls.warehouse.lot_stock_id
        cls.location_customer = cls.env.ref("stock.stock_location_customers")
        cls.picking_type_out = cls.warehouse.out_type_id
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article Affichage",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )

    def _report(self, xmlid, data):
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            xmlid, [], data=data
        )
        return html.decode()

    def _xlsx(self, report_model, wizard_model, data):
        content, _fmt = (
            self.env[report_model]
            .with_context(active_model=wizard_model)
            .create_xlsx_report([], data)
        )
        return _xlsx_values(content)

    def _shipped_line(self):
        """Une ligne expédiée à 00:30 heure du Maroc le 1er septembre 2026."""
        self.assertEqual(
            SHIPPED_UTC.replace(tzinfo=UTC).astimezone(ZoneInfo(TZ)).replace(tzinfo=None),
            SHIPPED_LOCAL,
            "précondition : Casablanca à UTC+1 ce jour-là",
        )
        package = self.env["stock.package"].create({"name": "PACK-AFFICHAGE"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.location_stock.id,
                "quantity": 5,
                "package_id": package.id,
            }
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "carton_qty": 5,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
            }
        )
        pallet.state = "stored"
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_customer.id,
            }
        )
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 5,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_customer.id,
            }
        )
        line = self.env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_customer.id,
                "package_id": package.id,
                "quantity": 5,
            }
        )
        # L'état forcé, comme test_task084 : valider ferait intervenir les
        # gardes des modules frères, hors sujet ici. La date de la ligne est
        # celle de son mouvement (champ lié en 20.0).
        picking.move_ids.write({"state": "done", "date": SHIPPED_UTC})
        picking.write({"state": "done"})
        return line

    # ── Stock par client ─────────────────────────────────────────────────

    def test_stock_report_prints_its_date_in_the_client_language(self):
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date": "2026-01-15",
        }
        html = self._report("wms_reports.action_report_wms_stock_by_client", data)
        self.assertIn("15/01/2026", html)
        self.assertNotIn("2026-01-15", html)

        values = self._xlsx(
            "report.wms_reports.report_wms_stock_by_client",
            "wms.report.stock.wizard",
            data,
        )
        dates = {value.date() for value in values if isinstance(value, datetime)}
        self.assertIn(datetime(2026, 1, 15).date(), dates)
        texts = [value for value in values if isinstance(value, str)]
        self.assertFalse([text for text in texts if "2026-01-15" in text])

    # ── Expéditions par client ───────────────────────────────────────────

    def test_shipment_period_is_the_local_day(self):
        line = self._shipped_line()
        report = self.env["report.wms_reports.report_wms_expedition_by_client"]

        september_first = report._get_expedition_moves(
            self.owner.id, "2026-09-01", "2026-09-01"
        )
        august_last = report._get_expedition_moves(
            self.owner.id, "2026-08-31", "2026-08-31"
        )

        self.assertIn(line, september_first)
        self.assertNotIn(line, august_last)

    def test_shipment_report_prints_local_time_in_the_client_language(self):
        self._shipped_line()
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date_from": "2026-09-01",
            "date_to": "2026-09-01",
        }

        html = self._report(
            "wms_reports.action_report_wms_expedition_by_client", data
        )
        self.assertIn("01/09/2026 00:30", html)
        self.assertNotIn("2026-08-31", html)
        self.assertNotIn("2026-09-01", html)

        values = self._xlsx(
            "report.wms_reports.report_wms_expedition_by_client",
            "wms.report.expedition.wizard",
            data,
        )
        self.assertIn(SHIPPED_LOCAL, values)
        self.assertIn(datetime(2026, 9, 1), values)
        texts = [value for value in values if isinstance(value, str)]
        self.assertFalse([text for text in texts if "2026-" in text])

    def test_shipment_report_follows_the_client_timezone_first(self):
        """Un client à Paris lit son heure de Paris, pas celle de l'entrepôt."""
        self.owner.tz = "Europe/Paris"
        line = self._shipped_line()
        paris = (
            SHIPPED_UTC.replace(tzinfo=UTC)
            .astimezone(ZoneInfo("Europe/Paris"))
            .replace(tzinfo=None)
        )
        self.assertNotEqual(paris, SHIPPED_LOCAL, "précondition : deux heures locales")
        report = self.env["report.wms_reports.report_wms_expedition_by_client"]
        self.assertIn(
            line,
            report._get_expedition_moves(
                self.owner.id, paris.date().isoformat(), paris.date().isoformat()
            ),
        )

        html = self._report(
            "wms_reports.action_report_wms_expedition_by_client",
            {
                "owner_id": self.owner.id,
                "owner_name": self.owner.name,
                "date_from": "2026-09-01",
                "date_to": "2026-09-01",
            },
        )
        self.assertIn(paris.strftime("%d/%m/%Y %H:%M"), html)
        self.assertNotIn(SHIPPED_LOCAL.strftime("%d/%m/%Y %H:%M"), html)


@tagged("post_install", "-at_install", "wms_reports")
class TestClientReportMailDisplay(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.Mailer = cls.env["wms.client.report.mailer"]
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article Courriel Client",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.company_b = cls.env["res.company"].create(
            {"name": "Entrepôt Société B", "email": "societe-b@example.com"}
        )

    def _owner_with_stock(self, name, company, owner=None):
        owner = owner or self.env["res.partner"].create(
            {"name": name, "email": f"{name.lower().replace(' ', '.')}@example.com",
             "lang": "fr_FR"}
        )
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
        env = self.env(context=dict(self.env.context, allowed_company_ids=company.ids))
        package = env["stock.package"].create({"name": f"PK-{name}"})
        env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": warehouse.lot_stock_id.id,
                "quantity": 10,
                "package_id": package.id,
                "owner_id": owner.id,
            }
        )
        pallet = env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": self.product.id,
                "carton_qty": 10,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
                "company_id": company.id,
            }
        )
        pallet.state = "stored"
        return owner

    def _mail(self, owner):
        return self.env["mail.mail"].search(
            [("model", "=", "res.partner"), ("res_id", "=", owner.id)]
        )

    def test_monthly_mail_prints_its_date_in_the_client_language(self):
        owner = self._owner_with_stock("Client Date", self.env.company)

        self.Mailer._wms_send_monthly_client_reports(date(2026, 6, 30))

        mail = self._mail(owner)
        self.assertEqual(len(mail), 1)
        self.assertIn("30/06/2026", mail.subject)
        self.assertIn("30/06/2026", mail.body_html)
        self.assertNotIn("2026-06-30", mail.subject)
        self.assertNotIn("2026-06-30", mail.body_html)

    def test_only_the_cron_or_an_administrator_sends_the_reports(self):
        """Un responsable de stock qui appelle l'envoi en RPC, avec ou sans
        date, n'écrit à aucun client : l'envoi est un acte de la tâche
        planifiée, daté par le serveur."""
        owner = self._owner_with_stock("Client RPC", self.env.company)
        company = self.env.company
        manager = new_test_user(
            self.env,
            "rapport_client_responsable",
            groups="base.group_user,stock.group_stock_manager",
            company_id=company.id,
            company_ids=[(6, 0, company.ids)],
        )
        env = self.env(
            user=manager.id, context={"allowed_company_ids": company.ids}
        )
        # Sans date : refusé. Avec une date : l'envoi n'en prend plus.
        for kwargs, error in (
            ({}, AccessError),
            ({"report_date": "2020-01-31"}, TypeError),
        ):
            with self.assertRaises(error):
                call_kw(
                    env["wms.client.report.mailer"],
                    "action_send_monthly_client_reports",
                    [],
                    dict(kwargs, context={"allowed_company_ids": company.ids}),
                )
        self.assertFalse(self._mail(owner))
        # La tâche planifiée tourne en superutilisateur : elle envoie.
        self.assertEqual(self.Mailer.action_send_monthly_client_reports(), 1)
        self.assertEqual(len(self._mail(owner)), 1)

    def test_a_copy_goes_only_to_users_of_the_sending_company(self):
        """L'envoi vaut pour la société courante (A) : un employé de la seule
        société B ne voit pas le stock des clients de A, ni un contact
        rattaché à B."""
        main = self.env.company
        both = self.company_b | main

        def internal_user(login, companies):
            return self.env["res.users"].create(
                {
                    "name": login,
                    "login": login,
                    "email": f"{login}@example.com",
                    "company_id": companies[0].id,
                    "company_ids": [(6, 0, companies.ids)],
                    "group_ids": [(6, 0, [self.env.ref("base.group_user").id])],
                }
            ).partner_id

        only_a = internal_user("copie_societe_a", main)
        only_b = internal_user("copie_societe_b", self.company_b)
        a_and_b = internal_user("copie_deux_societes", both)
        # Un contact partagé par un utilisateur de A et un de B seule.
        shared_ab = internal_user("copie_partage_a", main)
        shared_ab.company_id = False
        self.env["res.users"].create(
            {
                "name": "copie_partage_b",
                "login": "copie_partage_b",
                "partner_id": shared_ab.id,
                "company_id": self.company_b.id,
                "company_ids": [(6, 0, self.company_b.ids)],
                "group_ids": [(6, 0, [self.env.ref("base.group_user").id])],
            }
        )
        # Des contacts sans utilisateur : une boîte partagée sans société la
        # reçoit ; un contact rattaché à B, non.
        shared = self.env["res.partner"].create(
            {"name": "Boîte partagée", "email": "partagee@example.com"}
        )
        contact_b = self.env["res.partner"].create(
            {
                "name": "Contact société B",
                "email": "contact-b@example.com",
                "company_id": self.company_b.id,
            }
        )
        self.env["ir.config_parameter"].sudo().set_str(
            self.Mailer.COPY_RECIPIENTS_PARAM,
            ",".join(
                str(p.id) for p in (only_a, only_b, a_and_b, shared, contact_b, shared_ab)
            ),
        )
        owner_a = self._owner_with_stock("Client Copie A", main)
        owner_b = self._owner_with_stock("Client Copie B", self.company_b)

        self.Mailer.action_send_monthly_client_reports()

        mail_a = self._mail(owner_a)
        self.assertEqual(len(mail_a), 1)
        for partner in (only_a, a_and_b, shared):
            self.assertIn(partner, mail_a.recipient_ids, partner.name)
        for partner in (only_b, contact_b, shared_ab):
            self.assertNotIn(partner, mail_a.recipient_ids, partner.name)
        # B envoie aussi à ses clients, avec ses propres copies.
        mail_b = self._mail(owner_b)
        self.assertEqual(len(mail_b), 1, "chaque société envoie à ses clients")
        for partner in (only_b, a_and_b, shared, contact_b):
            self.assertIn(partner, mail_b.recipient_ids, partner.name)
        for partner in (only_a, shared_ab):
            self.assertNotIn(partner, mail_b.recipient_ids, partner.name)

    def test_the_report_of_a_company_shows_only_its_stock(self):
        """Un client stocké chez A et chez B reçoit deux rapports : celui de A
        ne montre que le stock de A, celui de B que le stock de B."""
        main = self.env.company
        owner = self._owner_with_stock("Client Deux Sociétés", main)
        self._owner_with_stock("Client Deux Sociétés", self.company_b, owner=owner)
        stock_a, stock_b = (
            self.env["stock.warehouse"]
            .search([("company_id", "=", company.id)], limit=1)
            .lot_stock_id
            for company in (main, self.company_b)
        )
        stock_b.name = "Stock reserve societe B"
        self.assertEqual(
            self.env["stock.quant"]
            .search([("owner_id", "=", owner.id)])
            .location_id,
            stock_a | stock_b,
        )

        self.Mailer.action_send_monthly_client_reports()

        mails = self._mail(owner)
        self.assertEqual(len(mails), 2)
        contents = [mail.attachment_ids.raw.decode() for mail in mails]
        content_a = [content for content in contents if stock_a.complete_name in content]
        content_b = [content for content in contents if stock_b.name in content]
        self.assertEqual(len(content_a), 1)
        self.assertEqual(len(content_b), 1)
        self.assertNotIn(stock_b.name, content_a[0])
        self.assertNotIn(stock_a.complete_name, content_b[0])
