# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'écran de scan d'une réception, au téléphone, après la revue.

« L'interface est trop moche » (le client, 16 novembre 2026, IN/00006 à 390 px) :
avec un seul mouvement, la barre du bas flottait à mi-écran, le bas vide ; une
rangée ne portait qu'une icône, celle d'une destination encore vide ; l'intertitre
« MOUVEMENTS EN ATTENTE » criait en capitales ; les icônes de la barre allaient
de 24 à 41 px. Seul le rendu du client web le montre : ces tests mesurent dans
un navigateur une réception d'un mouvement court, sans destination, puis la
même en saisie manuelle, où « Enregistrer » paraît dans la barre.
"""

from odoo.fields import Command
from odoo.tests import tagged

from .test_scan_screen_dense import ScanScreenDenseCase

RESTYLE = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const find = (selector) => document.querySelector(selector);
    const visible = (element) => {
        const box = element.getBoundingClientRect();
        const style = getComputedStyle(element);
        return box.width > 0 && box.height > 0 && style.visibility !== "hidden"
            && style.display !== "none";
    };
    const CARD = "[name='pending_move_ids'] .o_kanban_record:not(.o_kanban_ghost)";
    const BAR = ".oe_stock_barcodes_bottombar";
    const faults = [];
    let previous = null;
    for (const [state, values] of [["read", {location_dest_id: false}],
                                   ["manual entry", {location_dest_id: false,
                                                     manual_entry: true}]]) {
        const action = await env.services.orm.call(
            "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
        );
        await env.services.orm.write(
            "wiz.stock.barcodes.read.picking", [action.res_id], values
        );
        await env.services.action.doAction(action);
        const ready = () => find(BAR) && find(BAR) !== previous && find(CARD)
            && (!values.manual_entry || find(BAR + " button[name='action_confirm']"));
        const deadline = Date.now() + 20000;
        while (!ready() && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 100));
        }
        await new Promise((resolve) => setTimeout(resolve, 500));
        const bar = find(BAR);
        previous = bar;
        if (!bar || !find(CARD)) {
            faults.push(state + ": bar or pending card absent");
            continue;
        }
        const place = bar.getBoundingClientRect();
        // La barre au bas de l'écran, même avec un seul mouvement court.
        if (Math.abs(place.bottom - innerHeight) > 2) {
            faults.push(state + ": bar bottom " + Math.round(place.bottom) + " in "
                + innerHeight);
        }
        // Elle ne couvre pas la dernière carte.
        const cards = [...document.querySelectorAll(CARD)].filter(visible);
        const last = cards[cards.length - 1].getBoundingClientRect();
        if (last.bottom > place.top + 0.5) {
            faults.push(state + ": last card under the bar (" + Math.round(last.bottom)
                + " > " + Math.round(place.top) + ")");
        }
        if (document.documentElement.scrollWidth > innerWidth) {
            faults.push(state + ": sideways scroll " + document.documentElement.scrollWidth);
        }
        if (bar.scrollWidth > bar.clientWidth + 1) {
            faults.push(state + ": bar sideways scroll " + bar.scrollWidth);
        }
        // Une seule taille d'icône, des boutons de 48 px au moins.
        const buttons = [...bar.querySelectorAll("button")].filter(visible);
        const sizes = new Set(buttons.map((button) => {
            const icon = button.querySelector(".o_button_icon");
            return icon ? Math.round(parseFloat(getComputedStyle(icon).fontSize)) : "none";
        }));
        if (sizes.size !== 1 || sizes.has("none")) {
            faults.push(state + ": bar icons " + [...sizes].join("/"));
        }
        for (const button of buttons) {
            const height = button.getBoundingClientRect().height;
            if (height < 48) {
                faults.push(state + ": bar button " + button.getAttribute("name") + " "
                    + Math.round(height) + " px");
            }
            const label = button.querySelector(".wms_scan_bar_label");
            if (label && label.getBoundingClientRect().height
                    > parseFloat(getComputedStyle(label).lineHeight) + 1) {
                faults.push(state + ": wrapped bar label " + button.getAttribute("name"));
            }
        }
        if (values.manual_entry
                && !buttons.some((button) => button.getAttribute("name") === "action_confirm")) {
            faults.push(state + ": save absent");
        }
        const focusTargets = [
            ...buttons,
            ...document.querySelectorAll(".barcode-info > button, .wms_scan_pack_row > button"),
        ].filter(visible);
        for (const button of focusTargets) {
            button.focus({focusVisible: true});
            const style = getComputedStyle(button);
            if (!button.matches(":focus-visible") || parseFloat(style.outlineWidth) < 2
                    || style.outlineStyle === "none") {
                faults.push(state + ": no keyboard focus on "
                    + (button.getAttribute("name") || button.className));
            }
            button.blur();
        }
        if (values.manual_entry) {
            continue;
        }
        // Aucune rangée qui ne serait qu'une icône (téléphone) ou qu'un
        // intitulé (tablette) : chacun a un voisin visible qui dit quelque
        // chose (texte, champ ou bouton).
        for (const mark of document.querySelectorAll(
            ".scan_fields .oe_span_small_icon, .scan_fields div > strong"
        )) {
            if (!visible(mark)) {
                continue;
            }
            const said = [...mark.parentElement.children].some((child) => child !== mark
                && !child.matches(".oe_span_small_icon, strong") && visible(child)
                && (child.textContent.trim() || child.matches("input, button")
                    || child.querySelector("input, button")));
            if (!said) {
                faults.push("alone: " + (mark.dataset.icon || mark.textContent.trim()));
            }
        }
        // Les boutons du colis, de 48 px.
        for (const button of document.querySelectorAll(".wms_scan_pack_row > button")) {
            if (!visible(button)) {
                continue;
            }
            const box = button.getBoundingClientRect();
            if (box.width < 48 || box.height < 48) {
                faults.push("package button " + button.getAttribute("name") + " "
                    + Math.round(box.width) + "x" + Math.round(box.height));
            }
        }
        // L'intertitre des mouvements en attente, en minuscules.
        const separator = [...document.querySelectorAll(".o_horizontal_separator")]
            .find(visible);
        if (!separator) {
            faults.push("separator absent");
        } else if (getComputedStyle(separator).textTransform === "uppercase") {
            faults.push("separator in capitals");
        }
    }
    if (faults.length) {
        console.error("scan screen restyle: " + faults.join(", "));
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""

EMPTY_LOT = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const find = (selector) => document.querySelector(selector);
    const visible = (element) => {
        const box = element.getBoundingClientRect();
        const style = getComputedStyle(element);
        return box.width > 0 && box.height > 0 && style.visibility !== "hidden"
            && style.display !== "none";
    };
    const faults = [];
    let previous = null;
    for (const [state, values, shouldShow] of [
        ["empty read", {product_id: %(product_id)d, lot_id: false}, false],
        ["empty manual", {product_id: %(product_id)d, lot_id: false,
                          manual_entry: true}, true],
        ["valued read", {product_id: %(product_id)d, lot_id: %(lot_id)d}, true],
    ]) {
        const action = await env.services.orm.call(
            "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
        );
        await env.services.orm.write(
            "wiz.stock.barcodes.read.picking", [action.res_id], values
        );
        await env.services.action.doAction(action);
        const deadline = Date.now() + 20000;
        const ready = () => find(".scan_fields [data-icon='sell']")
            && find(".o_form_renderer") !== previous;
        while (!ready() && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 100));
        }
        await new Promise((resolve) => setTimeout(resolve, 500));
        previous = find(".o_form_renderer");
        const icon = find(".scan_fields [data-icon='sell']");
        const field = find(".scan_fields [name='lot_id']");
        if (!icon || visible(icon) !== shouldShow || !field
                || visible(field) !== shouldShow) {
            faults.push(state + ": lot icon or field visibility");
        }
    }
    if (faults.length) {
        console.error("scan screen empty lot: " + faults.join(", "));
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""


class ScanScreenRestyleCase(ScanScreenDenseCase):
    """Une réception d'un mouvement court, pour le fournisseur du cas du client."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        picking_type = cls.env.ref("stock.picking_type_in")
        picking_type.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_in"
        )
        product = cls.env["product.product"].create(
            {
                "name": "Haricot vert surgelé carton 10 kg",
                "is_storable": True,
                "wms_zone_category_id": cls.product.wms_zone_category_id.id,
            }
        )
        suppliers = cls.env.ref("stock.stock_location_suppliers")
        stock = picking_type.default_location_dest_id
        values = {
            "picking_type_id": picking_type.id,
            "partner_id": cls.env["res.partner"].create({"name": "Souss Primeurs SA"}).id,
            "location_id": suppliers.id,
            "location_dest_id": stock.id,
            "move_ids": [
                Command.create(
                    {
                        "product_id": product.id,
                        "product_uom_qty": 144.0,
                        "uom_id": product.uom_id.id,
                        "location_id": suppliers.id,
                        "location_dest_id": stock.id,
                    }
                )
            ],
        }
        # wms_reception_valuation, installé avec ce module par la porte,
        # demande une valeur déclarée à la réception.
        if "wms_valeur_declaree" in cls.env["stock.picking"]._fields:
            values["wms_valeur_declaree"] = 1000
        cls.receipt = cls.env["stock.picking"].create(values)
        cls.receipt.action_confirm()

    def _assert_restyled(self):
        self.browser_js(
            "/odoo",
            RESTYLE % {"picking_id": self.receipt.id},
            ready="odoo.isReady",
            login="admin",
        )


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenRestyle360(ScanScreenRestyleCase):
    browser_size = "360x740"

    def test_a_short_receipt_keeps_the_bar_at_the_bottom(self):
        """À 360 px, une réception d'un mouvement : la barre au bas de l'écran,
        sans couvrir la carte, ni défilement de côté ; une seule taille
        d'icône et des boutons de 48 px, en lecture comme en saisie manuelle ;
        aucune icône seule sur sa rangée ; l'intertitre en minuscules."""
        self._assert_restyled()


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenRestyleEmptyLot360(ScanScreenRestyleCase):
    browser_size = "360x740"

    def test_empty_read_only_lot_has_no_orphan_icon(self):
        """Le lot vide n'affiche pas son icône ; la saisie et la valeur la gardent."""
        self.browser_js(
            "/odoo",
            EMPTY_LOT
            % {"picking_id": self.picking.id, "product_id": self.product.id,
               "lot_id": self.lot.id},
            ready="odoo.isReady",
            login="admin",
        )


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenRestyle412(ScanScreenRestyleCase):
    browser_size = "412x839"

    def test_a_short_receipt_keeps_the_bar_at_the_bottom(self):
        """Les mêmes mesures à 412 px."""
        self._assert_restyled()


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenRestyle390(ScanScreenRestyleCase):
    browser_size = "390x844"

    def test_a_short_receipt_keeps_the_bar_at_the_bottom(self):
        """Le téléphone du client (390 px) garde les actions et la barre visibles."""
        self._assert_restyled()


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenRestyle768(ScanScreenRestyleCase):
    browser_size = "768x1024"

    def test_a_short_receipt_keeps_the_bar_at_the_bottom(self):
        """Les mêmes mesures à 768 px, celle des terminaux de scan en
        tablette (revue du 16 novembre 2026) : la barre au bas de
        l'écran, aucun intitulé seul (« Empl. destination » sans
        destination), des boutons du colis de 48 px."""
        self._assert_restyled()
