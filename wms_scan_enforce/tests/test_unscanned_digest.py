# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le relevé quotidien des sorties bloquées faute de scan.

Le scan bloquant n'informe que l'opérateur qui tente de valider ; le relevé
informe le coordinateur logistique, une fois par jour, et se tait quand rien
n'est bloqué.

Décision du 9 octobre 2026 : ses destinataires se règlent dans les paramètres
d'Inventaire. Rempli, le réglage remplace les coordinateurs ; vide, ou sans
contact interne valable, le relevé part comme avant.
"""

from datetime import timedelta

from lxml import etree

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user

# La clé brute, telle que la lit la vérification de mise en service.
RECIPIENTS_KEY = "wms_scan_enforce.unscanned_recipient_ids"
LOGGER = "odoo.addons.wms_scan_enforce.models.stock_picking"


class TestUnscannedDigest(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.picking_type_out = warehouse.out_type_id
        cls.picking_type_out.wms_scan_required = True
        cls.stock_location = warehouse.lot_stock_id
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        product_vals = {"name": "Article relevé scan", "is_storable": True}
        # `wms_onssa_ma` exige une catégorie sanitaire en installation combinée.
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            category_vals = {"name": "PEC relevé scan"}
            if "code" in cls.env["wms.zone.category"]._fields:
                category_vals["code"] = "TEST_DIGEST_SCAN"
            product_vals["wms_zone_category_id"] = (
                cls.env["wms.zone.category"].create(category_vals).id
            )
        cls.product = cls.env["product.product"].create(product_vals)
        cls.client = cls.env["res.partner"].create({"name": "Client relevé scan"})
        cls.env["stock.quant"]._update_available_quantity(
            cls.product, cls.stock_location, 10.0, owner_id=cls.client
        )
        cls.coordinator = new_test_user(
            cls.env,
            login="coordinateur_digest",
            email="coordinateur.digest@example.com",
            groups="stock.group_stock_user,"
            "wms_security.group_coordinateur_logistique",
        )
        cls.operator = new_test_user(
            cls.env,
            login="cariste_scan_digest",
            email="cariste.scan.digest@example.com",
            groups="stock.group_stock_user,wms_security.group_cariste",
        )

    def setUp(self):
        super().setUp()
        # La base peut porter des sorties de démonstration en souffrance : le
        # relevé ne doit parler que de celles de ce test.
        self.env["stock.picking"]._wms_unscanned_pickings().write(
            {"state": "cancel"}
        )

    def _ready_delivery(self, days_ago, warehouse=None):
        # Créée en superutilisateur : une sortie ne naît que d'une demande
        # (wms_outbound_request), ce que ce test ne prouve pas.
        picking_type = warehouse.out_type_id if warehouse else self.picking_type_out
        stock_location = (
            warehouse.lot_stock_id if warehouse else self.stock_location
        )
        # Les mouvements prennent la société de l'environnement : celle du type.
        pickings = self.env["stock.picking"].with_company(picking_type.company_id)
        picking = pickings.create(
            {
                "picking_type_id": picking_type.id,
                "location_id": stock_location.id,
                "location_dest_id": self.customer_location.id,
                "partner_id": self.client.id,
                "owner_id": self.client.id,
                "scheduled_date": fields.Datetime.now() - timedelta(days=days_ago),
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": stock_location.id,
                            "location_dest_id": self.customer_location.id,
                        },
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.state, "assigned")
        return picking

    def test_only_overdue_unscanned_deliveries_are_listed(self):
        stale = self._ready_delivery(days_ago=2)
        upcoming = self._ready_delivery(days_ago=-2)
        scanned = self._ready_delivery(days_ago=2)
        scanned.move_line_ids.write({"barcode_scanned": True, "qty_picked": 1.0})
        self.assertEqual(scanned.move_line_ids.barcode_scan_state, "done")
        mail = self.env["stock.picking"]._cron_wms_unscanned_digest()
        self.assertTrue(mail, "une sortie en souffrance produit un relevé")
        self.assertIn(stale.name, mail.body_html)
        self.assertNotIn(upcoming.name, mail.body_html)
        self.assertNotIn(scanned.name, mail.body_html)

    def test_nothing_is_sent_when_nothing_is_blocked(self):
        self._ready_delivery(days_ago=-2)
        mails_before = self.env["mail.mail"].search_count([])
        self.assertFalse(self.env["stock.picking"]._cron_wms_unscanned_digest())
        self.assertEqual(self.env["mail.mail"].search_count([]), mails_before)

    def test_a_type_without_blocking_scan_is_not_reported(self):
        self._ready_delivery(days_ago=2)
        self.picking_type_out.wms_scan_required = False
        self.assertFalse(self.env["stock.picking"]._cron_wms_unscanned_digest())

    def test_the_digest_goes_to_the_logistics_coordinator(self):
        self._ready_delivery(days_ago=2)
        mail = self.env["stock.picking"]._cron_wms_unscanned_digest()
        self.assertIn(self.coordinator.partner_id, mail.recipient_ids)
        self.assertNotIn(self.operator.partner_id, mail.recipient_ids)

    # ── Les destinataires réglés ─────────────────────────────────────────

    def _set_recipients(self, partners):
        self.env["ir.config_parameter"].sudo().set_str(
            RECIPIENTS_KEY, ",".join(str(partner_id) for partner_id in partners.ids)
        )

    def _coordinators_with_email(self):
        """Les destinataires d'avant le réglage, recalculés ici à part."""
        group = self.env.ref("wms_security.group_coordinateur_logistique")
        users = group.sudo().user_ids.filtered(
            lambda user: user.active and self.env.company in user.company_ids
        )
        return users.partner_id.filtered("email") or self.env.company.partner_id

    def _internal_contact(self, login):
        return new_test_user(
            self.env,
            login=login,
            email=f"{login}@example.com",
            groups="stock.group_stock_user",
        ).partner_id

    def _outsiders(self):
        """Un contact du portail, un contact sans utilisateur, et un contact
        qu'un utilisateur interne partage avec un utilisateur du portail."""
        portal = new_test_user(
            self.env, login="portail_releve_scan", groups="base.group_portal"
        )
        shared = new_test_user(
            self.env, login="interne_partage_scan", groups="base.group_user"
        )
        new_test_user(
            self.env,
            login="portail_partage_scan",
            groups="base.group_portal",
            partner_id=shared.partner_id.id,
        )
        lone = self.env["res.partner"].create(
            {"name": "Contact sans utilisateur", "email": "sans.compte@example.com"}
        )
        return portal.partner_id | lone | shared.partner_id

    def test_the_setting_replaces_the_coordinators(self):
        planner = self._internal_contact("planificateur_scan_digest")
        self._set_recipients(planner)
        self._ready_delivery(days_ago=2)
        mail = self.env["stock.picking"]._cron_wms_unscanned_digest()
        self.assertEqual(mail.recipient_ids, planner)

    def test_an_empty_setting_keeps_the_coordinators(self):
        self._set_recipients(self.env["res.partner"])
        self._ready_delivery(days_ago=2)
        mail = self.env["stock.picking"]._cron_wms_unscanned_digest()
        self.assertIn(self.coordinator.partner_id, mail.recipient_ids)
        self.assertEqual(mail.recipient_ids, self._coordinators_with_email())

    def test_without_setting_nor_coordinator_the_company_receives_it(self):
        self.env.ref("wms_security.group_coordinateur_logistique").sudo().user_ids = [
            (5, 0, 0)
        ]
        self._ready_delivery(days_ago=2)
        mail = self.env["stock.picking"]._cron_wms_unscanned_digest()
        self.assertEqual(mail.recipient_ids, self.env.company.partner_id)

    def test_the_settings_refuse_a_contact_outside_the_company(self):
        for outsider in self._outsiders():
            with self.subTest(contact=outsider.name), self.assertRaises(
                ValidationError
            ):
                self.env["res.config.settings"].create(
                    {"wms_unscanned_recipient_ids": [(6, 0, outsider.ids)]}
                )

    def test_a_stored_outsider_is_skipped_with_a_warning(self):
        planner = self._internal_contact("planificateur_scan_externe")
        outsiders = self._outsiders()
        self._set_recipients(outsiders | planner)
        self._ready_delivery(days_ago=2)
        with self.assertLogs(LOGGER, "WARNING") as logs:
            mail = self.env["stock.picking"]._cron_wms_unscanned_digest()
        self.assertEqual(mail.recipient_ids, planner)
        for outsider in outsiders:
            self.assertIn(outsider.name, "\n".join(logs.output))

    def test_a_setting_without_internal_contact_keeps_the_coordinators(self):
        self._set_recipients(self._outsiders())
        self._ready_delivery(days_ago=2)
        with self.assertLogs(LOGGER, "WARNING"):
            mail = self.env["stock.picking"]._cron_wms_unscanned_digest()
        self.assertEqual(mail.recipient_ids, self._coordinators_with_email())

    # ── Un relevé par société ────────────────────────────────────────────

    def _company_b(self):
        """Une société B, son entrepôt prêt à expédier et son coordinateur."""
        # B est une société logistique 3PL : ses sorties non scannées sont
        # bloquées, donc à relever.
        company_b = self.env["res.company"].create(
            {"name": "Société B Relevé Scan", "wms_3pl": True}
        )
        warehouse_b = self.env["stock.warehouse"].search(
            [("company_id", "=", company_b.id)], limit=1
        )
        warehouse_b.out_type_id.wms_scan_required = True
        self.env["stock.quant"]._update_available_quantity(
            self.product, warehouse_b.lot_stock_id, 10.0, owner_id=self.client
        )
        coordinator_b = new_test_user(
            self.env,
            login="coordinateur_digest_b",
            email="coordinateur.digest.b@example.com",
            company_id=company_b.id,
            groups="stock.group_stock_user,"
            "wms_security.group_coordinateur_logistique",
        )
        return warehouse_b, coordinator_b

    def _digest_naming(self, mails, picking):
        return mails.filtered(lambda mail: picking.name in mail.body_html)

    def test_each_company_receives_only_its_deliveries(self):
        """Une tâche planifiée voit toutes les sociétés : le relevé de A ne
        nomme aucune sortie de B, ni ne part à un coordinateur de B seul, et
        inversement."""
        warehouse_b, coordinator_b = self._company_b()
        delivery_a = self._ready_delivery(days_ago=2)
        delivery_b = self._ready_delivery(days_ago=2, warehouse=warehouse_b)
        self.assertEqual(delivery_b.company_id, warehouse_b.company_id)
        self.assertNotEqual(delivery_a.name, delivery_b.name)

        mails = self.env["stock.picking"]._cron_wms_unscanned_digest()

        mail_a = self._digest_naming(mails, delivery_a)
        mail_b = self._digest_naming(mails, delivery_b)
        self.assertEqual(len(mail_a), 1)
        self.assertEqual(len(mail_b), 1)
        self.assertNotEqual(mail_a, mail_b, "un relevé par société")
        self.assertIn(self.coordinator.partner_id, mail_a.recipient_ids)
        self.assertNotIn(coordinator_b.partner_id, mail_a.recipient_ids)
        self.assertIn(coordinator_b.partner_id, mail_b.recipient_ids)
        self.assertNotIn(self.coordinator.partner_id, mail_b.recipient_ids)

    def test_a_configured_recipient_receives_only_his_companies(self):
        """Un destinataire réglé autorisé sur A seule ne reçoit pas le relevé
        de B : celui-ci part aux coordinateurs de B."""
        warehouse_b, coordinator_b = self._company_b()
        planner = self._internal_contact("planificateur_scan_societe_a")
        self._set_recipients(planner)
        delivery_a = self._ready_delivery(days_ago=2)
        delivery_b = self._ready_delivery(days_ago=2, warehouse=warehouse_b)

        mails = self.env["stock.picking"]._cron_wms_unscanned_digest()

        self.assertEqual(self._digest_naming(mails, delivery_a).recipient_ids, planner)
        mail_b = self._digest_naming(mails, delivery_b)
        self.assertEqual(len(mail_b), 1)
        self.assertNotIn(planner, mail_b.recipient_ids)
        self.assertIn(coordinator_b.partner_id, mail_b.recipient_ids)

    def test_the_inventory_settings_show_the_recipients(self):
        arch = etree.fromstring(
            self.env["res.config.settings"].get_view(view_type="form")["arch"]
        )
        self.assertTrue(
            arch.xpath(
                "//app[@name='stock']//field[@name='wms_unscanned_recipient_ids']"
            ),
            "le réglage figure dans les paramètres d'Inventaire",
        )
        planner = self._internal_contact("planificateur_scan_reglage")
        form = Form(self.env["res.config.settings"])
        form.wms_unscanned_recipient_ids.add(planner)
        form.save().execute()
        self.assertEqual(
            self.env["ir.config_parameter"].sudo().get_str(RECIPIENTS_KEY),
            str(planner.id),
        )
        self.assertEqual(
            self.env["res.config.settings"].create({}).wms_unscanned_recipient_ids,
            planner,
        )
