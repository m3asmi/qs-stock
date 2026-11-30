# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'écran de scan d'une sortie tient sur un téléphone, sans défiler.

Revue mobile du 2 novembre 2026, demandée par Rachid (« trop de marges »,
puis « tout, bandeau compris ») : à 360 px, la quantité et la barre du bas
sortaient de l'écran (y = 817 et 974 sur 740), dix-sept cibles faisaient moins
de 48 px, la bande violette prenait 203 px et le nom du colis était coupé.
Seul le rendu du client web le montre : ces tests mesurent dans un navigateur,
sur une sortie dont l'article, le lot et un message de refus sont posés.
En saisie manuelle, le bouton qui ouvre le colis choisi faisait 24 × 48 px à
360 et 412 px (rejeu du 3 novembre 2026), et à 360 px la quantité passait sous
la barre du bas et hors de l'écran (y = 701 sur 740) : elle est mesurée aussi,
avec les mêmes mesures. Avec un article posé et sa quantité à saisir, le volet
de scan défilait de 7 px sur le côté à 360 et 412 px (rejeu 6 du 3 novembre
2026) : le volet entier est mesuré dans les trois états de l'écran, avant tout
article, avec un article posé et sa quantité à saisir, et en saisie manuelle.
"""

from datetime import timedelta

from odoo.fields import Command, Date
from odoo.tests import HttpCase, tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase

MEASURE = """
(async () => {
    const phone = %(phone)s;
    const opens = %(opens)s;
    // La saisie manuelle rend le colis, l'article et le lot modifiables.
    const manual = %(manual)s;
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.orm.write(
        "wiz.stock.barcodes.read.picking", [action.res_id],
        {product_id: %(product_id)d, lot_id: %(lot_id)d, package_id: %(package_id)d,
         result_package_id: %(result_package_id)s,
         manual_entry: manual, message_type: "more_match",
         message: "%(package_name)s (Code-barres introuvable avec les valeurs sur cet écran)"}
    );
    await env.services.action.doAction(action);
    const find = (selector) => document.querySelector(selector);
    const LINKS = [".barcode-info > [name='partner_id'] a.o_form_uri",
                   ".wms_scan_pack_source a.o_form_uri",
                   ".barcode-info > [name='action_open_picking'] a.o_form_uri"];
    const deadline = Date.now() + 20000;
    while (!find(".barcode-info [name='partner_id'] a, .barcode-info [name='partner_id'] span")
           && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
    const visible = (element) => {
        const box = element.getBoundingClientRect();
        const style = getComputedStyle(element);
        return box.width > 0 && box.height > 0 && style.visibility !== "hidden"
            && style.display !== "none";
    };
    const rgb = (color) => (color.match(/[\\d.]+/g) || []).map(Number);
    const background = (element) => {
        for (let node = element; node; node = node.parentElement) {
            const color = rgb(getComputedStyle(node).backgroundColor);
            if (color.length === 3 || color[3] === 1) {
                return color.slice(0, 3);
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
    const faults = [];
    const screen = find(".o_action_manager");
    // Aucun défilement de côté.
    if (document.documentElement.scrollWidth > innerWidth) {
        faults.push("sideways scroll: " + document.documentElement.scrollWidth + " px");
    }
    // Chaque texte à 4,5:1 au moins sur son fond, opacité des ancêtres comprise.
    for (const element of screen.querySelectorAll("*")) {
        const own = [...element.childNodes].filter((node) => node.nodeType === 3)
            .map((node) => node.textContent.trim()).join(" ").trim();
        if (!own || !visible(element)) {
            continue;
        }
        const back = background(element);
        let text = rgb(getComputedStyle(element).color).slice(0, 3);
        let opacity = 1;
        for (let node = element; node; node = node.parentElement) {
            opacity *= Number(getComputedStyle(node).opacity);
        }
        text = text.map((value, index) => value * opacity + back[index] * (1 - opacity));
        const [light, dark] = [luminance(text), luminance(back)].sort((a, b) => b - a);
        const ratio = (light + 0.05) / (dark + 0.05);
        if (ratio < 4.5) {
            faults.push("contrast " + ratio.toFixed(2) + ":1 « " + own.slice(0, 30) + " »");
        }
    }
    // Le nom du colis source se lit en entier. Hors saisie manuelle, le champ
    // est en lecture seule : un lien ou un texte, sans <input>.
    const pack = find(".wms_scan_pack_source input, .wms_scan_pack_source a, "
        + ".wms_scan_pack_source span");
    const packName = pack && (pack.value || pack.textContent.trim());
    if (!pack || !visible(pack) || packName !== "%(package_name)s"
            || pack.scrollWidth > pack.clientWidth + 1) {
        faults.push("package name cut: " + (pack ? packName : "absent"));
    }
    // Le nom du colis de destination se lit en entier lui aussi : sans le
    // titre h5, sa case partage sa ligne avec ses trois boutons.
    const destinationName = "%(result_package_name)s";
    if (destinationName) {
        const destination = find(".wms_scan_pack_result input, .wms_scan_pack_result a, "
            + ".wms_scan_pack_result span");
        const shown = destination && (destination.value || destination.textContent.trim());
        if (!destination || !visible(destination) || shown !== destinationName
                || destination.scrollWidth > destination.clientWidth + 1) {
            faults.push("destination name cut: " + (destination ? shown : "absent"));
        }
    }
    // Le colis pris seul sur sa ligne, son icône à côté ; la destination et
    // ses boutons sur la ligne suivante. Sous 768 px, la règle du cœur qui
    // défait tout titre h5 d'une case de formulaire laissait un nom court à
    // côté des boutons (rejeu du 3 novembre 2026, PAL-00008). L'intitulé
    // « Colis » du téléphone (revue MKZ du 16 novembre 2026) se tient à côté
    // de l'icône comme l'intitulé du PC : il n'est pas un voisin du nom.
    const packRow = find(".wms_scan_pack_row");
    const source = find(".wms_scan_pack_source");
    if (packRow && source && visible(source)) {
        const own = source.getBoundingClientRect();
        const beside = [...packRow.children].filter((child) => child !== source
            && visible(child)
            && !child.matches("strong, .oe_span_small_icon, .wms_scan_pack_label")
            && child.getBoundingClientRect().top < own.bottom - 1);
        if (beside.length) {
            faults.push("package not alone on its line: " + beside.map((child) =>
                child.getAttribute("name") || child.className).join("; "));
        }
        const icon = [...packRow.children].find((child) =>
            child.matches(".oe_span_small_icon") && visible(child));
        const mark = icon && icon.getBoundingClientRect();
        if (mark && (own.left < mark.right || own.top >= mark.bottom)) {
            faults.push("package icon not beside its name");
        }
    } else {
        faults.push("package row absent");
    }
    // La case de quantité n'est couverte par rien, la barre collée du bas
    // comprise : son point central est la case elle-même, sans défiler.
    const quantity = find("[name='product_qty'] input");
    if (quantity) {
        const box = quantity.getBoundingClientRect();
        const hit = document.elementFromPoint(box.left + box.width / 2,
            box.top + box.height / 2);
        if (hit !== quantity) {
            faults.push("quantity covered at " + Math.round(box.top) + "+"
                + Math.round(box.height) + " by " + (hit ? hit.className : "nothing")
                + " [" + [...screen.querySelectorAll(".barcode-info, .o_cell")]
                    .filter(visible).map((node) => {
                        const place = node.getBoundingClientRect();
                        const named = node.querySelector("[name]");
                        return (named ? named.getAttribute("name") : node.className)
                            + "@" + Math.round(place.top) + "+" + Math.round(place.height);
                    }).join("; ") + "]");
        }
    } else {
        faults.push("quantity absent");
    }
    if (phone) {
        // Lot, quantité et barre du bas dans l'écran, sans défiler.
        const places = {
            lot: "[name='lot_id']",
            quantity: "[name='product_qty'] input",
            bar: ".oe_stock_barcodes_bottombar",
        };
        for (const [label, selector] of Object.entries(places)) {
            const element = find(selector);
            const box = element && visible(element) && element.getBoundingClientRect();
            if (!box || box.top < 0 || box.bottom > innerHeight) {
                // Avec la place de chaque bloc, pour voir ce qui pousse.
                faults.push(label + " off screen: " + (box ? Math.round(box.top) : "absent")
                    + " [" + [...screen.querySelectorAll(".barcode-info, .o_cell")]
                        .filter(visible).map((node) => {
                            const place = node.getBoundingClientRect();
                            const named = node.querySelector("[name]");
                            return (named ? named.getAttribute("name") : node.className)
                                + "@" + Math.round(place.top) + "+"
                                + Math.round(place.height);
                        }).join("; ") + "]");
            }
        }
        // Des cibles de 48 px au moins.
        for (const element of screen.querySelectorAll(
            "button, input, a.btn, a.o_form_uri, [role=button]"
        )) {
            if (!visible(element)) {
                continue;
            }
            const box = element.getBoundingClientRect();
            if (box.width < 48 || box.height < 48) {
                const name = element.getAttribute("name")
                    || element.closest("[name]")?.getAttribute("name") || element.className;
                faults.push("target " + Math.round(box.width) + "x"
                    + Math.round(box.height) + " " + name);
            }
        }
        // Le bouton caméra sur la ligne du transfert ; le refus sur une ligne.
        const middle = (element) => {
            const box = element.getBoundingClientRect();
            return box.top + box.height / 2;
        };
        const camera = find(".barcode-info .o_mobile_barcode");
        const transfer = find(".barcode-info [name='action_open_picking']");
        if (!camera || !transfer || Math.abs(middle(camera) - middle(transfer)) > 4) {
            faults.push("camera off the transfer line");
        }
        const refusal = find(".barcode-info .wms_scan_band_message");
        const lineHeight = refusal && parseFloat(getComputedStyle(refusal).lineHeight);
        if (!refusal || refusal.getBoundingClientRect().height > 1.5 * lineHeight) {
            faults.push("refusal on more than one line");
        }
        // La bande violette, refus compris, sous 130 px (203 px avant).
        const band = find(".barcode-info").getBoundingClientRect().height;
        if (band > 130) {
            faults.push("band " + Math.round(band) + " px ["
                + [...find(".barcode-info").children].filter(visible).map((child) => {
                    const box = child.getBoundingClientRect();
                    return (child.getAttribute("name") || child.className) + "@"
                        + Math.round(box.top) + "+" + Math.round(box.height) + "w"
                        + Math.round(box.width);
                }).join("; ") + "]");
        }
    }
    // Le client et le colis pris ouvrent leur fiche d'un toucher, au
    // téléphone comme au PC.
    if (opens) {
        for (const [selector, model] of [[LINKS[0], "res.partner"],
                                         [LINKS[1], "stock.package"],
                                         [LINKS[2], "stock.picking"]]) {
            const current = () => env.services.action.currentController?.action?.res_model;
            if (current() !== action.res_model) {
                await env.services.action.doAction(action);
            }
            let link = null;
            const shown = Date.now() + 20000;
            while ((current() !== action.res_model || !(link = find(selector)))
                   && Date.now() < shown) {
                await new Promise((resolve) => setTimeout(resolve, 100));
            }
            await new Promise((resolve) => setTimeout(resolve, 500));
            link = find(selector);
            if (!link) {
                faults.push("absent " + selector);
                continue;
            }
            const box = link.getBoundingClientRect();
            const hit = document.elementFromPoint(box.left + box.width / 2,
                box.top + box.height / 2);
            if (!hit || !link.contains(hit)) {
                faults.push("not touchable " + selector + " (" + Math.round(box.top) + "+"
                    + Math.round(box.height) + ", hit " + (hit ? hit.className : "none") + ")");
                continue;
            }
            hit.click();
            const opened = Date.now() + 20000;
            while (current() !== model && Date.now() < opened) {
                await new Promise((resolve) => setTimeout(resolve, 100));
            }
            if (current() !== model) {
                faults.push(selector + " does not open " + model + ": " + current());
            }
        }
    }
    if (faults.length) {
        console.error("scan screen not dense: " + faults.join(", "));
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""

PANE = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const find = (selector) => document.querySelector(selector);
    const shown = (element) => {
        const box = element.getBoundingClientRect();
        return box.width > 0 && box.height > 0;
    };
    const CARD = ".oe_stock_barcordes_content [name='todo_line_display_ids'] "
        + ".o_kanban_record:not(.o_kanban_ghost)";
    const states = {
        "before any product": {},
        "quantity to enter": {product_id: %(product_id)d},
        "manual entry": {product_id: %(product_id)d, manual_entry: true},
    };
    const faults = [];
    let previous = null;
    for (const [state, values] of Object.entries(states)) {
        const action = await env.services.orm.call(
            "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
        );
        if (Object.keys(values).length) {
            await env.services.orm.write(
                "wiz.stock.barcodes.read.picking", [action.res_id], values
            );
        }
        await env.services.action.doAction(action);
        // La case de quantité paraît dès qu'un article est posé.
        const product = "product_id" in values;
        const ready = () => find(".oe_stock_barcordes_content") !== previous && find(CARD)
            && (!product || find("[name='product_qty'] input"));
        const deadline = Date.now() + 20000;
        while (!ready() && Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 100));
        }
        await new Promise((resolve) => setTimeout(resolve, 500));
        const pane = find(".oe_stock_barcordes_content");
        previous = pane;
        if (!pane || !find(CARD)) {
            faults.push(state + ": todo card absent");
            continue;
        }
        if (product && !find("[name='product_qty'] input")) {
            faults.push(state + ": quantity box absent");
            continue;
        }
        if (pane.scrollWidth > pane.clientWidth) {
            faults.push(state + ": pane holds " + pane.scrollWidth + " px in "
                + pane.clientWidth + " px");
        }
        // Chaque rangée tient dans le volet : rien ne passe sa boîte, d'un
        // côté ni de l'autre.
        const outer = pane.getBoundingClientRect();
        const left = outer.left + pane.clientLeft;
        const right = left + pane.clientWidth;
        for (const row of [...pane.querySelectorAll(".row")].filter(shown)) {
            const box = row.getBoundingClientRect();
            if (box.left < left - 0.5 || box.right > right + 0.5) {
                faults.push(state + ": row " + (row.getAttribute("name") || row.className)
                    + " " + Math.round(box.left) + "-" + Math.round(box.right)
                    + " outside the pane " + Math.round(left) + "-" + Math.round(right));
            }
        }
    }
    if (faults.length) {
        console.error("scan pane wider than its box: " + faults.join(", "));
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""


class ScanScreenDenseCase(HttpCase):
    """Une sortie d'un colis entier d'un article suivi par lot, avec un client."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        admin = cls.env.ref("base.user_admin")
        # Au premier démarrage, OdooBot ouvre sa discussion, plein écran au
        # téléphone, par-dessus l'écran de scan.
        if "odoobot_state" in admin._fields:
            admin.sudo().odoobot_state = "disabled"
        admin.write(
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
            {"name": "Scan Dense Category", "code": "SCAN_DENSE_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Crevette crue carton 5 kg",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": category.id,
            }
        )
        cls.lot = cls.env["stock.lot"].create(
            {"name": "CREV-L2702", "product_id": cls.product.id}
        )
        cls.package = cls.env["stock.package"].create({"name": "PAL/2026/CF-A/000003"})
        picking_type = cls.env.ref("stock.picking_type_out")
        picking_type.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        stock = picking_type.default_location_src_id
        customers = cls.env.ref("stock.stock_location_customers")
        cls.picking = cls.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "partner_id": cls.env["res.partner"]
                .create({"name": "Atlas Marine Foods SARL"})
                .id,
                "location_id": stock.id,
                "location_dest_id": customers.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": cls.product.id,
                            "product_uom_qty": 20.0,
                            "uom_id": cls.product.uom_id.id,
                            "location_id": stock.id,
                            "location_dest_id": customers.id,
                        }
                    )
                ],
            }
        )

    def _assert_dense(self, phone, opens=False, manual=False, result_package=None):
        self.browser_js(
            "/odoo",
            MEASURE
            % {
                "phone": "true" if phone else "false",
                "opens": "true" if opens else "false",
                "manual": "true" if manual else "false",
                "picking_id": self.picking.id,
                "product_id": self.product.id,
                "lot_id": self.lot.id,
                "package_id": self.package.id,
                "package_name": self.package.name,
                "result_package_id": result_package.id if result_package else "false",
                "result_package_name": result_package.name if result_package else "",
            },
            ready="odoo.isReady",
            login="admin",
        )

    def _assert_pane_fits(self):
        """Le volet de scan avant tout article, avec un article posé et sa
        quantité à saisir, puis en saisie manuelle, sur une même page."""
        self.browser_js(
            "/odoo",
            PANE % {"picking_id": self.picking.id, "product_id": self.product.id},
            ready="odoo.isReady",
            login="admin",
        )


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenDense360(ScanScreenDenseCase):
    browser_size = "360x740"

    def test_lot_quantity_and_bar_fit_a_small_phone(self):
        """À 360 px : lot, quantité et barre sans défiler, cibles de 48 px,
        contraste de 4,5:1, bande sous 130 px, nom du colis entier, quantité
        que la barre ne couvre pas ; le transfert, le client et le colis pris
        ouvrent leur fiche."""
        self._assert_dense(phone=True, opens=True)

    def test_the_scan_pane_holds_every_state_on_a_small_phone(self):
        """À 360 px, le volet de scan n'est pas plus large que sa boîte et
        chacune de ses rangées y tient, dans les trois états de l'écran."""
        self._assert_pane_fits()


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenDense412(ScanScreenDenseCase):
    browser_size = "412x839"

    def test_lot_quantity_and_bar_fit_a_phone(self):
        """Les mêmes mesures à 412 px, avec un client et un colis aux noms
        courts : leurs liens gardent 48 px de large."""
        self.picking.partner_id.name = "A"
        self.package.name = "P1"
        self._assert_dense(phone=True, opens=True)

    def test_the_scan_pane_holds_every_state_on_a_phone(self):
        """La même mesure du volet à 412 px."""
        self._assert_pane_fits()


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenDenseManual360(ScanScreenDenseCase):
    browser_size = "360x740"

    def test_manual_entry_with_a_package_fits_a_small_phone(self):
        """À 360 px, en saisie manuelle avec un colis choisi, les mêmes
        mesures : lot, quantité et barre sans défiler, quantité que la barre
        ne couvre pas, aucune cible sous 48 px, le bouton qui ouvre le colis
        compris."""
        self._assert_dense(phone=True, manual=True)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenDenseManual412(ScanScreenDenseCase):
    browser_size = "412x839"

    def test_manual_entry_with_a_package_fits_a_phone(self):
        """Les mêmes mesures en saisie manuelle à 412 px."""
        self._assert_dense(phone=True, manual=True)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenDenseLongPackage(ScanScreenDenseCase):
    browser_size = "360x740"

    def test_a_long_package_name_reads_whole_on_a_phone(self):
        """À 360 px, un nom de colis plus large que l'écran passe à la ligne,
        entier, sans défilement de côté ni texte sous 4,5:1."""
        self.package.name = "PALETTE-SOURCE/2026/CHAMBRE-FROIDE-A/RANGEE-12/000003"
        self._assert_dense(phone=False)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenDenseLongDestination(ScanScreenDenseCase):
    browser_size = "360x740"

    def test_a_long_destination_name_reads_whole_on_a_phone(self):
        """À 360 px, un colis de destination au nom long se lit en entier, sans
        défilement de côté : sans le titre h5, sa case partage sa ligne avec
        ses trois boutons, et le cœur tronque un nom en lecture seule."""
        destination = self.env["stock.package"].create(
            {"name": "PAL-DEST-QUAI2-CHAMBRE1-20261103-00042"}
        )
        self._assert_dense(phone=False, result_package=destination)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenDensePc(ScanScreenDenseCase):
    browser_size = "1366x768"

    def test_nothing_breaks_on_a_pc(self):
        """Au-dessus de 768 px : pas de défilement de côté, contraste de 4,5:1,
        nom du colis entier, quantité que la barre ne couvre pas ; le
        transfert, le client et le colis pris ouvrent leur fiche."""
        self._assert_dense(phone=False, opens=True)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestOutboundScanActions(ScanScreenDenseCase):
    browser_size = "412x820"

    def test_unassigned_generic_outgoing_screen_keeps_compact_camera(self):
        self.picking.picking_type_id.wms_scan_required = False
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking.type", "action_barcode_scan", [[%d]]);
    const [wizard] = await env.services.orm.read(
        "wiz.stock.barcodes.read.picking", [action.res_id], ["picking_id"]);
    await env.services.action.doAction(action);
    const deadline = Date.now() + 10000;
    while (!document.querySelector(".wms_outbound_scan_marker")
            && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    const marker = document.querySelector(".wms_outbound_scan_marker");
    const camera = document.querySelector(".wms_scan_band .o_mobile_barcode");
    if (wizard.picking_id || (marker && !marker.classList.contains("o_invisible_modifier"))
            || (camera && camera.getBoundingClientRect().width > 64)) {
        console.error("generic outgoing scan received individual picking actions: "
            + JSON.stringify({picking: wizard.picking_id, marker: marker?.className,
                cameraWidth: camera?.getBoundingClientRect().width}));
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""
            % self.picking.picking_type_id.id,
            ready="odoo.isReady",
            login="admin",
        )

    def test_individual_scan_actions_before_first_read(self):
        self.picking.picking_type_id.company_id.wms_3pl = True
        self.picking.picking_type_id.wms_scan_required = True
        self.picking.picking_type_id.wms_swap_approval_required = True
        self.picking.user_id = self.env.ref("base.user_admin")
        self.picking.action_confirm()
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%d]]);
    await env.services.action.doAction(action);
    const deadline = Date.now() + 10000;
    while (!document.querySelector(".wms_scan_band") && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    if (navigator.mediaDevices?.getUserMedia) {
        const cameraDeadline = Date.now() + 10000;
        while (!document.querySelector(".wms_scan_band .o_mobile_barcode")
                && Date.now() < cameraDeadline) {
            await new Promise((resolve) => setTimeout(resolve, 100));
        }
    }
    const issue = document.querySelector("button[name='action_wms_open_pallet_issue_report']");
    const camera = document.querySelector(".wms_scan_band .o_mobile_barcode");
    const visible = (element) => element && element.getBoundingClientRect().width > 0
        && element.getBoundingClientRect().height > 0;
    const faults = [];
    if (!visible(issue) || issue.getBoundingClientRect().height < 64
            || issue.getBoundingClientRect().width < 200
            || !issue.textContent.includes("Wrong pallet")) {
        faults.push("photo report action missing or too small before scan");
    }
    if (navigator.mediaDevices?.getUserMedia && !visible(camera)) {
        faults.push("camera fallback action missing");
    }
    if (camera && (camera.getBoundingClientRect().height < 48
            || camera.getBoundingClientRect().width < 128)) {
        faults.push("camera fallback action too small");
    }
    if (!document.querySelector(
            ".oe_stock_barcodes_bottombar button[name='action_add_scan_manual']")) {
        faults.push("manual add action missing");
    }
    if (issue && visible(issue)) {
        issue.click();
        const until = Date.now() + 10000;
        while (!document.querySelector(".modal [name='planned_package_id']")
                && Date.now() < until) {
            await new Promise((resolve) => setTimeout(resolve, 100));
        }
        if (!document.querySelector(".modal [name='planned_package_id']")
                || !document.querySelector(".modal [name='photo']")
                || !document.querySelector(".modal [name='physical_move_declaration']")) {
            faults.push("existing photo report form did not open");
        }
    }
    if (faults.length) {
        console.error(faults.join(", "));
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""
            % self.picking.id,
            ready="odoo.isReady",
            login="admin",
        )

    def test_assigned_manual_quantity_and_save_remain_touchable(self):
        self.picking.picking_type_id.company_id.wms_3pl = True
        self.picking.picking_type_id.wms_scan_required = True
        self.picking.user_id = self.env.ref("base.user_admin")
        self.picking.action_confirm()
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking)d]]);
    await env.services.orm.write("wiz.stock.barcodes.read.picking", [action.res_id], {
        manual_entry: true, product_id: %(product)d, lot_id: %(lot)d,
        package_id: %(package)d, product_qty: 7,
    });
    await env.services.action.doAction(action);
    const deadline = Date.now() + 10000;
    while (!document.querySelector("[name='product_qty'] input")
            && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    const quantity = document.querySelector("[name='product_qty'] input");
    const add = document.querySelector(
        ".oe_stock_barcodes_bottombar button[name='action_add_scan_manual']");
    const save = document.querySelector(
        ".oe_stock_barcodes_bottombar button[name='action_confirm']");
    const visible = (element) => element && element.getBoundingClientRect().height > 0;
    const faults = [];
    if (!visible(quantity) || !visible(save) || !visible(add)) {
        faults.push("manual quantity, Add or Save unavailable");
    } else {
        const box = quantity.getBoundingClientRect();
        if (document.elementFromPoint(box.left + box.width / 2,
                box.top + box.height / 2) !== quantity) {
            faults.push("manual quantity covered");
        }
    }
    if (faults.length) {
        console.error(faults.join(", "));
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""
            % {
                "picking": self.picking.id,
                "product": self.product.id,
                "lot": self.lot.id,
                "package": self.package.id,
            },
            ready="odoo.isReady",
            login="admin",
        )


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestAssignedListToScan(HttpCase, OutboundRequestCase):
    """Le bon ouvert depuis la liste reste la cible du scan du cariste."""

    browser_size = "412x820"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.company_id.wms_3pl = True
        cls.picking_type_out.wms_scan_required = True
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Cariste liste scan",
                "login": "cariste.liste.scan",
                "password": "cariste.liste.scan",
                "group_ids": [
                    Command.set(
                        [
                            cls.env.ref("wms_security.group_cariste").id,
                            cls.env.ref("stock.group_tracking_lot").id,
                            cls.env.ref("stock.group_production_lot").id,
                        ]
                    )
                ],
            }
        )
        # Un nouvel utilisateur ouvre sinon OdooBot en plein écran mobile.
        if "odoobot_state" in cls.picker._fields:
            cls.picker.sudo().odoobot_state = "disabled"
        cls.product_lot = cls._make_product("Article liste scan", "PL-LISTE")
        cls.product_lot.tracking = "lot"
        cls.lot = cls.env["stock.lot"].create(
            {"name": "LOT-LISTE", "product_id": cls.product_lot.id}
        )
        cls.pallet = cls._make_pallet(
            cls.product_lot, 40, owner=cls.alpha,
            expiry_date=Date.context_today(cls.env.user) + timedelta(days=365),
            lot=cls.lot, name="LISTE",
        )
        cls.pallet.package_id.quant_ids.owner_id = cls.alpha

    def _assigned_picking(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.alpha.id,
                "owner_id": self.alpha.id,
                "user_id": self.picker.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product_lot.id,
                            "product_uom_qty": 10,
                            "uom_id": self.product_lot.uom_id.id,
                            "location_id": self.stock.id,
                            "location_dest_id": self.customer_loc.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.state, "assigned")
        return picking

    def test_assigned_list_opens_selected_delivery_and_saves_partial_scan(self):
        first = self._assigned_picking()
        second = self._assigned_picking()
        self.browser_js(
            "/odoo",
            """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const pause = () => new Promise((resolve) => setTimeout(resolve, 100));
    const until = async (stage, condition) => {
        const deadline = Date.now() + 15000;
        while (Date.now() < deadline) {
            const result = await condition();
            if (result) return result;
            await pause();
        }
        throw new Error(`${stage}: timed out; ` + JSON.stringify({
            list: !!document.querySelector(".o_list_view"),
            kanban: !!document.querySelector(".o_kanban_view"),
            form: !!document.querySelector(".o_form_view"),
            rows: document.querySelectorAll(".o_list_view tr.o_data_row").length,
            loading: !!document.querySelector(".o_loading_indicator"),
            blocked: !!document.querySelector(".o_blockUI:not(.o_blockUI_invisible)"),
            odoobot: !!document.querySelector(".o-mail-ChatWindow"),
        }));
    };
    await env.services.action.doAction("stock.action_picking_tree_outgoing", {
        additionalContext: {search_default_my_transfers: 1, search_default_available: 1},
    });
    const cards = await until("assigned kanban and both bons", () => {
        const found = [...document.querySelectorAll(".o_kanban_view .o_kanban_record")];
        return found.some((card) => card.textContent.includes("%(first_name)s"))
            && found.some((card) => card.textContent.includes("%(second_name)s")) && found;
    });
    cards.find((card) => card.textContent.includes("%(first_name)s")).click();
    await until("individual scan screen", () => document.querySelector(".wms_scan_band"));
    const reference = document.querySelector(
        ".barcode-info button[name='action_open_picking']");
    if (!reference?.textContent.includes("%(first_name)s")) {
        throw new Error("scan screen does not name the selected delivery");
    }
    env.services.barcode.bus.trigger("barcode_scanned", {barcode: "%(package_name)s"});
    await until("pallet barcode accepted", async () => {
        const records = await env.services.orm.searchRead(
            "wiz.stock.barcodes.read.picking", [["picking_id", "=", %(first_id)d]],
            ["package_id"], {order: "id desc", limit: 1});
        return records[0]?.package_id?.[0] === %(package_id)d;
    });
    const quantity = await until("quantity field", () => document.querySelector(
        ".o_form_view [name='product_qty'] input"));
    quantity.value = "7";
    quantity.dispatchEvent(new Event("input", {bubbles: true}));
    quantity.dispatchEvent(new Event("change", {bubbles: true}));
    const save = await until("save action", () => document.querySelector(
        ".oe_stock_barcodes_bottombar button[name='action_confirm']"));
    save.click();
    await until("saved picked quantity", async () => {
        const lines = await env.services.orm.searchRead(
            "stock.move.line", [["picking_id", "in", [%(first_id)d, %(second_id)d]]],
            ["picking_id", "qty_picked"]);
        return lines.filter((line) => line.picking_id[0] === %(first_id)d)
            .reduce((total, line) => total + line.qty_picked, 0) === 7;
    });
    console.log("test successful");
})().catch((error) => console.error(error.message));
"""
            % {
                "first_name": first.name,
                "second_name": second.name,
                "first_id": first.id,
                "second_id": second.id,
                "package_name": self.pallet.package_id.name,
                "package_id": self.pallet.package_id.id,
            },
            ready="odoo.isReady",
            login=self.picker.login,
        )
        self.env.invalidate_all(flush=False)
        self.assertEqual(sum(first.move_line_ids.mapped("qty_picked")), 7)
        self.assertEqual(sum(second.move_line_ids.mapped("qty_picked")), 0)
