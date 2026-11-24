# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""A missing owner contract warns after a completed 3PL reception."""

from datetime import timedelta

from freezegun import freeze_time

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import TransactionCase

from .test_wms_3pl_billing import _wms_category_vals


@tagged("post_install", "-at_install")
class TestReceptionContractAlert(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.wms_3pl = True
        cls.owner = cls.env["res.partner"].create({"name": "Contract alert owner"})
        cls.other_owner = cls.env["res.partner"].create({"name": "Other owner"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Contract alert product",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.own_receipt_type = cls.warehouse.in_type_id
        if "owner_restriction" in cls.own_receipt_type._fields:
            # The warehouse receipt type belongs to clients when owner
            # accounting is installed. Own stock needs its own operation type.
            cls.own_receipt_type = cls.own_receipt_type.copy(
                {
                    "name": "Contract alert own stock receipt",
                    "sequence_code": "OWNALERT",
                    "owner_restriction": "standard_behavior",
                }
            )
        cls.today = fields.Date.context_today(cls.env["stock.picking"])
        cls.recipient = new_test_user(
            cls.env,
            login="contract_alert_recipient",
            email="contract-alert@example.com",
            groups="stock.group_stock_user",
        ).partner_id

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_str(
            "wms_reception_valuation.missing_value_recipient_ids", ""
        )

    def _contract(self, owner=None, company=None, start=None, end=None, kind="wms_storage"):
        contract = self.env["contract.contract"].create(
            {
                "name": "Storage contract for reception",
                "partner_id": (owner or self.owner).id,
                "company_id": (company or self.company).id,
                "wms_date_start": start,
                "wms_date_end": end,
            }
        )
        if kind:
            self.env["contract.line"].create({
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": kind,
                "qty_type": kind,
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": fields.Date.to_date("2020-01-01"),
            })
        return contract

    def _done_picking(
        self, owner=None, company=None, code="incoming", return_id=None,
        validating_user=None, creating_user=None,
    ):
        company = company or self.company
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
        if not warehouse:
            warehouse = self.env["stock.warehouse"].create(
                {"name": "Contract alert warehouse", "code": "CA%s" % company.id,
                 "company_id": company.id}
            )
        picking_type = self.env["stock.picking.type"].search(
            [("warehouse_id", "=", warehouse.id), ("code", "=", code)], limit=1
        )
        if code == "incoming" and not owner and company == self.company:
            picking_type = self.own_receipt_type
        source = (
            self.env.ref("stock.stock_location_suppliers")
            if code == "incoming" else warehouse.lot_stock_id
        )
        destination = (
            warehouse.lot_stock_id if code == "incoming"
            else self.env.ref("stock.stock_location_customers")
        )
        picking = self.env["stock.picking"].with_company(company).with_user(
            creating_user or self.env.user
        ).create(
            {
                "picking_type_id": picking_type.id,
                "owner_id": owner.id if owner else False,
                "partner_id": owner.id if owner else False,
                "company_id": company.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "return_id": return_id.id if return_id else False,
                "wms_valeur_declaree": 100.0,
            }
        )
        move = self.env["stock.move"].with_company(company).create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 1,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "company_id": company.id,
            }
        )
        picking.action_confirm()
        move.quantity = 1
        if code == "incoming" and owner:
            # Client ownership must exist on the physical line before
            # _action_done: owner accounting checks before stock copies the
            # picking header owner to its move lines.
            move.move_line_ids.write({"owner_id": owner.id})
        move.picked = True
        picking.with_user(validating_user or self.env.user)._action_done()
        self.assertEqual(picking.state, "done")
        return picking

    def test_covered_contract_has_no_alert(self):
        self._contract(start=self.today, end=self.today)
        picking = self._done_picking(self.owner)
        self.assertFalse(picking.wms_contract_alert_state)

    def test_generic_or_handling_contract_does_not_cover_storage(self):
        self._contract(kind=False)
        self._contract(owner=self.other_owner, kind="wms_handling")
        self.assertEqual(self._done_picking(self.owner).wms_contract_alert_state, "pending")
        handling_owner = self._done_picking(self.other_owner)
        self.assertEqual(handling_owner.wms_contract_alert_state, "pending")

    def test_missing_contract_marks_completed_reception_and_note(self):
        picking = self._done_picking(self.owner)
        self.assertEqual(picking.wms_contract_alert_state, "pending")
        notes = picking.message_ids.filtered(
            lambda message: message.subject == "3PL reception without owner contract"
        )
        self.assertEqual(len(notes), 1)
        self.assertIn(self.owner.name, notes.body)
        self.assertIn(str(self.today), notes.body)

    def test_ended_yesterday_and_other_company_or_owner_do_not_cover(self):
        other_company = self.env["res.company"].create(
            {"name": "Other contract company", "wms_3pl": True}
        )
        self._contract(end=self.today - timedelta(days=1))
        self._contract(owner=self.other_owner)
        self._contract(company=other_company)
        self.assertEqual(self._done_picking(self.owner).wms_contract_alert_state, "pending")

    def test_tacit_renewal_extends_cover(self):
        contract = self._contract(
            start=self.today - timedelta(days=30),
            end=self.today - timedelta(days=1),
        )
        contract.wms_tacit_renewal = True
        contract.action_wms_apply_tacit_renewal()
        self.assertFalse(self._done_picking(self.owner).wms_contract_alert_state)

    def test_validation_uses_company_local_day_at_month_boundary(self):
        self.company.tz = "Asia/Tokyo"
        self._contract(start=fields.Date.to_date("2026-02-01"),
                       end=fields.Date.to_date("2026-02-01"))
        with freeze_time("2026-01-31 23:30:00"):
            picking = self._done_picking(self.owner)
        self.assertFalse(picking.wms_contract_alert_state)

    def test_other_flows_have_no_alert(self):
        non_3pl = self.env["res.company"].create(
            {"name": "Non 3PL contract alert company", "wms_3pl": False}
        )
        outgoing = self._done_picking(self.owner, code="outgoing")
        no_owner = self._done_picking()
        other_company = self._done_picking(self.owner, company=non_3pl)
        returned = self._done_picking(self.owner, return_id=outgoing)
        self.assertFalse(
            (outgoing | no_owner | other_company | returned).filtered(
                "wms_contract_alert_state"
            )
        )

    def test_digest_once_and_no_recipients(self):
        picking = self._done_picking(self.owner)
        Picking = self.env["stock.picking"]
        self.assertFalse(Picking._cron_wms_contract_alert_digest())
        self.assertEqual(picking.wms_contract_alert_state, "pending")
        self.env["ir.config_parameter"].sudo().set_str(
            "wms_reception_valuation.missing_value_recipient_ids",
            str(self.recipient.id),
        )
        mail = Picking._cron_wms_contract_alert_digest()
        self.assertEqual(len(mail), 1)
        self.assertIn(picking.name, mail.body_html)
        self.assertEqual(mail.recipient_ids, self.recipient)
        self.assertEqual(picking.wms_contract_alert_state, "sent")
        self.assertFalse(Picking._cron_wms_contract_alert_digest())

    def test_digest_keeps_other_company_and_its_recipient_separate(self):
        other_company = self.env["res.company"].create(
            {"name": "Other digest company", "wms_3pl": True}
        )
        other_recipient = new_test_user(
            self.env,
            login="contract_alert_other_company",
            email="contract-alert-other@example.com",
            groups="stock.group_stock_user",
            company_ids=[(6, 0, other_company.ids)],
            company_id=other_company.id,
        ).partner_id
        own = self._done_picking(self.owner)
        other = self._done_picking(self.owner, company=other_company)
        self.env["ir.config_parameter"].sudo().set_str(
            "wms_reception_valuation.missing_value_recipient_ids",
            ",".join(str(id_) for id_ in (self.recipient.id, other_recipient.id)),
        )
        mails = self.env["stock.picking"]._cron_wms_contract_alert_digest()
        self.assertEqual(len(mails), 2)
        own_mail = mails.filtered(lambda mail: own.name in mail.body_html)
        other_mail = mails.filtered(lambda mail: other.name in mail.body_html)
        self.assertEqual(len(own_mail), 1)
        self.assertEqual(len(other_mail), 1)
        self.assertEqual(own_mail.recipient_ids, self.recipient)
        self.assertEqual(other_mail.recipient_ids, other_recipient)
        self.assertNotIn(other.name, own_mail.body_html)
        self.assertNotIn(own.name, other_mail.body_html)

    def test_caller_cannot_write_digest_state(self):
        picking = self._done_picking(self.owner)
        operator = new_test_user(
            self.env,
            login="contract_alert_operator",
            groups="stock.group_stock_user",
        )
        with self.assertRaises(AccessError):
            picking.with_user(operator).write({"wms_contract_alert_state": "sent"})
        with self.assertRaises(AccessError):
            picking.with_user(operator).with_context(
                _wms_contract_alert_capability=True
            ).write({"wms_contract_alert_state": "sent"})
        with self.assertRaises(AccessError):
            self.env["stock.picking"].with_user(operator).create(
                {"wms_contract_alert_state": "sent"}
            )
        with self.assertRaises(AccessError):
            self.env["stock.picking"].with_user(operator).with_context(
                default_wms_contract_alert_state="sent"
            ).create({"partner_id": self.owner.id})

    def test_operator_can_complete_without_contract(self):
        operator = new_test_user(
            self.env,
            login="contract_alert_receiving_operator",
            groups="stock.group_stock_user,wms_security.group_cariste",
        )
        picking = self._done_picking(self.owner, validating_user=operator)
        self.assertEqual(picking.wms_contract_alert_state, "pending")

    def test_personal_default_cannot_suppress_reception_alert(self):
        operator = new_test_user(
            self.env,
            login="contract_alert_default_operator",
            groups="stock.group_stock_user,wms_security.group_cariste",
        )
        self.env["ir.default"].with_user(operator).set(
            "stock.picking", "wms_contract_alert_state", "sent", user_id=True
        )
        picking = self._done_picking(
            self.owner, creating_user=operator, validating_user=operator
        )
        self.assertEqual(picking.wms_contract_alert_state, "pending")
        self.assertEqual(
            len(picking.message_ids.filtered(
                lambda message: message.subject == "3PL reception without owner contract"
            )),
            1,
        )
