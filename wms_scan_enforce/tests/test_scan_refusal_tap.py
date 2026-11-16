# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le refus de la bande se lit en entier d'un toucher.

L'écran dense tient l'étape ou le refus sur une ligne tronquée (revue mobile
du 2 novembre 2026). Rachid, par le lead, le même jour : un toucher sur le
message l'affiche en entier, un second le replie. Le geste est un clic, pas un
survol, qu'un terminal tactile n'a pas : ce test touche le message dans un
navigateur de 360 px.
"""

from odoo.tests import tagged

from .test_scan_screen_dense import ScanScreenDenseCase

TAP = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {product_id: %(product_id)d, lot_id: %(lot_id)d, package_id: %(package_id)d,
         message_type: "more_match",
         message: "%(package_name)s (Code-barres introuvable avec les valeurs sur cet écran)"}
    );
    await env.services.action.doAction(action);
    const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const deadline = Date.now() + 20000;
    let message = null;
    while (!(message = document.querySelector(".barcode-info .wms_scan_band_message"))
           && Date.now() < deadline) {
        await pause(100);
    }
    await pause(500);
    const faults = [];
    if (!message) {
        console.error("refusal tap: no message on the band");
        return;
    }
    const line = parseFloat(getComputedStyle(message).lineHeight) || 24;
    const state = () => ({
        height: message.getBoundingClientRect().height,
        cut: message.scrollWidth > message.clientWidth + 1,
    });
    const tap = async () => {
        const box = message.getBoundingClientRect();
        const hit = document.elementFromPoint(box.left + box.width / 2,
            box.top + box.height / 2);
        if (!hit || !message.contains(hit)) {
            faults.push("message not touchable (hit " + (hit ? hit.className : "none") + ")");
            return false;
        }
        hit.click();
        await pause(300);
        return true;
    };
    const rest = state();
    if (!rest.cut || rest.height > line * 1.5) {
        faults.push("at rest not one cut line: " + JSON.stringify(rest));
    }
    if (await tap()) {
        const open = state();
        if (open.cut || open.height < rest.height + line * 0.5) {
            faults.push("tap does not show it whole: " + JSON.stringify(open));
        }
        if (document.documentElement.scrollWidth > innerWidth) {
            faults.push("sideways scroll once open");
        }
        if (await tap()) {
            const folded = state();
            if (!folded.cut || Math.abs(folded.height - rest.height) > 1) {
                faults.push("second tap does not fold it: " + JSON.stringify(folded));
            }
        }
    }
    // La zone de toucher dépasse le texte : 10 px au-dessus de son centre, le
    // toucher ouvre le message ; 10 px au-dessous, il le replie. Elle ne
    // prend la place d'aucune autre cible : la quantité reste touchable.
    const range = document.createRange();
    range.selectNodeContents(message);
    const words = range.getBoundingClientRect();
    const middle = words.top + words.height / 2;
    // Au centre du texte qu'on voit : replié, le message est coupé en points
    // et la plage de ses mots déborde sa boîte (680 px dans 326 à 18 px,
    // revue MKZ du 16 novembre 2026) ; son centre tombait hors de la bande.
    const shown = message.getBoundingClientRect();
    const across = (Math.max(words.left, shown.left) + Math.min(words.right, shown.right)) / 2;
    const tapAt = async (dy) => {
        const hit = document.elementFromPoint(across, middle + dy);
        if (!hit || !message.contains(hit)) {
            faults.push("tap " + dy + " px from the text misses the message (hit "
                + (hit ? hit.className : "none") + ")");
            return false;
        }
        hit.click();
        await pause(300);
        return true;
    };
    if (await tapAt(-10) && state().cut) {
        faults.push("tap 10 px above the text does not open it");
    }
    if (await tapAt(10) && !state().cut) {
        faults.push("tap 10 px below the text does not fold it");
    }
    const quantity = document.querySelector("[name='product_qty'] input");
    if (!quantity) {
        faults.push("no quantity box");
    } else {
        const box = quantity.getBoundingClientRect();
        const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
        if (hit !== quantity) {
            faults.push("quantity not touchable (hit " + (hit ? hit.className : "none") + ")");
        }
    }
    // Un nouveau scan change le message sur place (stock_barcodes met à jour
    // l'enregistrement de l'écran, l'élément reste) : ouvert, il repart replié.
    if (await tap()) {
        const text = [...message.querySelectorAll("*"), message]
            .flatMap((node) => [...node.childNodes])
            .find((node) => node.nodeType === Node.TEXT_NODE && node.data.trim());
        if (!text) {
            faults.push("no text in the message");
        } else {
            text.data = "Autre refus, assez long pour ne pas tenir sur une seule ligne de 360 px";
            await pause(300);
            const next = state();
            if (!next.cut || Math.abs(next.height - rest.height) > 1) {
                faults.push("a new message stays open: " + JSON.stringify(next));
            }
        }
    }
    if (faults.length) {
        console.error("refusal tap: " + faults.join(", "));
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanRefusalTap360(ScanScreenDenseCase):
    browser_size = "360x740"

    def test_a_tap_shows_the_whole_refusal_and_a_second_folds_it(self):
        """Refus tronqué au repos ; touché, il s'affiche en entier, sans
        défilement de côté ; touché de nouveau, il se replie."""
        self.browser_js(
            "/odoo",
            TAP
            % {
                "picking_id": self.picking.id,
                "product_id": self.product.id,
                "lot_id": self.lot.id,
                "package_id": self.package.id,
                "package_name": self.package.name,
            },
            ready="odoo.isReady",
            login="admin",
        )
