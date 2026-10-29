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
    if (text.includes("0 / 60 Uni") && text.includes("(0 Uni)")) {
        console.log("test successful");
    } else {
        console.error("to-do card without a space before the unit: " + text);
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
    if (text === "0 / 60 Uni") {
        console.log("test successful");
    } else {
        console.error(
            "pending-move card unlike the to-do card: " + JSON.stringify(text)
        );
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

    def test_todo_card_keeps_a_space_before_the_unit(self):
        """« 0 / 60 Uni » et « (0 Uni) », comme le gabarit OCA."""
        self.assertEqual(self.picking.move_line_ids.package_id.name, "PAL-374")
        self.browser_js(
            "/odoo",
            READ_TODO_CARD % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )

    def test_pending_card_reads_like_the_todo_card(self):
        """La carte des mouvements en attente : « 0 / 60 Uni » sur une ligne,
        comme la carte « à faire »."""
        self.browser_js(
            "/odoo",
            READ_PENDING_CARD % {"picking_id": self.picking.id},
            ready="odoo.isReady",
            login="admin",
        )
