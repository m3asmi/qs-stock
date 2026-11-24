# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""A rapid second hardware read is reported before OCA mutates the form."""

from odoo.tests import tagged

from .test_scan_screen_dense import ScanScreenDenseCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanCountReceiptClient(ScanScreenDenseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        picking_type = cls.picking.picking_type_id
        picking_type.company_id.wms_3pl = True
        picking_type.wms_scan_required = True

    def test_busy_hardware_read_names_ignored_code(self):
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {wms_scan_count_success: true, wms_scan_count_receipt: "Recorded · P · +10 Units"}
    );
    await env.services.action.doAction(action);
    const find = (selector) => document.querySelector(selector);
    const deadline = Date.now() + 20000;
    while (!find(".wms_scan_dense #dummy_on_barcode_scanned") && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 50));
    }
    const button = find(".wms_scan_dense #dummy_on_barcode_scanned");
    if (!button) {
        throw new Error("scan button missing");
    }
    button.disabled = true;
    if (getComputedStyle(find(".wms_scan_count_receipt")).display !== "none" ||
        getComputedStyle(find(".wms_scan_count_pending")).display === "none") {
        throw new Error("previous receipt remains visible while scan is pending");
    }
    const read = (barcode) => {
        for (const key of barcode) {
            document.body.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true}));
        }
        document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
    };
    for (const detail of ["Client: A", "Article: Widget", "Lot: L1", "DLC: 2027", "Cartons: 12"]) {
        read(detail);
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
    if (find(".o_notification")) {
        throw new Error("QR detail line requested a retry while the pallet is pending");
    }
    const barcode = "BUSY-PALLET-595";
    read(barcode);
    while (!find(".o_notification") && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 50));
    }
    const notification = find(".o_notification")?.textContent || "";
    if (!notification.includes(barcode) || !notification.includes("scan it again")) {
        throw new Error("busy scan was not reported: " + notification);
    }
    console.log("test successful");
})().catch((error) => console.error(error.message));
"""
            % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_lost_count_response_blocks_retry_until_refresh(self):
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.action.doAction(action);
    const button = document.querySelector(".wms_scan_dense #dummy_on_barcode_scanned");
    if (!button) {
        throw new Error("scan button missing");
    }
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    let calls = 0;
    let delayed = null;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        if (this.wmsCountUrl?.includes("/dummy_on_barcode_scanned")) {
            calls++;
            delayed = {request: this, args, body: JSON.parse(args[0])};
            setTimeout(() => this.dispatchEvent(new Event("error")), 0);
            return;
        }
        return originalSend.apply(this, args);
    };
    const read = (code) => {
        for (const key of code) {
            document.body.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true}));
        }
        document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
    };
    try {
        read("FIRST-PALLET-595");
        const deadline = Date.now() + 20000;
        while ((!document.body.textContent.includes("Refresh counted state") || button.disabled)
                && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        if (!document.body.textContent.includes("Refresh counted state")) {
            throw new Error("lost response did not lock the count");
        }
        const beforeDetails = document.querySelectorAll(
            ".wms_scan_reconcile_notification"
        ).length;
        read("Lot: QR-DETAIL");
        await new Promise((resolve) => setTimeout(resolve, 100));
        if (document.querySelectorAll(".wms_scan_reconcile_notification").length !==
            beforeDetails) {
            throw new Error("QR detail line requested reconciliation as a pallet read");
        }
        read("SECOND-PALLET-595");
        await new Promise((resolve) => setTimeout(resolve, 300));
        if (calls !== 1 || !document.body.textContent.includes("SECOND-PALLET-595")) {
            throw new Error("uncertain count was resubmitted or unnamed: " + calls);
        }
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
    if (!delayed?.body.params.kwargs.context.wms_scan_enforce_generation) {
        throw new Error("count button did not carry its original generation");
    }
    const refresh = [...document.querySelectorAll(".o_notification button")]
        .find((item) => item.textContent.includes("Refresh counted state"));
    if (!refresh) {
        throw new Error("explicit refresh action missing");
    }
    const available = Date.now() + 5000;
    while (refresh.disabled && Date.now() < available) {
        await new Promise((resolve) => setTimeout(resolve, 50));
    }
    if (refresh.disabled) {
        throw new Error("reconciliation action remained disabled offline");
    }
    let reconcileCalls = 0;
    let heldReconcile = null;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        if (this.wmsCountUrl?.includes("/wms_reconcile_count")) {
            reconcileCalls++;
            if (!heldReconcile) {
                heldReconcile = {request: this, args};
                return;
            }
        }
        return originalSend.apply(this, args);
    };
    try {
        refresh.click();
        const started = Date.now() + 5000;
        while (!heldReconcile && Date.now() < started) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        if (!heldReconcile) {
            throw new Error("reconciliation RPC was not sent");
        }
        refresh.click();
        await new Promise((resolve) => setTimeout(resolve, 100));
        originalSend.apply(heldReconcile.request, heldReconcile.args);
        if (reconcileCalls !== 1) {
            throw new Error("double tap sent two reconciliation RPCs: " + reconcileCalls);
        }
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
    const reconciled = Date.now() + 20000;
    while (document.querySelector(".wms_scan_count_uncertain") && Date.now() < reconciled) {
        await new Promise((resolve) => setTimeout(resolve, 50));
    }
    if (document.querySelector(".wms_scan_count_uncertain")) {
        throw new Error("explicit reconciliation failed");
    }
    const lateResult = await new Promise((resolve, reject) => {
        delayed.request.addEventListener("load", () => {
            resolve(JSON.parse(delayed.request.response));
        }, {once: true});
        delayed.request.addEventListener("error", reject, {once: true});
        originalSend.apply(delayed.request, delayed.args);
    });
    if (
        lateResult.error?.data?.name !== "odoo.exceptions.UserError" ||
        document.querySelector(".wms_scan_count_refused")
    ) {
        throw new Error("late count was accepted or mislabeled as the current scan");
    }
    console.log("test successful");
})().catch((error) => console.error(error.message));
"""
            % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_lost_post_count_reload_keeps_result_uncertain(self):
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {wms_scan_count_success: true, wms_scan_count_receipt: "Recorded · OLD · +10 Units"}
    );
    await env.services.action.doAction(action);
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    let countCalls = 0;
    let reloadLost = false;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        if (this.wmsCountUrl?.includes("/dummy_on_barcode_scanned")) {
            countCalls++;
        }
        if (countCalls && !reloadLost && this.wmsCountUrl?.includes("/web_read")) {
            reloadLost = true;
            setTimeout(() => this.dispatchEvent(new Event("error")), 0);
            return;
        }
        return originalSend.apply(this, args);
    };
    const read = (code) => {
        for (const key of code) {
            document.body.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true}));
        }
        document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
    };
    try {
        read("UNKNOWN-PALLET-595");
        const deadline = Date.now() + 20000;
        while (!document.querySelector(".wms_scan_count_uncertain") && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        const oldReceipt = document.querySelector(".wms_scan_count_receipt");
        if (!reloadLost || !oldReceipt ||
            getComputedStyle(oldReceipt).display !== "none") {
            throw new Error("lost reload left old receipt visible");
        }
        read("SECOND-PALLET-595");
        await new Promise((resolve) => setTimeout(resolve, 300));
        if (countCalls !== 1) {
            throw new Error("scan retried before a successful reread: " + countCalls);
        }
        console.log("test successful");
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
})().catch((error) => console.error(error.message));
"""
            % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_lost_barcode_onchange_never_submits_previous_pallet(self):
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {barcode: "PALLET-P", wms_scan_count_success: true,
         wms_scan_count_receipt: "Recorded · PALLET-P · +10 Units"}
    );
    await env.services.action.doAction(action);
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    let countCalls = 0;
    let onchangeLost = false;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        if (this.wmsCountUrl?.includes("/dummy_on_barcode_scanned")) {
            countCalls++;
        }
        if (!onchangeLost && this.wmsCountUrl?.includes("/onchange") &&
            args[0]?.includes("PALLET-Q")) {
            onchangeLost = true;
            setTimeout(() => this.dispatchEvent(new Event("error")), 0);
            return;
        }
        return originalSend.apply(this, args);
    };
    try {
        for (const key of "PALLET-Q") {
            document.body.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true}));
        }
        document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
        const deadline = Date.now() + 20000;
        while (!document.querySelector(".wms_scan_count_uncertain") && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        const oldReceipt = document.querySelector(".wms_scan_count_receipt");
        if (!onchangeLost || countCalls || !oldReceipt ||
            getComputedStyle(oldReceipt).display !== "none" ||
            !document.body.textContent.includes("PALLET-Q")) {
            throw new Error("lost onchange submitted stale pallet or hid no warning");
        }
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
    const refresh = [...document.querySelectorAll(".o_notification button")]
        .find((button) => button.textContent.includes("Refresh counted state"));
    if (!refresh) {
        throw new Error("explicit refresh action missing");
    }
    const buttonReady = Date.now() + 5000;
    while (refresh.disabled && Date.now() < buttonReady) {
        await new Promise((resolve) => setTimeout(resolve, 50));
    }
    if (refresh.disabled) {
        throw new Error("reconciliation action remained disabled offline");
    }
    refresh.click();
    const refreshed = Date.now() + 20000;
    while (document.querySelector(".wms_scan_count_uncertain") && Date.now() < refreshed) {
        await new Promise((resolve) => setTimeout(resolve, 50));
    }
    if (document.querySelector(".wms_scan_count_uncertain")) {
        throw new Error("explicit reread failed");
    }
    const clean = Date.now() + 5000;
    while (document.querySelector(".o_form_dirty") && Date.now() < clean) {
        await new Promise((resolve) => setTimeout(resolve, 50));
    }
    if (document.querySelector(".o_form_dirty")) {
        throw new Error("lost onchange form remained dirty after refresh");
    }
    console.log("test successful");
})().catch((error) => console.error(error.message));
"""
            % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_onchange_refusal_shows_its_server_reason(self):
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {product_id: %(product_id)d, manual_entry: true, product_qty: 3}
    );
    await env.services.action.doAction(action);
    const quantity = document.querySelector("[name='product_qty'] input");
    if (!quantity || quantity.readOnly) {
        throw new Error("partial quantity input unavailable");
    }
    quantity.value = "7";
    quantity.dispatchEvent(new Event("input", {bubbles: true}));
    quantity.dispatchEvent(new Event("change", {bubbles: true}));
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    let rejected = false;
    let countCalls = 0;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        if (this.wmsCountUrl?.includes("/dummy_on_barcode_scanned")) {
            countCalls++;
        }
        if (!rejected && this.wmsCountUrl?.includes("/onchange") &&
            args[0]?.includes("PALLET-REJECTED")) {
            rejected = true;
            Object.defineProperty(this, "response", {configurable: true,
                value: JSON.stringify({error: {code: 200, message: "Access Error",
                    data: {name: "odoo.exceptions.AccessError",
                        message: "This pallet is reserved for another operator"}}})});
            setTimeout(() => this.dispatchEvent(new Event("load")), 0);
            return;
        }
        return originalSend.apply(this, args);
    };
    try {
        for (const key of "PALLET-REJECTED") {
            document.body.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true}));
        }
        document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
        const deadline = Date.now() + 20000;
        while (!document.body.textContent.includes("This pallet is reserved for another operator")
                && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        if (!rejected || countCalls ||
            !document.querySelector(".wms_scan_count_refused") ||
            !document.body.textContent.includes("This pallet is reserved for another operator") ||
            quantity.value !== "7") {
            throw new Error("onchange refusal hid its server reason or submitted a count");
        }
        await env.services.action.doAction(action, {forceLeave: true});
        const clean = Date.now() + 5000;
        while (document.querySelector(".o_form_dirty") && Date.now() < clean) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        if (document.querySelector(".o_form_dirty")) {
            throw new Error("refused onchange form remained dirty after discard");
        }
        console.log("test successful");
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
})().catch((error) => console.error(error.message));
"""
            % {"picking_id": self.picking.id, "product_id": self.product.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_access_refusal_after_old_success_hides_old_receipt(self):
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {barcode: "PALLET-A", wms_scan_count_success: true,
         wms_scan_count_receipt: "Recorded · PALLET-A · +10 Units"}
    );
    await env.services.action.doAction(action);
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    let refused = false;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        if (!refused && this.wmsCountUrl?.includes("/dummy_on_barcode_scanned")) {
            refused = true;
            Object.defineProperty(this, "response", {
                configurable: true,
                value: JSON.stringify({error: {
                    code: 200, message: "Access Error",
                    data: {name: "odoo.exceptions.AccessError", message: "Access denied"}
                }})
            });
            setTimeout(() => this.dispatchEvent(new Event("load")), 0);
            return;
        }
        return originalSend.apply(this, args);
    };
    try {
        for (const key of "PALLET-B") {
            document.body.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true}));
        }
        document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
        const deadline = Date.now() + 20000;
        while (!document.querySelector(".wms_scan_count_refused") && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        const receipt = document.querySelector(".wms_scan_count_receipt");
        const green = document.querySelector(".wms_scan_band_counted");
        const label = document.querySelector(".wms_scan_count_refused_text");
        if (!refused || !receipt || !green || !label ||
            getComputedStyle(receipt).display !== "none" ||
            getComputedStyle(green).display !== "none" ||
            getComputedStyle(label).display === "none") {
            throw new Error("A's success remains visible after B was refused");
        }
        // Discard the rejected barcode without autosaving it on navigation.
        await env.services.action.doAction(action, {forceLeave: true});
        const clean = Date.now() + 5000;
        while (document.querySelector(".o_form_dirty") && Date.now() < clean) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        if (document.querySelector(".o_form_dirty")) {
            throw new Error("refused barcode form remained dirty after discard");
        }
        console.log("test successful");
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
})().catch((error) => console.error(error.message));
"""
            % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_invalid_quantity_does_not_restore_old_receipt(self):
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {product_id: %(product_id)d, manual_entry: true, product_qty: 3}
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {wms_scan_count_success: true,
         wms_scan_count_receipt: "Recorded · PALLET-A · +3 Units"}
    );
    await env.services.action.doAction(action);
    const oldReceipt = document.querySelector(".wms_scan_count_receipt");
    const oldGreen = document.querySelector(".wms_scan_band_counted");
    if (!oldReceipt || !oldGreen ||
        getComputedStyle(oldReceipt).display === "none" ||
        getComputedStyle(oldGreen).display === "none") {
        throw new Error("previous accepted result is not visible before invalid input");
    }
    const quantity = [...document.querySelectorAll("[name='product_qty'] input")]
        .find((item) => !item.readOnly && item.getClientRects().length);
    const confirm = document.querySelector("button[name='action_confirm']");
    if (!quantity || !confirm || confirm.disabled) {
        throw new Error("editable quantity and confirm are missing");
    }
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    let countCalls = 0;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        if (this.wmsCountUrl?.includes("/action_confirm")) {
            countCalls++;
        }
        return originalSend.apply(this, args);
    };
    try {
        quantity.value = "not-a-number";
        quantity.dispatchEvent(new Event("input", {bubbles: true}));
        quantity.dispatchEvent(new Event("change", {bubbles: true}));
        await new Promise((resolve) => setTimeout(resolve, 100));
        confirm.click();
        const deadline = Date.now() + 10000;
        while (!document.querySelector(".wms_scan_count_refused") && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        const receipt = document.querySelector(".wms_scan_count_receipt");
        const green = document.querySelector(".wms_scan_band_counted");
        if (countCalls || !receipt || !green ||
            getComputedStyle(receipt).display !== "none" ||
            getComputedStyle(green).display !== "none" ||
            !document.querySelector(".wms_scan_count_refused")) {
            throw new Error("invalid quantity reused the old counted receipt: " +
                JSON.stringify({countCalls, receipt: receipt && getComputedStyle(receipt).display,
                    green: green && getComputedStyle(green).display,
                    refused: Boolean(document.querySelector(".wms_scan_count_refused")),
                    value: quantity.value}));
        }
        quantity.value = "3";
        quantity.dispatchEvent(new Event("input", {bubbles: true}));
        quantity.dispatchEvent(new Event("change", {bubbles: true}));
        await env.services.action.doAction(action);
        console.log("test successful");
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
})().catch((error) => console.error(error.message));
"""
            % {"picking_id": self.picking.id, "product_id": self.product.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_lost_web_save_cannot_count_previous_barcode(self):
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {barcode: "PALLET-P", wms_scan_count_success: true,
         wms_scan_count_receipt: "Recorded · PALLET-P · +10 Units"}
    );
    await env.services.action.doAction(action);
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    let saveLost = false;
    let countCalls = 0;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        if (this.wmsCountUrl?.includes("/dummy_on_barcode_scanned")) {
            countCalls++;
        }
        if (!saveLost && this.wmsCountUrl?.includes("/web_save") &&
            args[0]?.includes("PALLET-Q")) {
            saveLost = true;
            setTimeout(() => this.dispatchEvent(new Event("error")), 0);
            return;
        }
        return originalSend.apply(this, args);
    };
    try {
        for (const key of "PALLET-Q") {
            document.body.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true}));
        }
        document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
        const deadline = Date.now() + 20000;
        while (!document.querySelector(".wms_scan_count_uncertain") && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        await new Promise((resolve) => setTimeout(resolve, 300));
        const receipt = document.querySelector(".wms_scan_count_receipt");
        if (!saveLost || countCalls || !receipt ||
            getComputedStyle(receipt).display !== "none") {
            throw new Error("lost web_save submitted stale pallet or reused old receipt: "
                + countCalls);
        }
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
    const refresh = [...document.querySelectorAll(".o_notification button")]
        .find((button) => button.textContent.includes("Refresh counted state"));
    if (!refresh) {
        throw new Error("explicit refresh action missing");
    }
    const buttonReady = Date.now() + 5000;
    while (refresh.disabled && Date.now() < buttonReady) {
        await new Promise((resolve) => setTimeout(resolve, 50));
    }
    if (refresh.disabled) {
        throw new Error("reconciliation action remained disabled offline");
    }
    refresh.click();
    const refreshed = Date.now() + 20000;
    while (document.querySelector(".wms_scan_count_uncertain") && Date.now() < refreshed) {
        await new Promise((resolve) => setTimeout(resolve, 50));
    }
    if (document.querySelector(".wms_scan_count_uncertain")) {
        throw new Error("explicit reread failed");
    }
    console.log("test successful");
})().catch((error) => console.error(error.message));
"""
            % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_delayed_save_cannot_replace_the_next_scan_before_count(self):
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.action.doAction(action);
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    let oldSave = null;
    let nextCount = null;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        if (!oldSave && this.wmsCountUrl?.includes("/web_save") &&
            args[0]?.includes("PALLET-Q")) {
            oldSave = {request: this, args, body: JSON.parse(args[0])};
            setTimeout(() => this.dispatchEvent(new Event("error")), 0);
            return;
        }
        if (!nextCount && this.wmsCountUrl?.includes("/dummy_on_barcode_scanned")) {
            nextCount = {request: this, args, body: JSON.parse(args[0])};
            return;
        }
        return originalSend.apply(this, args);
    };
    const read = (code) => {
        for (const key of code) {
            document.body.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true}));
        }
        document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
    };
    const waitFor = async (predicate, name) => {
        const deadline = Date.now() + 20000;
        while (!predicate() && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        if (!predicate()) {
            throw new Error(name);
        }
    };
    const deliver = ({request, args}) => new Promise((resolve, reject) => {
        request.addEventListener("load", () => resolve(JSON.parse(request.response)),
            {once: true});
        request.addEventListener("error", reject, {once: true});
        originalSend.apply(request, args);
    });
    try {
        read("PALLET-Q");
        await waitFor(() => oldSave && document.querySelector(".wms_scan_count_uncertain"),
            "Q save was not held");
        const refreshButton = () => [...document.querySelectorAll(".o_notification button")]
            .find((item) => item.textContent.includes("Refresh counted state"));
        await waitFor(() => refreshButton() && !refreshButton().disabled,
            "reconciliation unavailable");
        const refresh = refreshButton();
        refresh.click();
        await waitFor(() => !document.querySelector(".wms_scan_count_uncertain"),
            "reconciliation failed");
        read("PALLET-R");
        await waitFor(() => nextCount, "R was not saved and counted");
        const expected = nextCount.body.params.kwargs.context.wms_scan_enforce_intent;
        if (!expected || oldSave.body.params.args[1].wms_scan_intent === expected) {
            throw new Error("the two reads did not carry distinct intentions");
        }
        const saved = await deliver(oldSave);
        if (saved.error) {
            throw new Error("the deliberately delayed Q save was rejected before the count");
        }
        const counted = await deliver(nextCount);
        if (counted.error?.data?.name !== "odoo.exceptions.UserError") {
            throw new Error("R button counted the overwritten Q barcode");
        }
        console.log("test successful");
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
})().catch((error) => console.error(error.message));
"""
            % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_delayed_quantity_save_cannot_replace_same_pallet_amount(self):
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {product_id: %(product_id)d, package_id: %(package_id)d,
         manual_entry: true, product_qty: 0, wms_scan_intent: "same-pallet-read"}
    );
    await env.services.action.doAction(action);
    const quantity = [...document.querySelectorAll("[name='product_qty'] input")]
        .find((item) => !item.readOnly && item.getClientRects().length);
    const confirm = document.querySelector("button[name='action_confirm']");
    if (!quantity || !confirm || confirm.disabled) {
        throw new Error("same-pallet partial quantity form is unavailable");
    }
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    let oldSave = null;
    let newSaveSeen = false;
    let nextCount = null;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        const body = args[0] && JSON.parse(args[0]);
        const amount = body?.params?.args?.[1]?.product_qty;
        if (!oldSave && this.wmsCountUrl?.includes("/web_save") && amount === 10) {
            oldSave = {request: this, args, body};
            setTimeout(() => this.dispatchEvent(new Event("error")), 0);
            return;
        }
        if (this.wmsCountUrl?.includes("/web_save") && amount === 5) {
            newSaveSeen = true;
        }
        if (!nextCount && this.wmsCountUrl?.includes("/action_confirm")) {
            nextCount = {request: this, args, body};
            return;
        }
        return originalSend.apply(this, args);
    };
    const waitFor = async (predicate, name) => {
        const deadline = Date.now() + 20000;
        while (!predicate() && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        if (!predicate()) {
            throw new Error(name);
        }
    };
    const setQuantity = async (value) => {
        quantity.value = String(value);
        quantity.dispatchEvent(new Event("input", {bubbles: true}));
        quantity.dispatchEvent(new Event("change", {bubbles: true}));
        await new Promise((resolve) => setTimeout(resolve, 100));
    };
    const deliver = ({request, args}) => new Promise((resolve, reject) => {
        request.addEventListener("load", () => {
            resolve(JSON.parse(request.response));
        }, {once: true});
        request.addEventListener("error", reject, {once: true});
        originalSend.apply(request, args);
    });
    try {
        await setQuantity(10);
        confirm.click();
        await waitFor(() => oldSave && document.querySelector(".wms_scan_count_uncertain"),
            "quantity 10 save was not held");
        const refreshButton = () => [...document.querySelectorAll(".o_notification button")]
            .find((item) => item.textContent.includes("Refresh counted state"));
        await waitFor(() => refreshButton() && !refreshButton().disabled,
            "reconciliation unavailable");
        const refresh = refreshButton();
        refresh.click();
        await waitFor(() => !document.querySelector(".wms_scan_count_uncertain"),
            "reconciliation failed");
        await setQuantity(5);
        confirm.click();
        await waitFor(() => nextCount, "quantity 5 confirm was not submitted");
        if (!newSaveSeen ||
            nextCount.body.params.kwargs.context.wms_scan_enforce_quantity !== 5) {
            throw new Error("confirmation did not keep the intended quantity 5");
        }
        const saved = await deliver(oldSave);
        if (saved.error) {
            throw new Error("old save was rejected before the guarded confirmation");
        }
        const counted = await deliver(nextCount);
        if (counted.error?.data?.name !== "odoo.exceptions.UserError" ||
            !counted.error.data.message.includes("quantity changed")) {
            throw new Error("confirmation accepted the delayed quantity 10");
        }
        console.log("test successful");
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
})().catch((error) => console.error(error.message));
"""
            % {
                "picking_id": self.picking.id,
                "product_id": self.product.id,
                "package_id": self.package.id,
            },
            ready="odoo.isReady",
            login="admin",
        )

    def test_confirm_waits_for_edited_partial_quantity(self):
        """The first tap counts the quantity still entering the form."""
        self.env["stock.quant"].create({
            "product_id": self.product.id,
            "location_id": self.picking.location_id.id,
            "lot_id": self.lot.id,
            "package_id": self.package.id,
            "quantity": 30,
        })
        self.picking.action_confirm()
        self.picking.action_assign()
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.action.doAction(action);
    const read = (code) => {
        for (const key of code) {
            document.body.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true}));
        }
        document.body.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
    };
    const waitFor = async (predicate, name) => {
        const deadline = Date.now() + 20000;
        while (!predicate() && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 50));
        }
        if (!predicate()) {
            throw new Error(name);
        }
    };
    read("%(package_name)s");
    await waitFor(() => document.querySelector(".o_form_view")?.textContent
        .includes("%(package_name)s") &&
        !document.querySelector(".wms_scan_count_updating"), "pallet scan did not settle");
    const quantity = [...document.querySelectorAll("[name='product_qty'] input")]
        .find((item) => !item.readOnly && item.getClientRects().length);
    const confirm = document.querySelector("button[name='action_confirm']");
    if (!quantity || !confirm || confirm.disabled) {
        throw new Error("partial quantity form is unavailable");
    }
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    let pendingOnchange = null;
    let firstOnchangeDone = false;
    let confirmResponse = null;
    XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.wmsCountUrl = url;
        return originalOpen.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function(...args) {
        if (this.wmsCountUrl?.includes("/onchange") &&
            args[0]?.includes('"product_qty":3')) {
            this.addEventListener("loadend", () => { firstOnchangeDone = true; },
                {once: true});
        }
        if (!pendingOnchange && this.wmsCountUrl?.includes("/onchange") &&
            args[0]?.includes('"product_qty":7')) {
            pendingOnchange = {request: this, args};
            return;
        }
        if (this.wmsCountUrl?.includes("/action_confirm")) {
            this.addEventListener("load", () => {
                confirmResponse = JSON.parse(this.response);
            }, {once: true});
        }
        return originalSend.apply(this, args);
    };
    try {
        quantity.value = "3";
        quantity.dispatchEvent(new Event("input", {bubbles: true}));
        quantity.dispatchEvent(new Event("change", {bubbles: true}));
        await waitFor(() => firstOnchangeDone && quantity.value === "3",
            "first quantity did not settle");
        quantity.value = "7";
        quantity.dispatchEvent(new Event("input", {bubbles: true}));
        quantity.dispatchEvent(new Event("change", {bubbles: true}));
        await waitFor(() => pendingOnchange, "quantity 7 onchange was not held");
        confirm.click();
        originalSend.apply(pendingOnchange.request, pendingOnchange.args);
        await waitFor(() => confirmResponse, "confirmation did not reach the server");
        if (confirmResponse.error) {
            throw new Error("first confirmation refused: " + confirmResponse.error.data.message);
        }
        await waitFor(() => document.querySelector(".wms_scan_count_receipt")?.textContent
            .includes("%(package_name)s") &&
            document.querySelector(".wms_scan_count_receipt")?.textContent.includes("+7"),
            "first confirmation did not record +7 on the scanned pallet");
        if (document.querySelector(".wms_scan_count_refused")) {
            throw new Error("valid edited quantity was refused");
        }
        console.log("test successful");
    } finally {
        XMLHttpRequest.prototype.open = originalOpen;
        XMLHttpRequest.prototype.send = originalSend;
    }
})().catch((error) => console.error(error.message));
"""
            % {"picking_id": self.picking.id, "package_name": self.package.name},
            ready="odoo.isReady",
            login="admin",
        )
        self.assertEqual(sum(self.picking.move_line_ids.mapped("qty_picked")), 7)
        self.assertEqual(sum(self.picking.move_line_ids.filtered(
            lambda line: line.package_id == self.package
        ).mapped("qty_picked")), 7)
