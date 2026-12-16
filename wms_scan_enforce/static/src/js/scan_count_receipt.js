// Copyright 2026 Qamar Soft
// License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
import { StockBarcodesHandlerField } from "@stock_barcodes/utils/barcode_handler_field.esm";
import { onMounted } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { ConnectionLostError, rpcBus } from "@web/core/network/rpc";
import { patch } from "@web/core/utils/patch";
import { useBus } from "@web/core/utils/hooks";
import { ViewButton } from "@web/views/view_button/view_button";
import { StockBarcodesFormController } from "@stock_barcodes/views/form/form_controller.esm";

const uncertainCounts = new Set();
const awaitingCountReload = new Set();
const refusedCounts = new Set();
const inCountAction = new Set();
const lostWebSaves = new Set();
const lostCountResponses = new Set();
const reconcilingCounts = new Set();
const currentGenerations = new Map();
const wizardKey = (record) => `${record.resModel}:${record.resId}`;
const scanForm = () => document.querySelector(".o_form_view.wms_scan_dense");
const isPalletQrDetail = (barcode) => /^(?:Client|Article|Lot|DLC|Cartons): /.test(barcode);

function allowReconcileButtonOffline() {
    const mark = () => {
        const buttons = document.querySelectorAll(
            ".wms_scan_reconcile_notification .o_notification_buttons button"
        );
        for (const button of buttons) {
            // Only this read/reconcile action remains available while Odoo's
            // offline plugin disables all other buttons, including counts.
            button.setAttribute("data-available-offline", "");
        }
        return Boolean(buttons.length);
    };
    if (mark()) {
        return;
    }
    const observer = new MutationObserver(() => {
        if (mark()) {
            observer.disconnect();
        }
    });
    observer.observe(document.body, { childList: true, subtree: true });
    window.setTimeout(() => observer.disconnect(), 5000);
}

function showUncertain(component, record, barcode) {
    scanForm()?.classList.add("wms_scan_count_uncertain");
    component.env.services.notification.add(
        barcode
            ? _t("Scan %s was not submitted. Refresh the counted state before retrying.", barcode)
            : _t("Count result unknown. Refresh and check the counted quantity before retrying."),
        {
            type: "danger",
            sticky: true,
            className: "wms_scan_reconcile_notification",
            buttons: [{
                name: _t("Refresh counted state"),
                primary: true,
                onClick: async () => {
                    const key = wizardKey(record);
                    if (reconcilingCounts.has(key)) {
                        return;
                    }
                    reconcilingCounts.add(key);
                    try {
                        // The wizard row lock serializes this reconciliation
                        // with a count already running. A delayed count that
                        // starts later carries the older generation.
                        const state = await component.env.services.orm.call(
                            record.resModel, "wms_reconcile_count", [[record.resId]]
                        );
                        await component.env.model.load();
                        component.env.model.notify();
                        currentGenerations.set(key, Math.max(
                            currentGenerations.get(key) ?? 0,
                            state.generation,
                            component.env.model.root.data.wms_scan_generation ?? 0
                        ));
                        uncertainCounts.delete(key);
                        lostWebSaves.delete(key);
                        lostCountResponses.delete(key);
                        inCountAction.delete(key);
                        awaitingCountReload.delete(key);
                        clearRefused(record);
                        scanForm()?.classList.remove("wms_scan_count_uncertain");
                        component.env.services.notification.add(
                            _t("Check the counted quantity before scanning again."),
                            { type: "warning", sticky: true }
                        );
                    } finally {
                        reconcilingCounts.delete(key);
                    }
                },
            }],
        }
    );
    allowReconcileButtonOffline();
}

function showRefused(component, record, barcode, error) {
    refusedCounts.add(wizardKey(record));
    scanForm()?.classList.add("wms_scan_count_refused");
    const reason = error?.data?.message || error?.message;
    const message = barcode
        ? _t("Scan %s was refused. Check the error before scanning again.", barcode)
        : _t("Count refused. Check the error before scanning again.");
    component.env.services.notification.add(
        reason ? `${message} ${reason}` : message,
        { type: "danger", sticky: true }
    );
}

function clearRefused(record) {
    refusedCounts.delete(wizardKey(record));
    scanForm()?.classList.remove("wms_scan_count_refused");
}

// OCA writes the transient barcode before clicking this native object button.
// While its previous action runs, Odoo disables the button: a later physical
// read would otherwise overwrite the field without ever reaching the server.
patch(StockBarcodesHandlerField.prototype, {
    setup() {
        super.setup(...arguments);
        useBus(rpcBus, "RPC:RESPONSE", (event) => {
            const record = this.props.record;
            const { data, error } = event.detail;
            const params = data?.params;
            if (
                !record.data.wms_scan_count_guard_enabled ||
                params?.model !== record.resModel ||
                !params.args?.[0]?.includes(record.resId)
            ) {
                return;
            }
            const key = wizardKey(record);
            const responseGeneration = params.kwargs?.context?.wms_scan_enforce_generation;
            const displayedGeneration = Math.max(
                currentGenerations.get(key) ?? 0,
                record.data.wms_scan_generation ?? 0
            );
            if (
                ["dummy_on_barcode_scanned", "action_confirm"].includes(params.method) &&
                responseGeneration !== undefined &&
                Number(responseGeneration) < displayedGeneration
            ) {
                // A late response from an invalidated request describes a
                // previous scan, never the now displayed operation.
                return;
            }
            if (params.method === "web_save" && inCountAction.has(key) && error) {
                if (error instanceof ConnectionLostError) {
                    // Odoo's offline save returns true after this error. Stop
                    // the button before it reads a stale barcode.
                    lostWebSaves.add(key);
                    uncertainCounts.add(key);
                    showUncertain(this, record, this._wmsLastBarcode);
                } else {
                    showRefused(this, record, this._wmsLastBarcode, error);
                }
                inCountAction.delete(key);
            } else if (
                params.method === "onchange" &&
                this._wmsUpdatingBarcode &&
                params.args?.[2]?.includes(this.props.name) &&
                params.args?.[1]?.[this.props.name] === this._wmsUpdatingBarcode &&
                error instanceof ConnectionLostError
            ) {
                // Odoo swallows this onchange error. Its barcode field can
                // still contain the preceding pallet: never click the count.
                this._wmsOnchangeFailed = true;
                uncertainCounts.add(key);
                showUncertain(this, record, this._wmsUpdatingBarcode);
            } else if (["dummy_on_barcode_scanned", "action_confirm"].includes(params.method)) {
                inCountAction.delete(key);
                if (error instanceof ConnectionLostError) {
                    lostCountResponses.add(key);
                    uncertainCounts.add(key);
                    showUncertain(this, record);
                } else if (!error) {
                    // The native button stays disabled through its form reload.
                    // A lost web_read response after a committed action is
                    // still an unknown result on the old client record.
                    awaitingCountReload.add(key);
                } else {
                    awaitingCountReload.delete(key);
                    showRefused(this, record, null, error);
                }
            } else if (params.method === "web_read" && awaitingCountReload.has(key)) {
                awaitingCountReload.delete(key);
                if (error) {
                    uncertainCounts.add(key);
                    showUncertain(this, record);
                }
            }
        });
        onMounted(() => {
            if (uncertainCounts.has(wizardKey(this.props.record))) {
                scanForm()?.classList.add("wms_scan_count_uncertain");
            }
            if (refusedCounts.has(wizardKey(this.props.record))) {
                scanForm()?.classList.add("wms_scan_count_refused");
            }
        });
    },
    async onBarcodeScanned(event) {
        const record = this.props.record;
        if (
            record.resModel !== "wiz.stock.barcodes.read.picking" ||
            !record.data.wms_scan_count_guard_enabled
        ) {
            return super.onBarcodeScanned(event);
        }
        // These standalone lines of a pallet QR are informational. The server
        // ignores them too; they are never pallet reads to retry.
        if (isPalletQrDetail(event.detail.barcode)) {
            return;
        }
        if (uncertainCounts.has(wizardKey(record))) {
            showUncertain(this, record, event.detail.barcode);
            return;
        }
        if (this._wmsUpdatingBarcode) {
            this.env.services.notification.add(
                _t(
                    "Scan %s was not submitted. Wait for the current action, then scan it again.",
                    event.detail.barcode
                ),
                { type: "warning", sticky: true }
            );
            return;
        }
        const button = document.querySelector(
            ".wms_scan_dense #dummy_on_barcode_scanned"
        );
        if (!button || button.disabled) {
            this.env.services.notification.add(
                _t(
                    "Scan %s was not submitted. Wait for the current action, then scan it again.",
                    event.detail.barcode
                ),
                { type: "warning", sticky: true }
            );
            return;
        }
        awaitingCountReload.delete(wizardKey(record));
        clearRefused(record);
        const barcode = event.detail.barcode;
        const intent = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
        this._wmsLastBarcode = barcode;
        this._wmsUpdatingBarcode = barcode;
        this._wmsOnchangeFailed = false;
        scanForm()?.classList.add("wms_scan_count_updating");
        try {
            await record.update({ [this.props.name]: barcode, wms_scan_intent: intent });
            if (this._wmsOnchangeFailed || uncertainCounts.has(wizardKey(record))) {
                return;
            }
            const readyButton = document.querySelector(
                ".wms_scan_dense #dummy_on_barcode_scanned"
            );
            if (!readyButton || readyButton.disabled) {
                this.env.services.notification.add(
                    _t(
                        "Scan %s was not submitted. Wait for the current action, then scan it again.",
                        barcode
                    ),
                    { type: "warning", sticky: true }
                );
                return;
            }
            readyButton.click();
        } catch (error) {
            if (error instanceof ConnectionLostError) {
                uncertainCounts.add(wizardKey(record));
                showUncertain(this, record, barcode);
            } else {
                showRefused(this, record, barcode, error);
            }
        } finally {
            this._wmsUpdatingBarcode = null;
            scanForm()?.classList.remove("wms_scan_count_updating");
        }
    },
});

patch(ViewButton.prototype, {
    onClick(event, newWindow) {
        const record = this.props.record;
        if (
            this.clickParams.name === "action_confirm" &&
            record && uncertainCounts.has(wizardKey(record))
        ) {
            showUncertain(this, record);
            return;
        }
        if (this.clickParams.name === "action_confirm" && record) {
            awaitingCountReload.delete(wizardKey(record));
            clearRefused(record);
        }
        if (
            ["dummy_on_barcode_scanned", "action_confirm"].includes(this.clickParams.name) &&
            record?.data.wms_scan_count_guard_enabled
        ) {
            inCountAction.add(wizardKey(record));
        }
        return super.onClick(event, newWindow);
    },
});

patch(StockBarcodesFormController.prototype, {
    async beforeExecuteActionButton(clickParams) {
        const record = this.model.root;
        const countAction = ["dummy_on_barcode_scanned", "action_confirm"].includes(
            clickParams.name
        ) && record.resModel === "wiz.stock.barcodes.read.picking" &&
            record.data.wms_scan_count_guard_enabled;
        if (countAction && clickParams.name === "action_confirm") {
            // Flush the field's pending input and onchange before taking the
            // operator's quantity. The native save does this too, but later.
            await record.isDirty();
        }
        // The native form save can finish, then an older offline web_save can
        // overwrite the wizard before action_confirm. Keep the operator's
        // quantity from the click, before any save or reload changes the form.
        const intendedQuantity = countAction && clickParams.name === "action_confirm"
            ? record.data.product_qty : undefined;
        const saved = await super.beforeExecuteActionButton(clickParams);
        const key = wizardKey(record);
        if (countAction && (saved === false || lostWebSaves.has(key))) {
            inCountAction.delete(key);
            if (
                saved === false && !lostWebSaves.has(key) &&
                !uncertainCounts.has(key) && !refusedCounts.has(key)
            ) {
                showRefused(this, record, null, {
                    message: _t("Correct the highlighted field before retrying."),
                });
            }
            return false;
        }
        if (intendedQuantity !== undefined) {
            // Odoo evaluates buttonContext after beforeExecuteActionButton.
            // This value overrides any later form-context evaluation.
            clickParams.buttonContext = {
                ...clickParams.buttonContext,
                wms_scan_enforce_quantity: intendedQuantity,
            };
        }
        return saved;
    },
});
