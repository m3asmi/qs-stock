# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Assigned outbound work resumed after a pallet report."""

from datetime import date
import threading
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import HttpCase, tagged
from odoo.tests.common import ChromeBrowser

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase


PHOTO = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/"
    "aAAAAABJRU5ErkJggg=="
)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestResumableDeliveries(HttpCase, OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.wms_scan_required = True
        cls.picking_type_out.wms_swap_approval_required = True
        stock = cls.env.ref("stock.group_stock_user").id
        lot_groups = [
            cls.env.ref("stock.group_tracking_lot").id,
            cls.env.ref("stock.group_production_lot").id,
        ]
        cls.picker, cls.other_picker, cls.coordinator = cls.env["res.users"].create([
            {
                "name": name,
                "login": name,
                "group_ids": [Command.set(groups)],
            }
            for name, groups in (
                ("resume.picker", [stock, *lot_groups]),
                ("resume.other.picker", [stock, *lot_groups]),
                (
                    "resume.coordinator",
                    [stock, *lot_groups, cls.env.ref(
                        "wms_security.group_coordinateur_logistique"
                    ).id],
                ),
            )
        ])
        cls.picker.password = cls.picker.login

    def _exit(self):
        product = self._make_product("Resume product", "RESUME-PROD")
        packages = self.env["stock.package"]
        for suffix in "ABC":
            pallet = self._make_pallet(
                product, 30, owner=self.alpha,
                expiry_date=date(2027, 5, 1), name="RESUME-%s" % suffix,
            )
            pallet.package_id.quant_ids.owner_id = self.alpha
            packages |= pallet.package_id
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 40,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        reserved = picking.move_line_ids.package_id
        self.assertEqual(len(reserved), 2)
        return picking, reserved, packages - reserved

    def _report(self, picking, package, physical_move="never_moved"):
        wizard = self.env["wms.pallet.issue.wizard"].with_user(self.picker).create({
            "picking_id": picking.id,
            "planned_package_id": package.id,
            "photo": PHOTO,
            "physical_move_declaration": physical_move,
        })
        wizard.action_confirm()
        return self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
            ("planned_package_id", "=", package.id),
        ], order="id desc", limit=1)

    def test_resume_kanban_keyboard_and_touch_in_rendered_view(self):
        multi, reserved, free = self._exit()
        return_report = self._report(multi, reserved[0], "needs_return")
        pick_report = self._report(multi, reserved[1])
        pick_report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Replacement checked"
        )
        return_report.original_location_id.barcode = "RESUME-KEYBOARD-RETURN"
        single, reserved, free = self._exit()
        pick_report_single = self._report(single, reserved[0])
        pick_report_single.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Replacement checked"
        )
        listed = self.picking_type_out.with_user(
            self.picker
        ).action_wms_resumable_deliveries()
        self.assertEqual(set(self.env["stock.picking"].with_user(self.picker).search(
            listed["domain"]
        ).ids), {multi.id, single.id})
        lines = multi.move_line_ids | single.move_line_ids
        before = sorted((line.id, line.qty_picked) for line in lines)

        original_wait = ChromeBrowser._wait_code_ok

        def wait_with_keyboard(browser, code, timeout, error_checker=None):
            stop = threading.Event()
            failures = []

            def drive_keys():
                last_sequence = 0
                key_codes = {"Tab": 9, "Enter": 13, "ArrowDown": 40,
                             "ArrowUp": 38, "ArrowRight": 39, "ArrowLeft": 37}
                while not stop.wait(0.02):
                    try:
                        evaluated = browser._websocket_request(
                            "Runtime.evaluate", params={
                                "expression": "window.wmsResumeKeyRequest || null",
                                "returnByValue": True,
                            }, timeout=2,
                        )
                        request = evaluated["result"].get("value")
                        if not request or request["sequence"] <= last_sequence:
                            continue
                        name = request["name"]
                        virtual_key = key_codes[name]
                        for event_type in ("keyDown", "keyUp"):
                            browser._websocket_request(
                                "Input.dispatchKeyEvent", params={
                                    "type": event_type,
                                    "key": name,
                                    "code": name,
                                    "windowsVirtualKeyCode": virtual_key,
                                    "nativeVirtualKeyCode": virtual_key,
                                }, timeout=2,
                            )
                        last_sequence = request["sequence"]
                        browser._websocket_request(
                            "Runtime.evaluate", params={
                                "expression": "window.wmsResumeKeyDone = %d" % last_sequence,
                            }, timeout=2,
                        )
                    except Exception as error:  # Failure is reported in the test thread.
                        failures.append(error)
                        return

            driver = threading.Thread(target=drive_keys, daemon=True)
            driver.start()
            try:
                return original_wait(browser, code, timeout, error_checker)
            finally:
                stop.set()
                driver.join(timeout=3)
                if failures:
                    raise AssertionError("Chromium keyboard driver failed") from failures[0]

        with patch.object(ChromeBrowser, "_wait_code_ok", wait_with_keyboard):
            self.browser_js(
                "/odoo",
                """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const orm = env.services.orm;
    const actionService = env.services.action;
    const listed = await orm.call(
        "stock.picking.type", "action_wms_resumable_deliveries", [[%(type_id)d]]
    );
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    const actions = [];
    XMLHttpRequest.prototype.open = function(method, url, ...args) {
        this.wmsResumeUrl = url;
        return originalOpen.call(this, method, url, ...args);
    };
    XMLHttpRequest.prototype.send = function(body) {
        if (this.wmsResumeUrl?.includes(
            "/web/dataset/call_button/stock.picking/action_wms_resume"
        )) {
            const request = JSON.parse(body).params;
            const call = {request, result: null, error: null};
            actions.push(call);
            this.addEventListener("load", () => {
                const response = JSON.parse(this.response);
                call.result = response.result;
                call.error = response.error;
            });
        }
        return originalSend.call(this, body);
    };
    const waitFor = async (predicate, label) => {
        const deadline = Date.now() + 20000;
        while (!predicate() && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        if (!predicate()) throw new Error(label);
    };
    let sequence = 0;
    const press = async (name) => {
        const current = ++sequence;
        window.wmsResumeKeyRequest = {sequence: current, name};
        await waitFor(() => window.wmsResumeKeyDone === current, "Chromium key " + name);
        window.wmsResumeKeyRequest = null;
    };
    const repeatedEnter = (target) => target.dispatchEvent(new KeyboardEvent(
        "keydown", {key: "Enter", bubbles: true, cancelable: true, repeat: true}
    ));
    const cards = () => [...document.querySelectorAll(
        ".o_kanban_record:not(.o_kanban_ghost):not(.o-kanban-button-new)"
    )];
    const card = (name) => cards().find((item) => item.textContent.includes(name));
    const tabTo = async (button) => {
        for (let attempt = 0; attempt < 12; attempt++) {
            await press("Tab");
            if (document.activeElement === button) return;
        }
        throw new Error("action button cannot be reached with Tab");
    };
    const checkAction = async (start, name, model, reportId) => {
        await waitFor(() => actions[start]?.result || actions[start]?.error,
            "no server action response for " + name);
        const call = actions[start];
        if (call.error || call.result?.res_model !== model ||
            call.request.args[0][0] !== name) {
            throw new Error("wrong delivery or action: " + JSON.stringify(call));
        }
        if (reportId) {
            const context = call.request.kwargs?.context || {};
            if (model === "wms.pallet.issue.return.wizard") {
                if (call.result.context?.default_report_id !== reportId) {
                    throw new Error("wrong return report opened: " + JSON.stringify(call));
                }
                const defaults = await orm.call(
                    model, "default_get", [["report_id"]],
                    {context: call.result.context}
                );
                if (defaults.report_id !== reportId) {
                    throw new Error("return wizard did not load the report");
                }
            } else if (context.wms_resume_report_id !== reportId) {
                throw new Error("wrong pick report requested: " + JSON.stringify(call));
            }
        }
        if (model === "wiz.stock.barcodes.read.picking") {
            const [wizard] = await orm.read(model, [call.result.res_id], ["picking_id"]);
            if (wizard.picking_id?.[0] !== name) {
                throw new Error("scan wizard opened another delivery");
            }
        }
        await waitFor(() => document.querySelector(".o_form_view, .o_dialog"),
            "action not rendered");
    };
    try {
        await actionService.doAction({...listed, domain: [["id", "=", 0]]});
        await waitFor(() => document.querySelector(".o_kanban_renderer"), "empty kanban missing");
        await press("ArrowDown");
        await actionService.doAction(listed);
        await waitFor(() => cards().length === 2, "two deliveries missing");
        const [first, second] = cards();
        if (!first || !second) throw new Error("delivery card missing");
        const area = first.closest(".o_kanban_renderer");
        area.style.display = "flex";
        area.style.flexWrap = "nowrap";
        area.style.flexDirection = "column";
        if (second.getBoundingClientRect().top <= first.getBoundingClientRect().bottom) {
            throw new Error("cards are not stacked for vertical navigation");
        }
        first.focus();
        await press("ArrowDown");
        if (document.activeElement !== second) throw new Error("Down did not focus next delivery");
        await press("ArrowDown");
        if (document.activeElement !== second) throw new Error("Down left the last delivery");
        await press("ArrowUp");
        if (document.activeElement !== first) {
            throw new Error("Up did not focus previous delivery");
        }
        await press("ArrowUp");
        if (document.activeElement !== first) throw new Error("Up left the first delivery");
        area.style.flexDirection = "row";
        if (second.getBoundingClientRect().left <= first.getBoundingClientRect().right) {
            throw new Error("cards are not side by side for horizontal navigation");
        }
        first.focus();
        await press("ArrowRight");
        if (document.activeElement !== second) {
            throw new Error("Right did not focus next delivery");
        }
        await press("ArrowLeft");
        if (document.activeElement !== first) {
            throw new Error("Left did not focus previous delivery");
        }
        if (actions.length) throw new Error("navigation opened an action");
        card("%(multi_name)s").focus();
        await press("Enter");
        if (actions.length) throw new Error("card Enter guessed between two actions");
        const resumeButtons = (name) => [...card(name).querySelectorAll(
            "button[name='action_wms_resume']"
        )];
        const returnButton = resumeButtons("%(multi_name)s")
            .find((button) => button.textContent.includes("Return"));
        if (!returnButton) throw new Error("return button missing");
        await tabTo(returnButton);
        repeatedEnter(returnButton);
        if (actions.length) throw new Error("repeated Enter opened an action");
        await press("Enter");
        await checkAction(0, %(multi_id)d, "wms.pallet.issue.return.wizard", %(return_report_id)d);
        await actionService.doAction(listed);
        await waitFor(() => cards().length === 2, "kanban did not reopen");
        const pickButton = resumeButtons("%(multi_name)s")
            .find((button) => button.textContent.includes("Pick"));
        if (!pickButton) throw new Error("pick button missing");
        card("%(multi_name)s").focus();
        await tabTo(pickButton);
        await press("Enter");
        await checkAction(1, %(multi_id)d, "wiz.stock.barcodes.read.picking", %(pick_report_id)d);
        await actionService.doAction(listed);
        await waitFor(() => cards().length === 2, "kanban did not reopen after keyboard pick");
        resumeButtons("%(multi_name)s")
            .find((button) => button.textContent.includes("Return")).click();
        await checkAction(2, %(multi_id)d, "wms.pallet.issue.return.wizard", %(return_report_id)d);
        await actionService.doAction(listed);
        await waitFor(() => cards().length === 2, "kanban did not reopen after click return");
        const touchPickButton = resumeButtons("%(multi_name)s")
            .find((button) => button.textContent.includes("Pick"));
        if (!touchPickButton) throw new Error("touch pick button missing");
        touchPickButton.click();
        await checkAction(3, %(multi_id)d, "wiz.stock.barcodes.read.picking", %(pick_report_id)d);
        await actionService.doAction(listed);
        await waitFor(() => cards().length === 2, "kanban did not reopen after click pick");
        const singleCard = card("%(single_name)s");
        singleCard.focus();
        await press("Enter");
        await checkAction(4, %(single_id)d, "wiz.stock.barcodes.read.picking", 0);
        console.log("test successful");
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
})().catch((error) => console.error(error.stack || error.message));
"""
                % {
                    "type_id": self.picking_type_out.id,
                    "multi_id": multi.id,
                    "single_id": single.id,
                    "multi_name": multi.name,
                    "single_name": single.name,
                    "return_report_id": return_report.id,
                    "pick_report_id": pick_report.id,
                },
                ready="odoo.isReady",
                login=self.picker.login,
            )
        lines.invalidate_recordset(["qty_picked"])
        self.assertEqual(before, sorted((line.id, line.qty_picked) for line in lines))

    def test_list_has_one_card_with_each_live_action_and_return_first(self):
        picking, reserved, free = self._exit()
        first, second = reserved[0], reserved[1]
        return_report = self._report(picking, first, "needs_return")
        pick_report = self._report(picking, second)
        pick_report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Replacement checked"
        )
        return_report.original_location_id.barcode = "RESUME-RETURN-POS"
        before = [(line.id, line.qty_picked) for line in picking.move_line_ids]
        actions = picking.with_user(self.picker)._wms_resume_actions()
        self.assertEqual([(kind, report) for kind, report, _package in actions], [
            ("return", return_report), ("pick", pick_report),
        ])
        self.assertEqual(actions[0][2], first)
        self.assertEqual(actions[1][2], free)
        listed = self.picking_type_out.with_user(
            self.picker
        ).action_wms_resumable_deliveries()
        self.assertTrue(
            self.picking_type_out.with_user(self.picker).wms_has_resumable_deliveries
        )
        self.assertEqual(listed["display_name"], listed["name"])
        view = self.env.ref("wms_scan_enforce.view_picking_kanban_wms_resume")
        self.assertEqual(view.mode, "primary")
        self.assertEqual(listed["views"], [(view.id, "kanban")])
        self.assertIn("action_wms_resume_card", view.arch_db)
        self.assertIn("wms_resume_kanban", view.arch_db)
        self.assertEqual(
            self.env["stock.picking"].with_user(self.picker).search(
                listed["domain"]
            ), picking,
        )
        self.assertEqual(
            [item["report_id"] for item in picking.with_user(
                self.picker
            ).wms_resume_actions], [return_report.id, pick_report.id]
        )
        self.assertEqual(before, [
            (line.id, line.qty_picked) for line in picking.move_line_ids
        ])
        return_action = picking.with_user(self.picker).with_context(
            wms_resume_kind="return", wms_resume_report_id=return_report.id
        ).action_wms_resume()
        self.assertEqual(return_action["res_model"], "wms.pallet.issue.return.wizard")
        self.assertEqual(return_action["context"]["default_report_id"], return_report.id)
        with self.assertRaisesRegex(UserError, "Choose one of the pallet actions"):
            picking.with_user(self.picker).action_wms_resume_card()
        pick_action = picking.with_user(self.picker).with_context(
            wms_resume_kind="pick", wms_resume_report_id=pick_report.id
        ).action_wms_resume()
        self.assertEqual(pick_action["res_model"], "wiz.stock.barcodes.read.picking")

    def test_reassignment_and_consumed_action_are_rechecked(self):
        picking, reserved, free = self._exit()
        report = self._report(picking, reserved[0])
        self.assertFalse(picking.with_user(self.picker)._wms_resume_actions())
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Replacement checked"
        )
        self.assertEqual(len(picking.with_user(self.picker)._wms_resume_actions()), 1)
        self.assertEqual(
            picking.with_user(self.picker).action_wms_resume_card()["res_model"],
            "wiz.stock.barcodes.read.picking",
        )
        picking.user_id = self.other_picker
        self.assertFalse(picking.with_user(self.picker)._wms_resume_actions())
        listed = self.picking_type_out.with_user(
            self.picker
        ).action_wms_resumable_deliveries()
        self.assertFalse(self.env["stock.picking"].with_user(
            self.picker
        ).search(listed["domain"]))
        with self.assertRaises(UserError):
            picking.with_user(self.picker).with_context(
                wms_resume_kind="pick", wms_resume_report_id=report.id
            ).action_wms_resume()
        with self.assertRaises(UserError):
            picking.with_user(self.picker).action_wms_resume_card()

    def test_approved_replacement_reserved_by_another_delivery_is_not_ready(self):
        picking, reserved, free = self._exit()
        report = self._report(picking, reserved[0])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Replacement checked"
        )
        self.assertEqual(
            picking.with_user(self.picker)._wms_resume_actions()[0][2], free
        )
        product = picking.move_ids.product_id
        other = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.other_picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 30,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        other.action_confirm()
        other.action_assign()
        self.assertGreater(sum(free.quant_ids.mapped("reserved_quantity")), 0)
        self.assertFalse(picking.with_user(self.picker)._wms_resume_actions())
        listed = self.picking_type_out.with_user(
            self.picker
        ).action_wms_resumable_deliveries()
        self.assertFalse(self.env["stock.picking"].with_user(
            self.picker
        ).search(listed["domain"]))
