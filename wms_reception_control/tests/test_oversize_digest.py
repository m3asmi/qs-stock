# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Oversized pallets are reported once without changing reception control."""

from datetime import date
from unittest.mock import patch

from lxml import etree
from freezegun import freeze_time

from odoo import api
from odoo.exceptions import AccessError, LockError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .test_control_sheet_table import TestControlSheetTable


@tagged("post_install", "-at_install")
class TestOversizeDigest(TestControlSheetTable):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.recipient = new_test_user(
            cls.env,
            login="oversize_digest_receiver",
            email="oversize.receiver@example.com",
            groups="stock.group_stock_user",
        ).partner_id

    def _set_recipients(self, partners):
        self.env["ir.config_parameter"].sudo().set_str(
            "wms_reception_control.oversize_recipient_ids",
            ",".join(map(str, partners.ids)),
        )

    def test_tick_filter_digest_once_and_no_unmarked_reception(self):
        flagged = self._make_control()
        line = self._line(flagged)
        plain = self._make_control()
        self._line(plain)
        self.assertFalse(line.oversized_pallet)
        line.with_user(self.picker).write({"oversized_pallet": True})
        self.assertEqual(line.line_status, "conform")
        self.assertEqual(
            self.env["wms.reception.control"].search(
                [("line_ids.oversized_pallet", "=", True)]
            ),
            flagged,
        )
        self._set_recipients(self.recipient)
        mail = self.env["wms.reception.control"]._cron_wms_oversize_digest()
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail.recipient_ids, self.recipient)
        self.assertIn(flagged.picking_id.name, mail.body_html)
        self.assertIn(self.owner.name, mail.body_html)
        self.assertIn(line.pallet_id.name, mail.body_html)
        self.assertNotIn(plain.picking_id.name, mail.body_html)
        self.assertTrue(flagged.picking_id.oversize_digest_date)
        self.assertFalse(plain.picking_id.oversize_digest_date)
        before = self.env["mail.mail"].search_count([])
        self.assertFalse(self.env["wms.reception.control"]._cron_wms_oversize_digest())
        self.assertEqual(self.env["mail.mail"].search_count([]), before)

    def test_no_recipient_leaves_reception_pending(self):
        control = self._make_control()
        self._line(control, oversized_pallet=True)
        self._set_recipients(self.env["res.partner"])
        before = self.env["mail.mail"].search_count([])
        self.assertFalse(self.env["wms.reception.control"]._cron_wms_oversize_digest())
        self.assertEqual(self.env["mail.mail"].search_count([]), before)
        self.assertFalse(control.picking_id.oversize_digest_date)
        self._set_recipients(self.recipient)
        self.assertTrue(self.env["wms.reception.control"]._cron_wms_oversize_digest())

    def test_recipient_without_company_access_never_receives_digest(self):
        company_b = self.env["res.company"].create({"name": "Oversize company B"})
        outsider = new_test_user(
            self.env,
            login="oversize_company_b_only",
            email="oversize.company.b@example.com",
            company_id=company_b.id,
            groups="stock.group_stock_user",
        ).partner_id
        control = self._make_control()
        self._line(control, oversized_pallet=True)
        self._set_recipients(outsider)
        self.assertFalse(self.env["wms.reception.control"]._cron_wms_oversize_digest())
        self.assertFalse(control.picking_id.oversize_digest_date)
        self._set_recipients(outsider | self.recipient)
        mail = self.env["wms.reception.control"]._cron_wms_oversize_digest()
        self.assertEqual(mail.recipient_ids, self.recipient)

    def test_second_same_day_run_defers_new_reception_to_next_company_day(self):
        self.env.company.tz = "Pacific/Kiritimati"
        self._set_recipients(self.recipient)
        first = self._make_control()
        self._line(first, oversized_pallet=True)
        with freeze_time("2026-11-29 12:30:00"):
            self.assertEqual(
                len(self.env["wms.reception.control"]._cron_wms_oversize_digest()), 1
            )
            self.assertEqual(first.picking_id.oversize_digest_date, date(2026, 11, 30))
            second = self._make_control()
            self._line(second, oversized_pallet=True)
            # A manual repeated run on the same local business day is quiet.
            self.assertFalse(
                self.env["wms.reception.control"]._cron_wms_oversize_digest()
            )
            self.assertFalse(second.picking_id.oversize_digest_date)
        with freeze_time("2026-11-30 12:30:00"):
            mail = self.env["wms.reception.control"]._cron_wms_oversize_digest()
            self.assertEqual(len(mail), 1)
            self.assertEqual(second.picking_id.oversize_digest_date, date(2026, 12, 1))
            self.assertIn(second.picking_id.name, mail.body_html)
            self.assertNotIn(first.picking_id.name, mail.body_html)

    def test_deleted_mailed_picking_does_not_allow_second_company_digest(self):
        self.env.company.tz = "UTC"
        self._set_recipients(self.recipient)
        first = self._make_control()
        self._line(first, oversized_pallet=True)
        with freeze_time("2026-11-29 12:30:00"):
            self.assertEqual(
                len(self.env["wms.reception.control"]._cron_wms_oversize_digest()), 1
            )
            self.assertEqual(
                self.env.company.wms_oversize_last_digest_date, date(2026, 11, 29)
            )
            picking = first.picking_id
            first.unlink()
            picking.unlink()
            second = self._make_control()
            self._line(second, oversized_pallet=True)
            self.assertFalse(
                self.env["wms.reception.control"]._cron_wms_oversize_digest()
            )
            self.assertFalse(second.picking_id.oversize_digest_date)
        with freeze_time("2026-11-30 12:30:00"):
            self.assertEqual(
                len(self.env["wms.reception.control"]._cron_wms_oversize_digest()), 1
            )
            self.assertEqual(second.picking_id.oversize_digest_date, date(2026, 11, 30))
            self.assertEqual(
                self.env.company.wms_oversize_last_digest_date, date(2026, 11, 30)
            )

    def test_recreated_control_cannot_repeat_a_digested_reception(self):
        self._set_recipients(self.recipient)
        original = self._make_control()
        picking = original.picking_id
        self._line(original, oversized_pallet=True)
        with freeze_time("2026-11-29 12:30:00"):
            first_mail = self.env["wms.reception.control"]._cron_wms_oversize_digest()
            self.assertEqual(len(first_mail), 1)
            self.assertEqual(picking.oversize_digest_date, date(2026, 11, 29))
            original.unlink()
            replacement = self.env["wms.reception.control"].create(
                {"picking_id": picking.id, "owner_id": self.owner.id}
            )
            self._line(replacement, oversized_pallet=True)
            self.assertEqual(picking.oversize_digest_date, date(2026, 11, 29))
            self.assertFalse(
                self.env["wms.reception.control"]._cron_wms_oversize_digest()
            )
        with freeze_time("2026-11-30 12:30:00"):
            self.assertFalse(
                self.env["wms.reception.control"]._cron_wms_oversize_digest()
            )

    def test_company_lock_contention_defers_only_that_company(self):
        company_a = self.env.company
        company_b = self.env["res.company"].create({"name": "Oversize digest B"})
        recipient_b = new_test_user(
            self.env,
            login="oversize_digest_b",
            email="oversize.digest.b@example.com",
            company_id=company_b.id,
            groups="stock.group_stock_user",
        ).partner_id
        self._set_recipients(self.recipient | recipient_b)
        control_a = self._make_control()
        self._line(control_a, oversized_pallet=True)

        warehouse_b = self.env["stock.warehouse"].search(
            [("company_id", "=", company_b.id)], limit=1
        )
        picking_vals = {
            "picking_type_id": warehouse_b.in_type_id.id,
            "location_id": self.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": warehouse_b.lot_stock_id.id,
            "owner_id": self.owner.id,
        }
        if "wms_valeur_declaree" in self.env["stock.picking"]._fields:
            picking_vals["wms_valeur_declaree"] = 100.0
        picking_b = self.env["stock.picking"].with_company(company_b).create(
            picking_vals
        )
        control_b = self.env["wms.reception.control"].with_company(company_b).create(
            {
                "picking_id": picking_b.id,
                "owner_id": self.owner.id,
                "company_id": company_b.id,
            }
        )
        pallet_b = self.env["wms.pallet"].with_company(company_b).create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": 10,
                "declared_value": 100.0,
                "company_id": company_b.id,
            }
        )
        self.env["wms.reception.control.line"].with_company(company_b).create(
            {
                "control_id": control_b.id,
                "pallet_id": pallet_b.id,
                "product_id": self.product.id,
                "quantity": 10.0,
                "uom_id": self.product.uom_id.id,
                "carton_qty": 10,
                "oversized_pallet": True,
            }
        )

        with self.registry.cursor() as other_cr:
            other_env = api.Environment(other_cr, self.env.uid, {})
            other_env["res.company"].browse(company_a.id).lock_for_update(
                allow_referencing=True
            )
            mails = self.env["wms.reception.control"]._cron_wms_oversize_digest()
            self.assertEqual(len(mails), 1)
            self.assertIn(picking_b.name, mails.body_html)
            self.assertNotIn(control_a.picking_id.name, mails.body_html)
            self.assertEqual(mails.recipient_ids, recipient_b)
            self.assertFalse(control_a.picking_id.oversize_digest_date)
            self.assertTrue(control_b.picking_id.oversize_digest_date)

        mail_a = self.env["wms.reception.control"]._cron_wms_oversize_digest()
        self.assertEqual(len(mail_a), 1)
        self.assertEqual(mail_a.recipient_ids, self.recipient)
        self.assertTrue(control_a.picking_id.oversize_digest_date)

    def test_picking_lock_contention_keeps_reception_pending(self):
        self._set_recipients(self.recipient)
        control = self._make_control()
        self._line(control, oversized_pallet=True)
        with patch.object(
            type(control.picking_id),
            "lock_for_update",
            side_effect=LockError("Cannot grab a lock on records"),
        ):
            self.assertFalse(
                self.env["wms.reception.control"]._cron_wms_oversize_digest()
            )
        self.assertFalse(control.picking_id.oversize_digest_date)
        self.assertEqual(
            len(self.env["wms.reception.control"]._cron_wms_oversize_digest()), 1
        )
        self.assertTrue(control.picking_id.oversize_digest_date)

    def test_validation_locks_flag_and_reopen_allows_edit(self):
        control = self._make_control()
        line = self._line(control, oversized_pallet=True)
        control.with_user(self.picker).action_validate_control()
        with self.assertRaises(AccessError):
            line.with_user(self.picker).write({"oversized_pallet": False})
        self._set_recipients(self.recipient)
        self.assertTrue(self.env["wms.reception.control"]._cron_wms_oversize_digest())
        self.assertTrue(control.picking_id.oversize_digest_date)
        control.with_user(self.manager).action_reopen_control()
        line.with_user(self.picker).write({"oversized_pallet": False})
        self.assertFalse(line.oversized_pallet)

    def test_server_owns_digest_marker_in_create_and_write(self):
        original = self._make_control()
        self.assertFalse(original.picking_id.oversize_digest_date)
        self.assertFalse(self.env.company.wms_oversize_last_digest_date)
        with self.assertRaises(AccessError):
            original.picking_id.with_user(self.picker).write(
                {"oversize_digest_date": date(2026, 11, 30)}
            )
        with self.assertRaises(AccessError):
            original.picking_id.with_user(self.picker).with_context(
                skip_validation_check=True
            ).write({"oversize_digest_date": date(2026, 11, 30)})
        vals = {
            "picking_type_id": self.warehouse.in_type_id.id,
            "location_id": self.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": self.env.ref("stock.stock_location_stock").id,
            "owner_id": self.owner.id,
        }
        # The environment default must never hide a new flagged reception.
        picking = self.env["stock.picking"].with_context(
            default_oversize_digest_date=date(2026, 11, 30)
        )
        self.assertFalse(picking.create(vals).oversize_digest_date)
        with self.assertRaises(AccessError):
            picking.create({**vals, "oversize_digest_date": date(2026, 11, 30)})
        with self.assertRaises(AccessError):
            self.env.company.sudo().write(
                {"wms_oversize_last_digest_date": date(2026, 11, 30)}
            )
        companies = self.env["res.company"].sudo().with_context(
            default_wms_oversize_last_digest_date=date(2026, 11, 30)
        )
        self.assertFalse(
            companies.create({"name": "Oversize marker default"})
            .wms_oversize_last_digest_date
        )
        with self.assertRaises(AccessError):
            companies.create(
                {
                    "name": "Oversize marker forged",
                    "wms_oversize_last_digest_date": date(2026, 11, 30),
                }
            )

    def test_views_show_checkbox_and_search_filter(self):
        for xmlid in (
            "wms_reception_control.wms_reception_control_form",
            "wms_reception_control.wms_reception_control_mobile_form",
            "wms_reception_control.wms_reception_control_line_form",
        ):
            view = self.env.ref(xmlid)
            arch = etree.fromstring(
                self.env["wms.reception.control"].get_view(view.id, "form")["arch"]
                if view.model == "wms.reception.control"
                else self.env["wms.reception.control.line"].get_view(
                    view.id, "form"
                )["arch"]
            )
            self.assertTrue(arch.xpath("//field[@name='oversized_pallet']"), xmlid)
            if xmlid.endswith("mobile_form"):
                self.assertNotEqual(
                    arch.xpath("//field[@name='line_ids']/list/field[@name='oversized_pallet']")[
                        0
                    ].get("optional"),
                    "hide",
                )
        arch = etree.fromstring(
            self.env["wms.reception.control"].get_view(
                self.env.ref(
                    "wms_reception_control.wms_reception_control_view_search"
                ).id,
                "search",
            )["arch"]
        )
        filters = arch.xpath("//filter[@name='oversized_pallet']")
        self.assertEqual(len(filters), 1)
        self.assertIn("line_ids.oversized_pallet", filters[0].get("domain"))

    def test_settings_reject_external_recipient(self):
        external = self.env["res.partner"].create(
            {"name": "Unregistered", "email": "external@example.com"}
        )
        with self.assertRaises(ValidationError):
            self.env["res.config.settings"].create(
                {"wms_oversize_recipient_ids": [(6, 0, external.ids)]}
            )

    def test_settings_keep_internal_recipient_until_email_is_added(self):
        recipient = new_test_user(
            self.env,
            login="oversize_no_email",
            groups="stock.group_stock_user",
        ).partner_id
        recipient.email = False
        self._set_recipients(recipient)
        settings_model = self.env["res.config.settings"]
        values = settings_model.get_values()
        self.assertEqual(
            values["wms_oversize_recipient_ids"], [(6, 0, recipient.ids)]
        )
        settings = settings_model.create(
            {"wms_oversize_recipient_ids": values["wms_oversize_recipient_ids"]}
        )
        settings.set_values()
        self.assertEqual(
            self.env["ir.config_parameter"].sudo().get_str(
                "wms_reception_control.oversize_recipient_ids"
            ),
            str(recipient.id),
        )
        control = self._make_control()
        self._line(control, oversized_pallet=True)
        self.assertFalse(self.env["wms.reception.control"]._cron_wms_oversize_digest())
        self.assertFalse(control.picking_id.oversize_digest_date)
        recipient.email = "oversize.later@example.com"
        mail = self.env["wms.reception.control"]._cron_wms_oversize_digest()
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail.recipient_ids, recipient)
