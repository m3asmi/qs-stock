# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

"""Behavioral coverage for daily missing-traceability follow-up."""

from datetime import date

from lxml import etree

from odoo import SUPERUSER_ID
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval


# Odoo 20 place une classe sans étiquette en post_install, où wms_reception_control
# a ajouté wms_missing_lot / wms_missing_dlc et changé le domaine d'alerte ; at_install
# garde la position de 19.0 : la règle de ce module seul.
@tagged("at_install", "-post_install")
class TestTraceabilityAlert(TransactionCase):
    """Verify FLOW-069 and INV-103/104 traceability behavior."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner_a = cls.env["res.partner"].create({"name": "Client Alert A"})
        cls.owner_b = cls.env["res.partner"].create({"name": "Client Alert B"})
        cls.owner_complete = cls.env["res.partner"].create(
            {"name": "Client Complete"}
        )
        category_vals = {"name": "Traceability Test"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TRACE_TEST"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Traceability Product",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.lot_a = cls.env["stock.lot"].create(
            {"name": "TRACE-LOT-A", "product_id": cls.product.id}
        )
        cls.lot_b = cls.env["stock.lot"].create(
            {"name": "TRACE-LOT-B", "product_id": cls.product.id}
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.stock_manager_group = cls.env.ref("stock.group_stock_manager")

    def _manager(self, company, suffix):
        return self.env["res.users"].create(
            {
                "name": "Traceability Manager %s" % suffix,
                "login": "traceability-manager-%s@wms.test" % suffix,
                "company_id": company.id,
                "company_ids": [(6, 0, company.ids)],
                "group_ids": [(6, 0, self.stock_manager_group.ids)],
            }
        )

    def _pallet(
        self,
        owner,
        suffix,
        *,
        company=None,
        lot=False,
        expiry=False,
        state="stored",
    ):
        company = company or self.env.company
        location = self._pallet_location(company, suffix)
        package = self.env["stock.package"].create(
            {"name": "TRACE-%s" % suffix}
        )
        self.env["stock.quant"].with_company(company).create(
            {
                "product_id": self.product.id,
                "location_id": location.id,
                "quantity": 10,
                "package_id": package.id,
            }
        )
        values = self._pallet_values(owner, company, package, lot, expiry, state)
        return self.env["wms.pallet"].with_company(company).create(values)

    def _pallet_location(self, company, suffix):
        location = self.stock
        if company != self.env.company:
            location = self.env["stock.location"].create(
                {
                    "name": "Traceability Stock %s" % suffix,
                    "usage": "internal",
                    "company_id": company.id,
                }
            )
        return location

    def _pallet_values(self, owner, company, package, lot, expiry, state):
        lines = []
        if lot or expiry:
            lines = [
                (
                    0,
                    0,
                    {
                        "lot_id": lot.id if lot else False,
                        "expiry_date": expiry,
                        "carton_qty": 10,
                    },
                )
            ]
        return {
            "owner_id": owner.id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "carton_qty": 10,
            "dimension_id": self.dimension.id,
            "package_id": package.id,
            "state": state,
            "company_id": company.id,
            "lot_line_ids": lines,
        }

    def _alert_activities(self):
        activity_types = (
            self.env.ref("wms_pallet.activity_type_traceability_follow_up")
            | self.env.ref("wms_pallet.activity_type_traceability_critical")
        )
        return self.env["mail.activity"].search(
            [
                ("activity_type_id", "in", activity_types.ids),
                ("res_model", "=", "wms.pallet"),
                ("automated", "=", True),
            ]
        )

    def _activity_groups(self):
        return {
            (
                self.env["wms.pallet"].browse(activity.res_id).company_id.id,
                self.env["wms.pallet"].browse(activity.res_id).owner_id.id,
            ): activity
            for activity in self._alert_activities()
        }

    def _generic_filter_fixture(self):
        both_missing = self._pallet(self.owner_a, "FILTER-BOTH")
        lot_missing = self._pallet(
            self.owner_a, "FILTER-LOT", expiry=date(2027, 1, 31)
        )
        expiry_missing = self._pallet(
            self.owner_a, "FILTER-EXPIRY", lot=self.lot_a
        )
        complete = self._pallet(
            self.owner_a,
            "FILTER-COMPLETE",
            lot=self.lot_a,
            expiry=date(2027, 1, 31),
        )
        mixed = self._pallet(self.owner_a, "FILTER-MIXED")
        mixed.write(
            {
                "lot_line_ids": [
                    (
                        0,
                        0,
                        {
                            "lot_id": self.lot_a.id,
                            "expiry_date": date(2027, 1, 31),
                            "carton_qty": 5,
                        },
                    ),
                    (0, 0, {"carton_qty": 5}),
                ]
            }
        )
        self.assertEqual(mixed.lot_id, self.lot_a)
        self.assertEqual(mixed.expiry_date, date(2027, 1, 31))
        expected = {
            "filter_no_lot": ("Lot to complete", both_missing | lot_missing | mixed),
            "filter_no_expiry": (
                "Expiry date to complete",
                both_missing | expiry_missing | mixed,
            ),
            "filter_incomplete_traceability": (
                "Incomplete traceability",
                both_missing | lot_missing | expiry_missing | mixed,
            ),
            "filter_client_follow_up": (
                "Client information to follow up",
                both_missing | lot_missing | expiry_missing | mixed,
            ),
        }
        return expected, both_missing | lot_missing | expiry_missing | complete | mixed

    def _assert_generic_filters(self, expected, relevant):
        self.assertIn("activity_ids", self.env["wms.pallet"]._fields)
        view = self.env.ref("wms_pallet.wms_pallet_view_search")
        nodes = {
            node.get("name"): node
            for node in etree.fromstring(view.arch).xpath("//filter")
        }
        for name, (label, records) in expected.items():
            self.assertIn(name, nodes)
            self.assertEqual(nodes[name].get("string"), label)
            matched = self.env["wms.pallet"].search(
                safe_eval(nodes[name].get("domain"))
            )
            self.assertEqual(matched & relevant, records)

    def test_four_generic_filters_match_expected_pallets(self):
        expected, relevant = self._generic_filter_fixture()
        self._assert_generic_filters(expected, relevant)

    def _assert_primary_company_action(
        self, groups, pallet_a, pallet_b, other_owner
    ):
        activity = groups[(self.env.company.id, self.owner_a.id)]
        action = activity.action_open_document()
        self.assertIn(("company_id", "=", self.env.company.id), action["domain"])
        self.assertIn(("owner_id", "=", self.owner_a.id), action["domain"])
        matched = self.env["wms.pallet"].search(action["domain"])
        self.assertEqual(matched, pallet_a)
        self.assertNotIn(pallet_b, matched)
        self.assertNotIn(other_owner, matched)

    def _assert_secondary_company_action(self, groups, company_b, manager_b, pallet_b):
        activity = groups[(company_b.id, self.owner_a.id)]
        self.assertEqual(activity.user_id, manager_b)
        action = (
            activity.with_user(manager_b)
            .with_context(allowed_company_ids=self.env.company.ids)
            .action_open_document()
        )
        self.assertEqual(action["context"]["allowed_company_ids"], company_b.ids)
        matched = (
            self.env["wms.pallet"]
            .with_user(manager_b)
            .with_context(**action["context"])
            .search(action["domain"])
        )
        self.assertEqual(matched, pallet_b)

    def _assert_invalid_traceability_actions(self, manager_a, company_b):
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].with_user(
                manager_a
            ).action_open_missing_traceability(self.owner_a.id, company_b.id)
        deleted_owner = self.env["res.partner"].create(
            {"name": "Deleted Traceability Client"}
        )
        deleted_owner_id = deleted_owner.id
        deleted_owner.unlink()
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].action_open_missing_traceability(
                deleted_owner_id, self.env.company.id
            )

    def test_cron_groups_by_company_and_owner_with_exact_click_domain(self):
        company_b = self.env["res.company"].create({"name": "Alert B Company"})
        manager_a = self._manager(self.env.company, "a")
        manager_b = self.env["res.users"].create(
            {
                "name": "Traceability Multi-company Manager",
                "login": "traceability-multicompany@wms.test",
                "company_id": self.env.company.id,
                "company_ids": [(6, 0, (self.env.company | company_b).ids)],
                "group_ids": [(6, 0, self.stock_manager_group.ids)],
            }
        )
        pallet_a = self._pallet(self.owner_a, "GROUP-A")
        pallet_b = self._pallet(
            self.owner_a, "GROUP-B", company=company_b
        )
        other_owner = self._pallet(self.owner_b, "GROUP-OWNER")

        self.env["wms.pallet"]._cron_missing_traceability_alert()

        groups = self._activity_groups()
        self.assertEqual(
            set(groups),
            {
                (self.env.company.id, self.owner_a.id),
                (company_b.id, self.owner_a.id),
                (self.env.company.id, self.owner_b.id),
            },
        )
        self._assert_primary_company_action(groups, pallet_a, pallet_b, other_owner)
        self._assert_secondary_company_action(groups, company_b, manager_b, pallet_b)
        self._assert_invalid_traceability_actions(manager_a, company_b)

    def test_both_missing_uses_reinforced_activity_type(self):
        self._manager(self.env.company, "severity")
        self._pallet(self.owner_a, "BOTH-MISSING")
        self._pallet(self.owner_b, "EXPIRY-MISSING", lot=self.lot_a)

        self.env["wms.pallet"]._cron_missing_traceability_alert()

        groups = self._activity_groups()
        self.assertEqual(
            groups[(self.env.company.id, self.owner_a.id)].activity_type_id,
            self.env.ref("wms_pallet.activity_type_traceability_critical"),
        )
        self.assertEqual(
            groups[(self.env.company.id, self.owner_b.id)].activity_type_id,
            self.env.ref(
                "wms_pallet.activity_type_traceability_follow_up"
            ),
        )

    def test_recipients_are_deterministic_managers_and_never_root(self):
        self._manager(self.env.company, "recipient-z")
        self._manager(self.env.company, "recipient-a")
        self._pallet(self.owner_a, "RECIPIENT")

        self.env["wms.pallet"]._cron_missing_traceability_alert()

        activity = self._alert_activities()
        eligible = self.env["res.users"].search(
            [
                ("active", "=", True),
                ("share", "=", False),
                ("id", "!=", SUPERUSER_ID),
                ("company_ids", "in", self.env.company.id),
                ("all_group_ids", "in", self.stock_manager_group.id),
            ],
            order="id",
        )
        self.assertTrue(eligible)
        self.assertEqual(activity.user_id, eligible[:1])
        self.assertNotEqual(activity.user_id.id, SUPERUSER_ID)

    def test_no_manager_means_no_root_fallback(self):
        company = self.env["res.company"].create(
            {"name": "Company Without Manager"}
        )
        self._pallet(self.owner_a, "NO-MANAGER", company=company)

        self.env["wms.pallet"]._cron_missing_traceability_alert()

        self.assertNotIn(
            (company.id, self.owner_a.id), self._activity_groups()
        )
        self.assertFalse(
            self._alert_activities().filtered(
                lambda activity: activity.user_id.id == SUPERUSER_ID
            )
        )

    def test_cron_deduplicates_refreshes_and_removes_stale_alerts(self):
        manager = self._manager(self.env.company, "cleanup")
        pallet = self._pallet(self.owner_a, "CLEANUP")
        self.env["wms.pallet"]._cron_missing_traceability_alert()
        activity = self._alert_activities()
        self.env["mail.activity"].create(
            {
                "activity_type_id": activity.activity_type_id.id,
                "summary": "Duplicate",
                "date_deadline": date.today(),
                "user_id": manager.id,
                "res_model_id": self.env.ref("wms_pallet.model_wms_pallet").id,
                "res_id": pallet.id,
                "automated": True,
            }
        )
        manual = self.env["mail.activity"].create(
            {
                "activity_type_id": activity.activity_type_id.id,
                "summary": "Manual traceability follow-up",
                "date_deadline": date.today(),
                "user_id": manager.id,
                "res_model_id": self.env.ref("wms_pallet.model_wms_pallet").id,
                "res_id": pallet.id,
                "automated": False,
            }
        )

        self.env["wms.pallet"]._cron_missing_traceability_alert()
        self.assertEqual(len(self._alert_activities()), 1)
        self.assertTrue(manual.exists())
        self.assertEqual(manual.summary, "Manual traceability follow-up")

        pallet.state = "shipped"
        self.env["wms.pallet"]._cron_missing_traceability_alert()
        self.assertFalse(self._alert_activities())
        self.assertTrue(manual.exists())

    def test_complete_and_depleted_pallets_are_not_alerted(self):
        self._manager(self.env.company, "excluded")
        self._pallet(
            self.owner_complete,
            "COMPLETE",
            lot=self.lot_a,
            expiry=date(2027, 1, 31),
        )
        self._pallet(self.owner_a, "DEPLETED", state="depleted")
        self._pallet(self.owner_b, "CANCELLED", state="draft")._wms_cancel_announced()

        self.env["wms.pallet"]._cron_missing_traceability_alert()

        self.assertFalse(self._alert_activities())

    def _audit_multilot_fixture(self):
        pending_a = self.env["stock.lot"].create(
            {"name": "PENDING-A", "product_id": self.product.id}
        )
        pending_b = self.env["stock.lot"].create(
            {"name": "PENDING-B", "product_id": self.product.id}
        )
        pallet = self._pallet(self.owner_a, "AUDIT", lot=pending_a)
        pallet.write(
            {
                "carton_qty": 10,
                "lot_line_ids": [
                    (
                        1,
                        pallet.lot_line_ids.id,
                        {"carton_qty": 5, "residual_carton_qty": 5},
                    ),
                    (0, 0, {"lot_id": pending_b.id, "carton_qty": 5}),
                ],
            }
        )
        lines = pallet.lot_line_ids.sorted("id")
        return pallet, lines, pending_a, pending_b

    def _assert_trace_bodies(self, traces, lines):
        self.assertEqual(len(traces), 2)
        trace_body = " ".join(traces.mapped("body"))
        for value in ("PENDING-A", "TRACE-LOT-A", "PENDING-B", "TRACE-LOT-B"):
            self.assertIn(value, trace_body)
        self.assertIn(str(lines[0].id), trace_body)
        self.assertIn(str(lines[1].id), trace_body)
        self.assertEqual(set(traces.mapped("author_id")), {self.env.user.partner_id})
        self.assertTrue(all(traces.mapped("date")))

    def _assert_trace_protection(self, pallet, traces):
        with self.assertRaises(AccessError):
            traces[:1].write({"body": "Tampered"})
        with self.assertRaises(AccessError):
            traces[:1].unlink()
        subtype = self.env.ref("wms_pallet.mt_pallet_traceability_audit")
        with self.assertRaises(AccessError):
            pallet.message_post(
                body="Forged traceability evidence",
                subtype_xmlid="wms_pallet.mt_pallet_traceability_audit",
            )
        with self.assertRaises(AccessError):
            self.env["mail.message"].create(
                {
                    "body": "Forged traceability evidence",
                    "message_type": "comment",
                    "model": "wms.pallet",
                    "res_id": pallet.id,
                    "subtype_id": subtype.id,
                }
            )
        ordinary = pallet.message_post(
            body="Ordinary internal note", subtype_xmlid="mail.mt_note"
        )
        with self.assertRaises(AccessError):
            ordinary.write({"subtype_id": subtype.id})

    def test_pending_and_multi_lot_edits_are_audited_per_line(self):
        pallet, lines, _pending_a, _pending_b = self._audit_multilot_fixture()
        messages_before = pallet.message_ids

        lines[0].write(
            {"lot_id": self.lot_a.id, "expiry_date": date(2027, 1, 31)}
        )
        lines[1].write(
            {"lot_id": self.lot_b.id, "expiry_date": date(2027, 2, 28)}
        )

        traces = (pallet.message_ids - messages_before).filtered(
            lambda message: message.subtype_id
            == self.env.ref("wms_pallet.mt_pallet_traceability_audit")
            and "Traceability line" in (message.body or "")
        )
        self._assert_trace_bodies(traces, lines)
        self._assert_trace_protection(pallet, traces)

    def test_caller_context_cannot_suppress_line_creation_audit(self):
        pallet = self._pallet(self.owner_a, "AUDIT-CONTEXT")
        messages_before = pallet.message_ids

        self.env["wms.pallet.lot"].with_context(
            wms_initial_pallet_create=True
        ).create(
            {
                "pallet_id": pallet.id,
                "lot_id": self.lot_a.id,
                "expiry_date": date(2027, 1, 31),
                "carton_qty": 10,
            }
        )

        traces = (pallet.message_ids - messages_before).filtered(
            lambda message: message.subtype_id
            == self.env.ref("wms_pallet.mt_pallet_traceability_audit")
            and "Traceability line" in (message.body or "")
        )
        self.assertEqual(len(traces), 1)
        self.assertIn("TRACE-LOT-A", traces.body)
        self.assertIn("2027-01-31", traces.body)

    def test_line_reparenting_and_deletion_are_audited(self):
        source = self._pallet(
            self.owner_a,
            "AUDIT-MOVE-SOURCE",
            lot=self.lot_a,
            expiry=date(2027, 1, 31),
        )
        target = self._pallet(self.owner_a, "AUDIT-MOVE-TARGET")
        line = source.lot_line_ids
        source_before = source.message_ids
        target_before = target.message_ids

        line.write({"pallet_id": target.id})

        subtype = self.env.ref("wms_pallet.mt_pallet_traceability_audit")
        source_trace = (source.message_ids - source_before).filtered(
            lambda message: message.subtype_id == subtype
        )
        target_trace = (target.message_ids - target_before).filtered(
            lambda message: message.subtype_id == subtype
        )
        self.assertEqual(len(source_trace), 1)
        self.assertEqual(len(target_trace), 1)
        self.assertIn("TRACE-LOT-A", source_trace.body)
        self.assertIn("Empty", source_trace.body)
        self.assertIn("TRACE-LOT-A", target_trace.body)

        target_before = target.message_ids
        line.unlink()
        deletion_trace = (target.message_ids - target_before).filtered(
            lambda message: message.subtype_id == subtype
        )
        self.assertEqual(len(deletion_trace), 1)
        self.assertIn("TRACE-LOT-A", deletion_trace.body)
        self.assertIn("Empty", deletion_trace.body)
