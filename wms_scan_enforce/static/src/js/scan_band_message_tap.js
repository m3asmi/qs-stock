// Copyright 2026 Qamar Soft
// License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
import { registry } from "@web/core/registry";

// L'écran de scan dense tient l'étape ou le refus de la bande sur une ligne
// tronquée. Un toucher l'affiche en entier, un second le replie (Rachid, par
// le lead, 2 novembre 2026). Un clic, pas un survol : un terminal tactile n'a
// pas de survol.
//
// stock_barcodes met à jour l'écran sur place, à chaque scan : l'élément du
// message reste, seul son contenu change. Un message ouvert est donc observé,
// et le message suivant repart replié, sur une ligne.
const OPEN = "wms_scan_band_message_open";
const observers = new WeakMap();

function fold(message) {
    message.classList.remove(OPEN);
    observers.get(message)?.disconnect();
    observers.delete(message);
}

function open(message) {
    message.classList.add(OPEN);
    const observer = new MutationObserver(() => fold(message));
    observer.observe(message, { childList: true, characterData: true, subtree: true });
    observers.set(message, observer);
}

export const scanBandMessageTapService = {
    start() {
        document.addEventListener("click", (event) => {
            const message = event.target.closest?.(".barcode-info .wms_scan_band_message");
            if (!message) {
                return;
            }
            if (message.classList.contains(OPEN)) {
                fold(message);
            } else {
                open(message);
            }
        });
    },
};

registry.category("services").add("wms_scan_band_message_tap", scanBandMessageTapService);
