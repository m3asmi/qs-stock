# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'écran de scan d'une réception, au téléphone (412 px), dans un navigateur.

Rejeu MKZ du 29 octobre 2026 : sur la ligne du lot, le bouton de création de
lot prenait presque toute la largeur, sous le champ. ``stock_barcodes`` lui
donne 95 % de large au téléphone, par son id et avec ``!important`` : seul le
rendu du client web le montre.
"""

from odoo.fields import Command
from odoo.tests import HttpCase, tagged

RECEPTION_PUTAWAY_GROUP = (
    "wms_scan_enforce.stock_barcodes_option_group_reception_putaway"
)

MEASURE_CREATE_LOT = """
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
    const deadline = Date.now() + 20000;
    let button = document.querySelector("button#btn_create_lot");
    while (!button && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 100));
        button = document.querySelector("button#btn_create_lot");
    }
    if (!button) {
        throw new Error("no create-lot button on the scan screen");
    }
    const row = button.parentElement.getBoundingClientRect();
    const lot = button.parentElement
        .querySelector("[name='lot_name']")
        .getBoundingClientRect();
    const box = button.getBoundingClientRect();
    const middle = box.top + box.height / 2;
    if (
        box.width > 0
        && box.width < row.width / 4
        && middle > lot.top
        && middle < lot.bottom
    ) {
        console.log("test successful");
    } else {
        console.error("create-lot button off the lot row: " + JSON.stringify({
            button: box.width, row: row.width, middle, lotTop: lot.top,
            lotBottom: lot.bottom,
        }));
    }
})().catch((error) => console.error(error.message));
"""


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanScreenPhoneRender(HttpCase):
    browser_size = "412x915"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        picking_type = cls.env.ref("stock.picking_type_in")
        picking_type.barcode_option_group_id = cls.env.ref(RECEPTION_PUTAWAY_GROUP)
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
            {"name": "Scan Phone Category", "code": "SCAN_PHONE_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Carton suivi par lot",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": category.id,
            }
        )
        supplier = cls.env.ref("stock.stock_location_suppliers")
        stock = picking_type.default_location_dest_id
        vals = {
            "picking_type_id": picking_type.id,
            "location_id": supplier.id,
            "location_dest_id": stock.id,
            "move_ids": [
                Command.create(
                    {
                        "product_id": cls.product.id,
                        "product_uom_qty": 10.0,
                        "uom_id": cls.product.uom_id.id,
                        "location_id": supplier.id,
                        "location_dest_id": stock.id,
                    }
                )
            ],
        }
        # wms_reception_valuation : une réception 3PL se confirme avec une
        # valeur déclarée.
        if "wms_valeur_declaree" in cls.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 100
        cls.picking = cls.env["stock.picking"].create(vals)
        cls.picking.action_confirm()

    def test_create_lot_button_stays_on_the_lot_row(self):
        """Le bouton garde sa largeur propre, au bout du champ du lot."""
        self.browser_js(
            "/odoo",
            MEASURE_CREATE_LOT
            % {"picking_id": self.picking.id, "product_id": self.product.id},
            ready="odoo.isReady",
            login="admin",
        )
