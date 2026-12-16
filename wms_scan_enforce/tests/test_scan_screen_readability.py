# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'écran de scan d'une sortie se lit, au PC comme au téléphone.

Revue du 2 novembre 2026, demandée par Rachid (« même les textes ne sont pas
visibles ») : sur la bande violette, le transfert et le client sortaient en
couleur de lien, violet sur violet (contraste 1,17:1) ; le libellé
« Enregistrer » de la barre du bas, blanc sur vert à 12 px, restait sous
4,5:1 ; au PC, les champs Article et Lot n'avaient aucune largeur à côté de
leur intitulé. Seul le rendu du client web le montre : ces tests mesurent dans
un navigateur.
"""

from odoo.fields import Command
from odoo.tests import HttpCase, tagged

# Contraste WCAG du texte d'un élément sur le fond opaque de ses ancêtres.
MEASURE = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {product_id: %(product_id)d}
    );
    await env.services.action.doAction(action);
    const find = (selector) => document.querySelector(selector);
    const deadline = Date.now() + 20000;
    while (!find(".barcode-info [name='partner_id'] a, .barcode-info [name='partner_id'] span")
           && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    const rgb = (color) => (color.match(/[\\d.]+/g) || []).map(Number);
    const background = (element) => {
        for (let node = element; node; node = node.parentElement) {
            const color = rgb(getComputedStyle(node).backgroundColor);
            if (color.length === 3 || color[3] === 1) {
                return color;
            }
        }
        return [255, 255, 255];
    };
    const luminance = ([r, g, b]) => {
        const channel = (value) => {
            value /= 255;
            return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
        };
        return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
    };
    const contrast = (element) => {
        const back = luminance(background(element));
        const text = luminance(rgb(getComputedStyle(element).color));
        return (Math.max(back, text) + 0.05) / (Math.min(back, text) + 0.05);
    };
    const texts = {
        transfer: ".barcode-info [name='picking_id'] a, .barcode-info [name='picking_id'] span",
        client: ".barcode-info [name='partner_id'] a, .barcode-info [name='partner_id'] span",
        save: "button[name='action_confirm'] .wms_scan_bar_label",
    };
    const faults = [];
    for (const [label, selector] of Object.entries(texts)) {
        const element = find(selector);
        if (!element || !element.textContent.trim()) {
            faults.push(label + ": absent");
        } else if (contrast(element) < 4.5) {
            faults.push(label + ": " + contrast(element).toFixed(2) + ":1");
        }
    }
    for (const name of ["product_id", "lot_id"]) {
        const field = find(`.wms_scan_field_row > .o_field_widget[name='${name}']`);
        if (!field || field.getBoundingClientRect().width < 100) {
            faults.push(name + " field width: "
                + (field ? field.getBoundingClientRect().width : "absent"));
        }
    }
    if (faults.length) {
        console.error("unreadable scan screen: " + faults.join(", "));
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""


# La couleur de la bande selon le dernier message (tâche 542) : un refus
# (« more_match », « not_found ») la passe au rouge, lisible en blanc ; une
# étape ou un rappel (« info_page ») la laisse violette.
BAND = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const rgb = (color) => (color.match(/[\\d.]+/g) || []).map(Number);
    const luminance = ([r, g, b]) => {
        const channel = (value) => {
            value /= 255;
            return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
        };
        return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
    };
    // ``then`` : after the message, the screen runs that button, as the web
    // client does; the band then shows the button's own message, no longer
    // ``message``.
    const band = async (message_type, message, then) => {
        const model = "wiz.stock.barcodes.read.picking";
        const action = await env.services.orm.call(
            "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
        );
        await env.services.orm.write(model, [action.res_id], {message_type, message});
        if (then) {
            await env.services.orm.call(model, then, [[action.res_id]]);
        }
        await env.services.action.doAction(action);
        const shown = (text) => text && text.textContent.trim()
            && text.textContent.includes(message) !== Boolean(then);
        const deadline = Date.now() + 20000;
        let text;
        while (Date.now() < deadline) {
            text = document.querySelector(".barcode-info .wms_scan_band_message");
            if (shown(text)) {
                break;
            }
            await new Promise((resolve) => setTimeout(resolve, 100));
        }
        if (!shown(text)) {
            return {absent: true};
        }
        const strip = document.querySelector(".barcode-info");
        const back = rgb(getComputedStyle(strip).backgroundColor);
        const fore = rgb(getComputedStyle(text).color);
        const [light, dark] = [luminance(back), luminance(fore)].sort((a, b) => b - a);
        return {back, contrast: (light + 0.05) / (dark + 0.05)};
    };
    const violet = [91, 75, 138];
    const same = (a, b) => a.length >= 3 && [0, 1, 2].every((i) => a[i] === b[i]);
    const faults = [];
    for (const type of ["more_match", "not_found"]) {
        const refusal = await band(type, "Refus " + type + " 542");
        if (refusal.absent) {
            faults.push(type + ": message absent");
        } else if (same(refusal.back, violet) || refusal.back[0] <= refusal.back[1] + 60
                   || refusal.back[0] <= refusal.back[2] + 60) {
            faults.push(type + ": band not red, " + refusal.back.join(","));
        } else if (refusal.contrast < 4.5) {
            faults.push(type + ": " + refusal.contrast.toFixed(2) + ":1");
        }
    }
    const step = await band("info_page", "Etape 542");
    if (step.absent) {
        faults.push("info_page: message absent");
    } else if (!same(step.back, violet)) {
        faults.push("info_page: band not violet, " + step.back.join(","));
    }
    // A refusal, then the clear button of the same screen: its step message
    // (action_show_step) gives the band back its violet.
    const after = await band("more_match", "Refus avant vidage 542", "action_clean_values");
    if (after.absent) {
        faults.push("clear after a refusal: band message unchanged");
    } else if (!same(after.back, violet)) {
        faults.push("clear after a refusal: band not violet, " + after.back.join(","));
    }
    if (faults.length) {
        console.error("scan band colour: " + faults.join("; "));
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""


class ScanScreenReadabilityCase(HttpCase):
    """Une sortie prête, avec un client, sur l'écran de scan des transferts."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Sans l'option « Lots », l'écran ne montre pas la ligne du lot.
        cls.env.ref("base.user_admin").write(
            {
                "group_ids": [
                    Command.link(cls.env.ref("stock.group_production_lot").id),
                    Command.link(cls.env.ref("stock.group_tracking_lot").id),
                ]
            }
        )
        # wms_onssa_ma refuse toute marchandise stockable sans catégorie
        # sanitaire en installation combinée.
        category = cls.env["wms.zone.category"].create(
            {"name": "Scan Readability Category", "code": "SCAN_READ_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Carton lisible suivi par lot",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": category.id,
            }
        )
        picking_type = cls.env.ref("stock.picking_type_out")
        # Les options de sortie confirment à la main : la barre du bas montre
        # alors « Enregistrer ».
        picking_type.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        stock = picking_type.default_location_src_id
        customers = cls.env.ref("stock.stock_location_customers")
        cls.picking = cls.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "partner_id": cls.env["res.partner"].create({"name": "Client lisible"}).id,
                "location_id": stock.id,
                "location_dest_id": customers.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": cls.product.id,
                            "product_uom_qty": 5.0,
                            "uom_id": cls.product.uom_id.id,
                            "location_id": stock.id,
                            "location_dest_id": customers.id,
                        }
                    )
                ],
            }
        )

    def _assert_readable(self):
        self.browser_js(
            "/odoo",
            MEASURE % {"picking_id": self.picking.id, "product_id": self.product.id},
            ready="odoo.isReady",
            login="admin",
        )


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenReadabilityPc(ScanScreenReadabilityCase):
    browser_size = "1366x768"

    def test_band_label_and_fields_read_on_a_pc(self):
        """Transfert, client et « Enregistrer » à 4,5:1 au moins ; l'article
        et le lot gardent leur largeur à côté de leur intitulé."""
        self._assert_readable()


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenReadabilityPhone(ScanScreenReadabilityCase):
    browser_size = "412x915"

    def test_band_label_and_fields_read_on_a_phone(self):
        """Mêmes mesures sur un terminal de poche."""
        self._assert_readable()

    def test_a_refusal_turns_the_band_red(self):
        """Le refus se voit sans être lu : bande rouge, texte à 4,5:1 au
        moins ; l'étape suivante rend la bande violette."""
        self.browser_js(
            "/odoo",
            BAND % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )
