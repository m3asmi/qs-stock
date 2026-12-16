# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La modification urgente d'une demande déjà transformée en bon de sortie.

Décisions de l'exploitant du 9 octobre 2026 : un motif obligatoire, les
anciennes et les nouvelles valeurs gardées, un approbateur d'un groupe dédié
qui n'est jamais le demandeur ; l'approbation annule et régénère le bon tant
qu'aucune palette n'est scannée ni chargée.
"""

from datetime import date
from unittest import mock

from lxml import etree

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Command
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval

from ..models.security import with_server_guard
from .common import HEADER, OutboundRequestCase

LINE_ENTRY = "wms_outbound_request.group_outbound_line_entry"
APPROVE = "wms_outbound_request.group_outbound_urgent_change_approve"


def _user(env, login, *xmlids):
    return env["res.users"].create(
        {
            "name": login,
            "login": "%s@urgent-change.test" % login,
            "group_ids": [Command.set([env.ref(xmlid).id for xmlid in xmlids])],
        }
    )


class TestUrgentChangeGroup(TransactionCase):
    """Le groupe des approbateurs, sur la base telle que l'installation la livre."""

    def test_it_has_its_own_line_on_the_user_form(self):
        group = self.env.ref(APPROVE)
        hierarchy = self.env["res.groups"]._get_view_group_hierarchy()
        shown = {
            privilege_id
            for category in hierarchy["categories"]
            for privilege_id in category["privilege_ids"]
        }
        self.assertTrue(group.privilege_id)
        self.assertIn(group.privilege_id.id, shown)
        self.assertEqual(
            hierarchy["privileges"][group.privilege_id.id]["group_ids"], [group.id]
        )

    def test_a_new_installation_gives_it_to_nobody(self):
        group = self.env.ref(APPROVE)
        self.assertFalse(group.with_context(active_test=False).all_user_ids)


@tagged("at_install", "-post_install")
class TestUrgentChange(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        operator = "wms_security.group_cariste"
        cls.requester = _user(cls.env, "requester", operator, LINE_ENTRY)
        cls.approver = _user(cls.env, "approver", operator, APPROVE)
        cls.both = _user(cls.env, "both", operator, LINE_ENTRY, APPROVE)
        cls.operator = _user(cls.env, "operator", operator)
        cls.alpha_shared = cls._make_pallet(
            cls.product_shared, 30, owner=cls.alpha, name="SA"
        )
        cls.product_f = cls._make_product("Article F 114", "PF-114")
        cls._make_pallet(cls.product_f, 20, owner=cls.alpha, name="F114")
        cls.dock = cls.env["res.partner"].create({"name": "Quai Delta 114"})

    def _generated_request(self, picker=None):
        request = self._make_request()
        rows = [
            list(HEADER),
            ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""],
            ["REF-S", "PS-082", "Article S", 5, "carton", "", "", ""],
        ]
        self._import(request, rows)
        if picker:
            request.picker_id = picker
        request.action_generate_picking()
        self.assertEqual(request.state, "done")
        return request

    def test_urgent_changes_list_allows_new_request(self):
        """The list entry reaches the same guarded create as the request button."""
        view = self.env.ref("wms_outbound_request.wms_outbound_change_view_list")
        arch = etree.fromstring(view.arch_db.encode())
        self.assertNotEqual(arch.get("create"), "0")
        request = self._generated_request()
        change = self.env["wms.outbound.change"].with_user(self.requester).create(
            {
                "request_id": request.id,
                "reason": "Le client a modifié sa commande",
                "new_requested_date": date(2026, 9, 8),
            }
        )
        self.assertEqual((change.request_id, change.state), (request, "requested"))

    def test_list_form_selection_loads_existing_lines_for_quantity_change(self):
        request = self._generated_request()
        form = Form(self.env["wms.outbound.change"].with_user(self.requester))
        self.assertFalse(form.line_ids)
        form.request_id = request
        self.assertEqual(form.new_requested_date, request.requested_date)
        self.assertEqual(len(form.line_ids), 2)
        loaded_lines = []
        for index in range(len(form.line_ids)):
            with form.line_ids.edit(index) as row:
                loaded_lines.append(row.request_line_id)
        self.assertEqual(
            set(loaded_lines),
            set(request._wms_change_lines()),
        )
        with form.line_ids.edit(0) as row:
            changed_line = row.request_line_id
            row.new_quantity = changed_line.quantity + 2
        form.reason = "Le client augmente la quantité"
        change = form.save()
        changed = change.line_ids.filtered(
            lambda row: row.request_line_id == changed_line
        )
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed.new_quantity, changed_line.quantity + 2)
        self.assertEqual(changed.operation, "update")

    def test_list_form_switching_request_resets_unsaved_proposal(self):
        first = self._generated_request()
        second = self._generated_request()
        form = Form(self.env["wms.outbound.change"].with_user(self.requester))
        form.request_id = first
        with form.line_ids.edit(0) as row:
            row.new_quantity = 99
        form.new_requested_date = date(2026, 9, 8)
        form.request_id = second
        self.assertEqual(form.new_requested_date, second.requested_date)
        self.assertEqual(len(form.line_ids), 2)
        loaded_lines = []
        loaded_quantities = []
        for index in range(len(form.line_ids)):
            with form.line_ids.edit(index) as row:
                loaded_lines.append(row.request_line_id)
                loaded_quantities.append(row.new_quantity)
        self.assertEqual(
            set(loaded_lines),
            set(second._wms_change_lines()),
        )
        self.assertTrue(all(quantity != 99 for quantity in loaded_quantities))
        with form.line_ids.edit(0) as row:
            row.new_quantity = row.request_line_id.quantity + 2
        form.reason = "Le client a changé de demande"
        change = form.save()
        self.assertEqual(change.request_id, second)
        self.assertEqual(
            set(change.line_ids.mapped("request_line_id")),
            set(second._wms_change_lines()),
        )

    def _posted(self, record, text):
        return any(text in str(message.body or "") for message in record.message_ids)

    def _line(self, request, product):
        return request.line_ids.filtered(lambda line: line.product_id == product)

    def _propose(self, request, user=None, reason="Le client a rappelé", **vals):
        vals.update({"request_id": request.id, "reason": reason})
        return self.env["wms.outbound.change"].with_user(user or self.requester).create(
            vals
        )

    def _full_change(self, request, user=None):
        line_a = self._line(request, self.product_a)
        line_s = self._line(request, self.product_shared)
        return self._propose(
            request,
            user=user,
            new_partner_id=self.dock.id,
            new_requested_date=date(2026, 9, 8),
            line_ids=[
                Command.create({"request_line_id": line_a.id, "new_quantity": 20}),
                Command.create({"request_line_id": line_s.id, "remove": True}),
                Command.create({"product_id": self.product_f.id, "new_quantity": 3}),
            ],
        )

    # ------------------------------------------------------------------
    # La demande de modification
    # ------------------------------------------------------------------
    def test_a_line_entry_member_requests_a_change_with_a_reason(self):
        request = self._generated_request()
        picking = request.picking_id
        action = request.with_user(self.requester).action_urgent_change()
        self.assertEqual(action["res_model"], "wms.outbound.change")
        change_form = Form(
            self.env["wms.outbound.change"]
            .with_user(self.requester)
            .with_context(**action["context"])
        )
        # Le formulaire s'ouvre sur les valeurs actuelles de la demande.
        self.assertEqual(change_form.new_requested_date, date(2026, 9, 7))
        self.assertEqual(len(change_form.line_ids), 2)
        change_form.reason = "Le client avance la livraison"
        change_form.new_requested_date = date(2026, 9, 8)
        change = change_form.save()
        self.assertEqual(change.state, "requested")
        self.assertEqual(change.requester_id, self.requester)
        self.assertTrue(change.request_datetime)
        self.assertEqual(change.old_requested_date, date(2026, 9, 7))
        self.assertEqual(change.new_requested_date, date(2026, 9, 8))
        # Rien ne bouge avant l'approbation.
        self.assertEqual(request.requested_date, date(2026, 9, 7))
        self.assertEqual(request.picking_id, picking)
        self.assertNotEqual(picking.state, "cancel")
        self.assertIn(change, request.urgent_change_ids)
        self.assertTrue(self._posted(request, "Le client avance la livraison"))
        self.assertTrue(self._posted(change, "Le client avance la livraison"))

    def test_a_change_without_a_reason_is_refused(self):
        request = self._generated_request()
        for reason in (False, "", "   "):
            with self.assertRaises(ValidationError):
                self._propose(
                    request, reason=reason, new_requested_date=date(2026, 9, 8)
                )
        self.assertFalse(request.urgent_change_ids)

    def test_a_user_outside_line_entry_cannot_request(self):
        request = self._generated_request()
        arch = etree.fromstring(
            self.env["wms.outbound.request"]
            .with_user(self.operator)
            .get_view(view_type="form")["arch"]
        )
        self.assertFalse(arch.xpath("//header/button[@name='action_urgent_change']"))
        with self.assertRaises(AccessError):
            request.with_user(self.operator).action_urgent_change()
        with self.assertRaises(AccessError):
            self._propose(
                request, user=self.operator, new_requested_date=date(2026, 9, 8)
            )

    def test_only_a_request_with_an_open_picking_can_change(self):
        draft = self._make_request()
        with self.assertRaises(UserError):
            draft.with_user(self.requester).action_urgent_change()
        request = self._generated_request()
        request.picking_id.action_cancel()
        with self.assertRaises(UserError):
            self._propose(request, new_requested_date=date(2026, 9, 8))

    def test_the_button_hides_once_the_delivery_is_closed(self):
        """Le bouton suit la garde du serveur : visible tant que le bon est ouvert."""
        arch = etree.fromstring(
            self.env["wms.outbound.request"]
            .with_user(self.requester)
            .get_view(view_type="form")["arch"]
        )
        [button] = arch.xpath("//header/button[@name='action_urgent_change']")

        def hidden(request):
            values = {
                "state": request.state,
                "picking_id": request.picking_id.id,
                "picking_state": request.picking_state,
            }
            return bool(safe_eval(button.get("invisible"), values))

        self.assertTrue(hidden(self._make_request()))
        cancelled = self._generated_request()
        self.assertFalse(hidden(cancelled))
        cancelled.picking_id.action_cancel()
        self.assertTrue(hidden(cancelled))
        delivered = self._generated_request()
        picking = delivered.picking_id
        picking.action_assign()
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertTrue(hidden(delivered))

    def test_a_second_pending_change_is_refused(self):
        request = self._generated_request()
        self._propose(request, new_requested_date=date(2026, 9, 8))
        with self.assertRaises(UserError):
            request.with_user(self.requester).action_urgent_change()
        with self.assertRaises(UserError):
            self._propose(request, new_requested_date=date(2026, 9, 9))

    def test_two_changes_of_one_request_in_one_call_are_refused(self):
        """Créées d'un seul appel, deux modifications passeraient chacune la
        garde avant que l'autre n'existe : la seconde est refusée de même."""
        request = self._generated_request()
        reason = "Le client a rappelé"
        with self.assertRaisesRegex(UserError, "already has an urgent change"):
            self.env["wms.outbound.change"].with_user(self.requester).create(
                [
                    {"request_id": request.id, "reason": reason,
                     "new_requested_date": date(2026, 9, 8)},
                    {"request_id": request.id, "reason": reason,
                     "new_requested_date": date(2026, 9, 9)},
                ]
            )
        self.assertFalse(request.urgent_change_ids)

    def test_the_availability_keeps_its_own_reservation_not_another_one(self):
        """Audit logistics, point 4 : les 25 cartons qu'une autre sortie réserve
        ne sont pas disponibles ; les 5 que ce bon réserve lui restent acquis."""
        request = self._generated_request()
        other = self._make_request()
        rows = [
            list(HEADER),
            ["REF-S", "PS-082", "Article S", 25, "carton", "", "", ""],
        ]
        self._import(other, rows)
        other.action_generate_picking()
        line_s = self._line(request, self.product_shared)
        with self.assertRaisesRegex(UserError, "has 5 carton"):
            self._propose(
                request,
                line_ids=[
                    Command.create({"request_line_id": line_s.id, "new_quantity": 6})
                ],
            )
        line_a = self._line(request, self.product_a)
        change = self._propose(
            request,
            line_ids=[
                Command.create({"request_line_id": line_a.id, "new_quantity": 11})
            ],
        )
        change.with_user(self.approver).action_approve()
        self.assertEqual(change.state, "applied")
        self.assertEqual(self._line(request, self.product_shared).quantity, 5)

    def test_a_change_that_changes_nothing_is_refused(self):
        request = self._generated_request()
        with self.assertRaises(UserError):
            self._propose(request, new_requested_date=date(2026, 9, 7))

    def test_a_picked_delivery_refuses_the_change(self):
        """Une marchandise déjà prise se traite au chargement, pas ici."""
        request = self._generated_request()
        request.picking_id.move_ids[:1].picked = True
        with self.assertRaisesRegex(UserError, "loading"):
            request.with_user(self.requester).action_urgent_change()
        with self.assertRaisesRegex(UserError, "loading"):
            self._propose(request, new_requested_date=date(2026, 9, 8))

    def test_a_pick_between_request_and_approval_refuses_the_approval(self):
        request = self._generated_request()
        change = self._propose(request, new_requested_date=date(2026, 9, 8))
        request.picking_id.move_ids[:1].picked = True
        with self.assertRaisesRegex(UserError, "loading"):
            change.with_user(self.approver).action_approve()
        self.assertEqual(change.state, "requested")

    def test_the_owner_and_the_company_never_change(self):
        request = self._generated_request()
        with self.assertRaises(AccessError):
            self._propose(
                request, owner_id=self.gamma.id, new_requested_date=date(2026, 9, 8)
            )
        self.assertNotIn("new_owner_id", self.env["wms.outbound.change"]._fields)
        self.assertNotIn("new_company_id", self.env["wms.outbound.change"]._fields)
        change = self._propose(request, new_requested_date=date(2026, 9, 8))
        with self.assertRaises(AccessError):
            change.with_user(self.requester).write({"owner_id": self.gamma.id})
        change.with_user(self.approver).action_approve()
        self.assertEqual(request.owner_id, self.alpha)
        self.assertEqual(request.picking_id.owner_id, self.alpha)

    # ------------------------------------------------------------------
    # La décision
    # ------------------------------------------------------------------
    def test_the_requester_never_approves_even_in_the_approver_group(self):
        request = self._generated_request()
        change = self._propose(
            request, user=self.both, new_requested_date=date(2026, 9, 8)
        )
        with self.assertRaises(AccessError):
            change.with_user(self.both).action_approve()
        with self.assertRaises(AccessError):
            change.with_user(self.both).action_refuse()
        self.assertEqual(change.state, "requested")

    def test_a_line_entry_member_cannot_decide(self):
        request = self._generated_request()
        change = self._propose(request, new_requested_date=date(2026, 9, 8))
        other = _user(self.env, "other", "wms_security.group_cariste", LINE_ENTRY)
        with self.assertRaises(AccessError):
            change.with_user(other).action_approve()
        self.assertEqual(change.state, "requested")

    def test_an_approver_approves_the_picking_is_regenerated(self):
        request = self._generated_request()
        old_picking = request.picking_id
        change = self._full_change(request)
        change.with_user(self.approver).action_approve()

        self.assertEqual(change.state, "applied")
        self.assertEqual(change.approver_id, self.approver)
        self.assertTrue(change.decision_datetime)
        self.assertEqual(old_picking.state, "cancel")
        # L'ancien bon garde son lien : il reste lisible depuis la demande.
        self.assertEqual(old_picking.wms_outbound_request_id, request)

        new_picking = request.picking_id
        self.assertTrue(new_picking)
        self.assertNotEqual(new_picking, old_picking)
        self.assertEqual(request.state, "done")
        self.assertNotIn(new_picking.state, ("draft", "cancel", "done"))
        self.assertEqual(new_picking.wms_outbound_request_id, request)
        self.assertEqual(new_picking.partner_id, self.dock)
        self.assertEqual(new_picking.owner_id, self.alpha)
        quantities = {
            move.product_id: move.product_uom_qty for move in new_picking.move_ids
        }
        self.assertEqual(quantities, {self.product_a: 20, self.product_f: 3})

        self.assertEqual(request.partner_id, self.dock)
        self.assertEqual(request.requested_date, date(2026, 9, 8))
        # La nouvelle date atteint le nouveau bon, pas seulement la demande.
        self.assertEqual(new_picking.scheduled_date.date(), date(2026, 9, 8))
        self.assertFalse(self._line(request, self.product_shared))
        self.assertEqual(self._line(request, self.product_a).quantity, 20)
        added = self._line(request, self.product_f)
        self.assertEqual((added.state, added.quantity), ("accepted", 3))
        self.assertEqual(
            set(request.line_ids.mapped("move_id")), set(new_picking.move_ids)
        )

        # Les anciennes valeurs restent sur la modification.
        self.assertEqual(change.old_requested_date, date(2026, 9, 7))
        self.assertFalse(change.old_partner_id)
        rows = {row.operation: row for row in change.line_ids}
        self.assertEqual(set(rows), {"update", "remove", "add"})
        update = rows["update"]
        self.assertEqual((update.old_quantity, update.new_quantity), (10, 20))
        self.assertEqual(rows["remove"].old_product_id, self.product_shared)
        self.assertEqual(rows["remove"].old_quantity, 5)
        # Le fil de la demande garde l'ancienne et la nouvelle valeur.
        self.assertTrue(self._posted(request, "Le client a rappelé"))
        self.assertTrue(self._posted(request, "10 → 20"))

    def test_regeneration_keeps_the_selected_operator(self):
        request = self._generated_request(picker=self.operator)
        self.assertEqual(request.picking_id.user_id, self.operator)
        change = self._propose(request, new_requested_date=date(2026, 9, 8))
        change.with_user(self.approver).action_approve()
        self.assertEqual(request.picking_id.user_id, self.operator)
        self.assertNotEqual(request.picking_id.user_id, self.approver)

    def test_regeneration_keeps_legacy_delivery_responsible_without_picker(self):
        request = self._generated_request()
        self.assertFalse(request.picker_id)
        request.picking_id.user_id = self.operator
        change = self._propose(request, new_requested_date=date(2026, 9, 8))
        change.with_user(self.approver).action_approve()
        self.assertEqual(request.picking_id.user_id, self.operator)
        self.assertNotEqual(request.picking_id.user_id, self.approver)

    def test_lot_and_expiry_change(self):
        lot_1 = self.env["stock.lot"].create(
            {"name": "LOT-114-1", "product_id": self.product_f.id}
        )
        lot_2 = self.env["stock.lot"].create(
            {"name": "LOT-114-2", "product_id": self.product_f.id}
        )
        self._make_pallet(
            self.product_f, 10, owner=self.alpha, lot=lot_1,
            expiry_date=date(2027, 1, 1), name="FL1",
        )
        self._make_pallet(
            self.product_f, 10, owner=self.alpha, lot=lot_2,
            expiry_date=date(2027, 2, 1), name="FL2",
        )
        request = self._make_request()
        rows = [
            list(HEADER),
            ["REF-F", "PF-114", "Article F", 4, "carton", "", "LOT-114-1", ""],
        ]
        self._import(request, rows)
        request.action_generate_picking()
        line = request.line_ids
        self.assertEqual(line.lot_id, lot_1)
        change = self._propose(
            request,
            line_ids=[
                Command.create(
                    {
                        "request_line_id": line.id,
                        "new_quantity": 4,
                        "new_lot_id": lot_2.id,
                        "new_expiry_date": date(2027, 2, 1),
                    }
                )
            ],
        )
        self.assertEqual(change.line_ids.old_lot_id, lot_1)
        change.with_user(self.approver).action_approve()
        self.assertEqual(line.lot_id, lot_2)
        self.assertEqual(line.lot_name, "LOT-114-2")
        self.assertEqual(line.expiry_date, date(2027, 2, 1))
        self.assertEqual(request.picking_id.move_ids.restrict_lot_id, lot_2)

        # Une ligne retirée et une ligne ajoutée gardent leur DLC dans le fil.
        removal = self._propose(
            request,
            line_ids=[
                Command.create({"request_line_id": line.id, "remove": True}),
                Command.create(
                    {
                        "product_id": self.product_f.id,
                        "new_quantity": 2,
                        "new_lot_id": lot_1.id,
                        "new_expiry_date": date(2027, 1, 1),
                    }
                ),
            ],
        )
        self.assertEqual(
            set(removal.line_ids.mapped("operation")), {"remove", "add"}
        )
        self.assertTrue(self._posted(request, "lot LOT-114-2, DLC 2027-02-01"))
        self.assertTrue(self._posted(request, "lot LOT-114-1, DLC 2027-01-01"))

    def test_a_change_beyond_the_owner_stock_is_refused(self):
        """INV-127 : seul le stock du client, à la demande comme à l'approbation."""
        request = self._generated_request()
        # Gamma seul possède du B.
        with self.assertRaises(UserError):
            self._propose(
                request,
                line_ids=[
                    Command.create({"product_id": self.product_b.id, "new_quantity": 1})
                ],
            )
        change = self._propose(
            request,
            line_ids=[
                Command.create({"product_id": self.product_f.id, "new_quantity": 3})
            ],
        )
        # La palette de F part entre la demande et l'approbation.
        self.env["wms.pallet"].search(
            [("product_id", "=", self.product_f.id)]
        ).state = "shipped"
        with self.assertRaises(UserError):
            change.with_user(self.approver).action_approve()
        self.assertEqual(change.state, "requested")
        self.assertFalse(self._line(request, self.product_f))

    def test_a_refused_change_leaves_request_and_picking_untouched(self):
        request = self._generated_request()
        picking = request.picking_id
        moves = {move.product_id: move.product_uom_qty for move in picking.move_ids}
        change = self._full_change(request)
        change.with_user(self.approver).action_refuse()
        self.assertEqual(change.state, "refused")
        self.assertEqual(change.approver_id, self.approver)
        self.assertTrue(change.decision_datetime)
        self.assertEqual(request.picking_id, picking)
        self.assertNotEqual(picking.state, "cancel")
        self.assertEqual(
            {move.product_id: move.product_uom_qty for move in picking.move_ids}, moves
        )
        self.assertEqual(request.requested_date, date(2026, 9, 7))
        self.assertFalse(request.partner_id)
        self.assertEqual(len(request.line_ids), 2)

    def test_a_failure_during_regeneration_rolls_the_approval_back(self):
        request = self._generated_request()
        picking = request.picking_id
        change = self._full_change(request)
        with (
            mock.patch.object(
                type(request),
                "_wms_out_picking_type",
                side_effect=UserError("No outgoing picking type"),
            ),
            self.assertRaises(UserError),
        ):
            change.with_user(self.approver).action_approve()
        self.assertEqual(change.state, "requested")
        self.assertFalse(change.approver_id)
        self.assertEqual(request.state, "done")
        self.assertEqual(request.picking_id, picking)
        self.assertNotEqual(picking.state, "cancel")
        self.assertEqual(request.requested_date, date(2026, 9, 7))
        self.assertEqual(self._line(request, self.product_a).quantity, 10)
        self.assertTrue(self._line(request, self.product_shared))

    def test_a_change_is_never_edited_after_its_decision(self):
        request = self._generated_request()
        change = self._full_change(request)
        change.with_user(self.approver).action_refuse()
        with self.assertRaises(UserError):
            change.with_user(self.requester).write({"reason": "Autre motif"})
        with self.assertRaises(UserError):
            change.line_ids[:1].with_user(self.requester).write({"new_quantity": 1})
        with self.assertRaises(UserError):
            change.with_user(self.approver).action_approve()
        # Ni l'état ni la décision ne s'écrivent à la main, même avant décision.
        pending = self._propose(request, new_requested_date=date(2026, 9, 8))
        with self.assertRaises(AccessError):
            pending.with_user(self.requester).write({"state": "applied"})
        with self.assertRaises(AccessError):
            pending.line_ids.with_user(self.requester).create(
                {"change_id": pending.id, "product_id": self.product_f.id,
                 "new_quantity": 1, "old_quantity": 99}
            )

    def test_the_operation_of_a_line_is_never_written_by_hand(self):
        """Une opération forcée ferait sauter la ligne à l'approbation."""
        request = self._generated_request()
        line_a = self._line(request, self.product_a)
        change = self._propose(
            request,
            new_requested_date=date(2026, 9, 8),
            line_ids=[Command.create({"request_line_id": line_a.id, "new_quantity": 20})],
        )
        row = change.line_ids
        self.assertEqual(row.operation, "update")
        with self.assertRaises(AccessError):
            row.with_user(self.requester).write({"operation": "unchanged"})
        with self.assertRaises(AccessError):
            row.with_user(self.requester).create(
                {"change_id": change.id, "product_id": self.product_f.id,
                 "new_quantity": 1, "operation": "unchanged"}
            )
        change.with_user(self.approver).action_approve()
        self.assertEqual(self._line(request, self.product_a).quantity, 20)

    def test_context_defaults_never_fill_server_fields(self):
        """Un ``default_<champ>`` en contexte ne pose ni une décision ni une
        ancienne valeur que l'appelant ne peut pas écrire."""
        request = self._generated_request()
        change = (
            self.env["wms.outbound.change"]
            .with_user(self.requester)
            .with_context(
                default_approver_id=self.approver.id,
                default_decision_datetime="2026-09-01 08:00:00",
                default_old_requested_date="2026-01-01",
            )
            .create(
                {
                    "request_id": request.id,
                    "reason": "Le client a rappelé",
                    "new_requested_date": date(2026, 9, 8),
                }
            )
        )
        self.assertFalse(change.approver_id)
        self.assertFalse(change.decision_datetime)
        self.assertEqual(change.old_requested_date, date(2026, 9, 7))
        row = (
            self.env["wms.outbound.change.line"]
            .with_user(self.requester)
            .with_context(
                default_old_product_id=self.product_f.id, default_old_quantity=99
            )
            .create(
                {"change_id": change.id, "product_id": self.product_f.id,
                 "new_quantity": 1}
            )
        )
        self.assertFalse(row.old_product_id)
        self.assertEqual(row.old_quantity, 0)
        self.assertEqual(row.operation, "add")

    def test_a_line_edit_touches_its_change(self):
        """Une ligne modifiée écrit la ligne de sa modification : une
        approbation concurrente, qui écrit la même ligne, échoue en
        sérialisation au lieu d'appliquer une proposition périmée."""
        request = self._generated_request()
        change = self._full_change(request)
        ctid = """SELECT ctid::text FROM wms_outbound_change WHERE id = %s"""
        for edit in (
            lambda rows: rows[:1].write({"new_quantity": 19}),
            lambda rows: rows.create(
                {"change_id": change.id, "product_id": self.product_b.id,
                 "new_quantity": 1}
            ),
            lambda rows: rows[-1:].unlink(),
        ):
            self.env.flush_all()
            self.env.cr.execute(ctid, [change.id])
            before = self.env.cr.fetchone()[0]
            edit(change.line_ids.with_user(self.requester))
            self.env.flush_all()
            self.env.cr.execute(ctid, [change.id])
            self.assertNotEqual(self.env.cr.fetchone()[0], before)

    # ------------------------------------------------------------------
    # Le bon annulé hors modification (décision du 11 octobre 2026)
    # ------------------------------------------------------------------
    def test_a_pending_change_lapses_when_its_picking_is_cancelled(self):
        request = self._generated_request()
        picking = request.picking_id
        change = self._propose(request, new_requested_date=date(2026, 9, 8))
        self.assertEqual(change.picking_id, picking)
        picking.action_cancel()
        self.assertEqual(request.state, "draft")
        self.assertEqual(change.state, "refused")
        self.assertFalse(change.approver_id)
        self.assertTrue(change.decision_datetime)
        self.assertTrue(self._posted(change, picking.name))
        self.assertTrue(self._posted(request, "lapsed"))
        with self.assertRaises(UserError):
            change.with_user(self.approver).action_approve()
        self.assertEqual(request.state, "draft")
        self.assertEqual(request.requested_date, date(2026, 9, 7))

    def test_approval_refuses_a_change_made_on_a_replaced_picking(self):
        """Défense en profondeur : une modification restée demandée alors que
        son bon a été remplacé n'écrase jamais les valeurs plus récentes."""
        request = self._generated_request()
        change = self._propose(request, new_requested_date=date(2026, 9, 8))
        request.picking_id.action_cancel()
        with_server_guard(change.sudo()).write(
            {"state": "requested", "decision_datetime": False}
        )
        request.action_generate_picking()
        with self.assertRaises(UserError):
            change.with_user(self.approver).action_approve()
        self.assertEqual(request.requested_date, date(2026, 9, 7))
