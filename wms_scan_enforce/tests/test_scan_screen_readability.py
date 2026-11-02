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
