# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le contrôle de réception tel qu'un téléphone l'affiche (412 px).

Relevé MKZ du 29 octobre 2026 au format Pixel 7 : la liste des contrôles
débordait de l'écran (camion, écart et statut hors de vue) et les palettes
d'une fiche n'étaient que des cases « 10 », « 11 ». Le client web d'Odoo
passe en kanban sur petit écran ; seul son rendu le montre : ce test ouvre
l'action mobile dans un navigateur à la largeur d'un téléphone.
"""

import json
from datetime import date

from odoo.tests import HttpCase, tagged

READ_PHONE_SCREENS = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const flat = (element) => element.innerText.replace(/\\s+/g, " ");
    const waitFor = async (selector, text) => {
        const deadline = Date.now() + 20000;
        while (Date.now() < deadline) {
            const found = [...document.querySelectorAll(selector)].find(
                (element) => element.innerText.includes(text)
            );
            if (found) {
                return found;
            }
            await new Promise((resolve) => setTimeout(resolve, 100));
        }
        throw new Error("nothing matches " + selector + " " + text);
    };
    await env.services.action.doAction(
        "wms_reception_control.wms_reception_control_mobile_action"
    );
    const card = await waitFor(".o_kanban_record", %(control)s);
    if (document.querySelector(".o_list_table")) {
        throw new Error("the phone opens the control list as a table");
    }
    if (document.documentElement.scrollWidth > window.innerWidth) {
        throw new Error("page wider than the phone: " + document.documentElement.scrollWidth);
    }
    for (const expected of %(control_card)s) {
        if (!flat(card).includes(expected)) {
            throw new Error("control card without " + expected + ": " + flat(card));
        }
    }
    card.click();
    const line = await waitFor("[name='line_ids'] .o_kanban_record", %(pallet)s);
    for (const expected of %(pallet_card)s) {
        if (!flat(line).includes(expected)) {
            throw new Error("pallet card without " + expected + ": " + flat(line));
        }
    }
    console.log("test successful");
})().catch((error) => console.error(error.message));
"""


@tagged("post_install", "-at_install")
class TestMobilePhoneRender(HttpCase):
    browser_size = "412x915"
    touch_enabled = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        owner = cls.env["res.partner"].create({"name": "Client 376"})
        category = cls.env["wms.zone.category"].create(
            {"name": "Phone Category", "code": "PHONE_CAT"}
        )
        product = cls.env["product.product"].create(
            {
                "name": "Carton 376",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": category.id,
            }
        )
        vals = {
            "picking_type_id": cls.env.ref("stock.warehouse0").in_type_id.id,
            "location_id": cls.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": cls.env.ref("stock.stock_location_stock").id,
            "owner_id": owner.id,
        }
        if "wms_valeur_declaree" in cls.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 100.0
        cls.picking = cls.env["stock.picking"].create(vals)
        cls.control = cls.env["wms.reception.control"].create(
            {
                "picking_id": cls.picking.id,
                "owner_id": owner.id,
                "truck_plate": "376-A-1",
            }
        )
        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": product.id,
                "sanitary_category_id": category.id,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": 10,
                "declared_value": 100.0,
            }
        )
        cls.line = cls.env["wms.reception.control.line"].create(
            {
                "control_id": cls.control.id,
                "pallet_id": cls.pallet.id,
                "product_id": product.id,
                "quantity": 10,
                "uom_id": product.uom_id.id,
                "carton_qty": 10,
                "lot_id": cls.env["stock.lot"]
                .create({"name": "LOT-376", "product_id": product.id})
                .id,
                "expiry_date": date(2027, 12, 31),
            }
        )

    def test_controls_and_pallets_are_cards_on_a_phone(self):
        """Une carte par contrôle qui tient dans l'écran, puis une carte par
        palette : palette, cartons, DLC et statut, pas le numéro de ligne."""
        self.assertNotEqual(self.control.state, "validated")
        status = dict(
            self.line._fields["line_status"]._description_selection(self.env)
        )[self.line.line_status]
        self.browser_js(
            "/odoo",
            READ_PHONE_SCREENS
            % {
                "control": json.dumps(self.control.name),
                "control_card": json.dumps(
                    [self.picking.name, "Client 376", "376-A-1"]
                ),
                "pallet": json.dumps(self.pallet.display_name),
                "pallet_card": json.dumps(["10 cartons", "DLC", status]),
            },
            ready="odoo.isReady",
            login="admin",
        )
