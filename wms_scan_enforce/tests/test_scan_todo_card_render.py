# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La carte « à faire » de l'écran de scan, telle que le client web l'affiche.

Rejeu MKZ du 29 octobre 2026 (sortie MKZ/OUT/00005, palette PAL-00008, Pixel 7) :
après la fusion 2a8ae6b, l'unité collait au nombre, « 0 / 60Uni » et « (0Uni) ».
L'espace venait du gabarit OCA ; la vue héritée qui remplace la quantité par un
champ l'avait perdue, et seul le rendu du client web le montre : ce test ouvre
l'écran de scan d'une sortie réservée dans un navigateur et lit la carte.
"""

from odoo.fields import Command
from odoo.tests import HttpCase, tagged

READ_TODO_CARD = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.action.doAction(action);
    const selector = "[name='todo_line_display_ids'] .o_kanban_record";
    const deadline = Date.now() + 20000;
    let card = document.querySelector(selector);
    while (!card && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
        card = document.querySelector(selector);
    }
    if (!card) {
        throw new Error("no to-do card on the scan screen");
    }
    const text = card.innerText.replace(/\\s+/g, " ");
    // Aucune palette choisie : pas de « (0 Units) » orphelin, et l'unité entière.
    if (text.includes("0 / 60 Units") && !text.includes("(")) {
        console.log("test successful");
    } else {
        console.error("to-do card with a cut unit or an empty package: " + text);
    }
})().catch((error) => console.error(error.message));
"""

# La carte des mouvements en attente, lue telle quelle : un cadre flex rend
# chaque morceau sur sa ligne dans ``innerText``, comme il les colle à l'écran
# (« 0/60Unité(s) », rejeu MKZ du 29 octobre 2026).
READ_PENDING_CARD = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.action.doAction(action);
    const selector = "[name='pending_move_ids'] .o_kanban_record .indent";
    const deadline = Date.now() + 20000;
    let quantities = document.querySelector(selector);
    while (!quantities && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
        quantities = document.querySelector(selector);
    }
    if (!quantities) {
        throw new Error("no pending-move card on the scan screen");
    }
    const text = quantities.innerText.replace(/\\u00a0/g, " ").trim();
    if (text === "0 / 60 Units") {
        console.log("test successful");
    } else {
        console.error(
            "pending-move card unlike the to-do card: " + JSON.stringify(text)
        );
    }
})().catch((error) => console.error(error.message));
"""

# Revue mobile du 4 novembre 2026 (MKZ/OUT/00008, 360 px) : un seul mouvement
# en attente répète la quantité de la carte « à faire » ; la liste garde son
# article et ses boutons, « + N » compris. Le cadre blanc vide des transferts
# candidats (sans note) ne s'affiche pas.
READ_SINGLE_PENDING_MOVE = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.action.doAction(action);
    const card = "[name='todo_line_display_ids'] .o_kanban_record";
    const deadline = Date.now() + 20000;
    while (!document.querySelector(card) && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    if (!document.querySelector(card)) {
        throw new Error("no to-do card on the scan screen");
    }
    // Laisse au client le temps d'afficher la liste, si elle devait l'être.
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const pending = document.querySelector("[name='pending_move_ids'] .o_kanban_record");
    const candidates = document.querySelector("[name='candidate_picking_ids']");
    if (!pending) {
        console.error("pending-moves row is gone: its + N button must stay");
    } else if (pending.querySelector(".indent").offsetParent !== null) {
        console.error("pending-moves card repeats the quantity of the to-do card");
    } else if (!pending.innerText.includes("Carton 374")) {
        console.error("pending-moves card lost its product name");
    } else if (!pending.querySelector("button[name='operation_quantities']")) {
        console.error("the + N button is missing from the pending-moves row");
    } else if (candidates && candidates.offsetParent !== null) {
        console.error("an empty white candidate-pickings box is shown");
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""

# La carte d'une demande sans stock réservé, à 0 : ni les trois choix de fin de
# ramassage (reliquat, pas de reliquat, remettre en attente), ni la corbeille
# de la carte, qui n'ont rien à défaire avant un premier comptage.
READ_UNRESERVED_CARD = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const action = await env.services.orm.call(
        "stock.picking", "action_barcode_scan", [[%(picking_id)d]]
    );
    await env.services.action.doAction(action);
    const selector = "[name='todo_line_display_ids'] .o_kanban_record";
    const deadline = Date.now() + 20000;
    let card = document.querySelector(selector);
    while (!card && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
        card = document.querySelector(selector);
    }
    if (!card) {
        throw new Error("no to-do card on the scan screen");
    }
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const shown = [...card.querySelectorAll(
        "[name='action_extra'] button, button[name='action_reset_lines']"
    )].filter((button) => button.offsetParent !== null);
    const icons = card.querySelectorAll("[data-icon='sell'], [data-icon='inventory_2']");
    if (shown.length) {
        console.error(
            "controls shown before any quantity: "
            + shown.map((button) => button.textContent.trim() || button.name)
        );
    } else if (icons.length) {
        console.error("lot or package icon shown with no lot and no package");
    } else {
        console.log("test successful");
    }
})().catch((error) => console.error(error.message));
"""


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanTodoCardRender(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # L'écran de sortie tel que l'installation de wms_scan_enforce le pose ;
        # sans l'option « Colis », la carte ne nomme pas la palette.
        picking_type = cls.env.ref("stock.picking_type_out")
        picking_type.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.env.ref("base.user_admin").write(
            {"group_ids": [Command.link(cls.env.ref("stock.group_tracking_lot").id)]}
        )
        stock = picking_type.default_location_src_id
        customer = cls.env.ref("stock.stock_location_customers")
        # Une sortie ne réserve que le stock de son client.
        client = cls.env["res.partner"].create({"name": "Client 374"})
        # wms_onssa_ma refuse toute marchandise stockable sans catégorie
        # sanitaire en installation combinée.
        category = cls.env["wms.zone.category"].create(
            {"name": "Scan Card Category", "code": "SCAN_CARD_CAT"}
        )
        product = cls.env["product.product"].create(
            {
                "name": "Carton 374",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )
        pallet = cls.env["stock.package"].create({"name": "PAL-374"})
        cls.env["stock.quant"]._update_available_quantity(
            product, stock, 60.0, package_id=pallet, owner_id=client
        )
        cls.picking = cls.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "partner_id": client.id,
                "owner_id": client.id,
                "location_id": stock.id,
                "location_dest_id": customer.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "product_uom_qty": 60.0,
                            "uom_id": product.uom_id.id,
                            "location_id": stock.id,
                            "location_dest_id": customer.id,
                        }
                    )
                ],
            }
        )
        cls.picking.action_confirm()
        cls.picking.action_assign()
        # Une demande sans aucun stock réservé : une seule carte, à 0.
        product_b = cls.env["product.product"].create(
            {
                "name": "Carton 374 B",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )
        cls.unreserved = cls._outbound(client, [(product_b, 5.0)])
        # Deux mouvements en attente : la liste des mouvements s'affiche.
        cls.two_moves = cls._outbound(client, [(product, 60.0), (product_b, 5.0)])

    @classmethod
    def _outbound(cls, client, demands):
        picking_type = cls.env.ref("stock.picking_type_out")
        stock = picking_type.default_location_src_id
        customer = cls.env.ref("stock.stock_location_customers")
        picking = cls.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "partner_id": client.id,
                "owner_id": client.id,
                "location_id": stock.id,
                "location_dest_id": customer.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "product_uom_qty": qty,
                            "uom_id": product.uom_id.id,
                            "location_id": stock.id,
                            "location_dest_id": customer.id,
                        }
                    )
                    for product, qty in demands
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        return picking

    def test_todo_card_keeps_a_space_before_the_unit(self):
        """« 0 / 60 Units » : l'unité entière, un espace avant ; sans palette
        choisie, ni « (0 Units) » ni icônes vides (revue du 4 novembre 2026)."""
        self.assertEqual(self.picking.move_line_ids.package_id.name, "PAL-374")
        self.browser_js(
            "/odoo",
            READ_TODO_CARD % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_pending_card_reads_like_the_todo_card(self):
        """La carte des mouvements en attente : « 0 / 60 Units » sur une ligne,
        comme la carte « à faire », quand plusieurs mouvements restent."""
        self.browser_js(
            "/odoo",
            READ_PENDING_CARD % {"picking_id": self.two_moves.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_one_pending_move_is_not_repeated(self):
        """Un seul mouvement en attente : la quantité n'est pas répétée, mais
        l'article et le bouton « + N » restent."""
        self.browser_js(
            "/odoo",
            READ_SINGLE_PENDING_MOVE % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_unreserved_card_waits_for_a_quantity(self):
        """À 0, ni reliquat ni remise en attente ni corbeille sur la carte."""
        self.browser_js(
            "/odoo",
            READ_UNRESERVED_CARD % {"picking_id": self.unreserved.id},
            ready="odoo.isReady",
            login="admin",
        )
