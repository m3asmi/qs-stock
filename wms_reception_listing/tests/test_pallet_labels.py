# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Étiquettes palettes à la réception.

Confirmer un listing n'imprime plus rien (décision du 17 novembre 2026, qui
remplace celle du 8 octobre) : les étiquettes s'impriment à la demande, depuis
la fiche de contrôle une fois l'arrivée vérifiée, la réception ou le listing.
Toujours dans l'ordre de profondeur de l'impression par lot (§28) : la
palette destinée au fond du rayon d'abord. Une étiquette imprimée avant le
camion montre ce que la palette annonce, jamais un emplacement, et son code QR
porte la référence de la palette puis ses détails.

Les cas de la réception et de la fiche de contrôle demandent
``wms_reception_control`` : ils sont sautés sans lui.
"""

import re
from datetime import date

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import Form, tagged
from odoo.tools import format_date
from odoo.tools.image import image_data_uri

from .common import ReceptionListingCase, make_xlsx

ROWS = [
    [
        "client_ref", "product_ref", "designation", "quantity", "pallet_ref",
        "cartons/palette", "lot", "dlc",
    ],
    ["LAB-1", "PA-001", "Produit A", 40, "PAL-LAB-1", 40, "L-LAB-1", date(2027, 3, 31)],
    ["LAB-2", "PA-001", "Produit A", 30, "PAL-LAB-2", 30, "L-LAB-2", date(2027, 4, 30)],
    ["LAB-3", "PB-002", "Produit B", 20, "PAL-LAB-3", 20, "L-LAB-3", date(2027, 5, 31)],
]


@tagged("post_install", "-at_install")
class TestPalletLabelsAtReception(ReceptionListingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.operator = cls.env["res.users"].create(
            {
                "name": "Magasinier étiquettes",
                "login": "labels_operator",
                "group_ids": [Command.set([cls.env.ref("stock.group_stock_user").id])],
            }
        )
        cls.report = cls.env.ref("wms_package_label.action_report_package_pallet_label")
        cls.Wizard = cls.env["wms.package.label.print.wizard"]
        cls.control_available = "wms.reception.control" in cls.env

    # ------------------------------------------------------------------
    # Outils
    # ------------------------------------------------------------------
    def _confirmed(self):
        """Un listing de trois palettes, confirmé par le magasinier."""
        listing = self._import(make_xlsx(ROWS), "etiquettes.xlsx").with_user(self.operator)
        action = listing.action_confirm()
        return listing, action

    def _pallet(self, listing, client_ref):
        return listing.line_ids.pallet_id.filtered(lambda p: p.client_ref == client_ref)

    def _depth_order(self, packages):
        """L'ordre que l'assistant d'impression par lot donne à ces colis."""
        return self.Wizard.create(
            {"package_ids": [Command.set(packages.ids)]}
        )._sorted_package_ids()

    def assertPrintsInDepthOrder(self, action, packages):
        self.assertEqual(action["type"], "ir.actions.report")
        self.assertEqual(action["report_name"], self.report.report_name)
        self.assertEqual(action["context"]["active_ids"], self._depth_order(packages))

    def _render(self, packages):
        html, _report_type = self.report.with_user(self.operator)._render_qweb_html(
            self.report.report_name, packages.ids
        )
        return html.decode() if isinstance(html, bytes) else html

    def _skip_without_control(self):
        if not self.control_available:
            self.skipTest("wms_reception_control n'est pas installé")

    def _control(self, picking):
        action = picking.action_wms_control_reception()
        form = Form(self.env["wms.reception.control"].with_context(**action["context"]))
        form.truck_plate = "12345-A-6"
        return form.save()

    def _patch_depths(self, depth_by_location_id):
        """Profondeurs connues, sans dépendre du module qui les porte
        (``wms_warehouse_plan`` ou ``stock_location_position``)."""
        wizard_class = type(self.Wizard)
        original = wizard_class._resolve_target_depth

        def resolve(wizard, location, _original=original):
            if location.id in depth_by_location_id:
                return depth_by_location_id[location.id]
            return _original(wizard, location)

        wizard_class._resolve_target_depth = resolve
        self.addCleanup(setattr, wizard_class, "_resolve_target_depth", original)

    # ------------------------------------------------------------------
    # À la confirmation
    # ------------------------------------------------------------------
    def test_confirming_prints_nothing(self):
        """Décision du 17/11 (tâche client 69) : le listing peut encore changer
        à l'arrivée du camion ; l'impression se déclenche plus tard, à la
        demande, depuis la fiche de contrôle ou le listing."""
        listing, action = self._confirmed()
        self.assertFalse(action, "la confirmation n'imprime rien")
        self.assertEqual(listing.state, "confirmed")
        self.assertEqual(len(listing.line_ids.pallet_id.package_id), 3)

    def test_confirmation_itself_is_unchanged(self):
        listing, _action = self._confirmed()
        self.assertEqual(listing.state, "confirmed")
        self.assertEqual(set(listing.line_ids.mapped("state")), {"imported"})
        pallets = listing.line_ids.pallet_id
        self.assertEqual(len(pallets), 3)
        self.assertEqual(set(pallets.mapped("state")), {"draft"})
        self.assertEqual(
            sorted(pallets.package_id.mapped("name")),
            sorted(pallets.mapped("name")),
            "chaque colis porte la référence de sa palette",
        )
        self.assertFalse(pallets.package_id.quant_ids, "rien n'est reçu avant le camion")
        picking = listing.picking_id
        self.assertEqual(picking.state, "draft")
        self.assertEqual(
            sorted(picking.move_ids.mapped("product_uom_qty")),
            [20, 70],
            "une demande par article (articles non suivis par lot)",
        )

    # ------------------------------------------------------------------
    # L'étiquette d'une palette annoncée
    # ------------------------------------------------------------------
    def test_label_of_an_announced_pallet_shows_its_details(self):
        listing, _action = self._confirmed()
        pallet = self._pallet(listing, "LAB-1")
        package = pallet.package_id
        self.assertEqual(package.name, pallet.name, "le code-barres porte la référence")
        self.assertEqual(
            package._wms_label_qr_payload().split("\n"),
            [
                pallet.name,
                "Client: Client Test",
                "Article: [PA-001] Produit A",
                "Lot: L-LAB-1",
                "DLC: 2027-03-31",
                "Cartons: 40",
            ],
        )
        html = self._render(package)
        # L'étiquette imprime la DLC au format de la langue ; le QR garde l'ISO.
        expiry = format_date(self.env, date(2027, 3, 31))
        for text in (pallet.name, "Client Test", "[PA-001] Produit A", "L-LAB-1", expiry):
            self.assertIn(text, html)
        barcode = image_data_uri(
            self.env["ir.actions.report"].barcode(
                "Code128", pallet.name, width=600, height=150, humanreadable=1
            )
        )
        self.assertIn(barcode, html, "le code-barres imprimé est celui de la référence")
        self.assertIn(package._wms_label_qr_src(), html)

    def test_a_pallet_whose_goods_left_shows_no_announced_line(self):
        """L'annonce ne vaut que tant que la palette attend sa réception.

        Reçue puis vidée, comme à l'expédition, la palette se réaligne sur son
        stock et passe épuisée ; son colis ne porte plus rien. Son étiquette et
        son code QR ne montrent alors aucune ligne, pas les cartons annoncés.
        """
        listing, _action = self._confirmed()
        pallet = self._pallet(listing, "LAB-1")
        package = pallet.package_id
        stock = self.env.ref("stock.stock_location_stock")
        quants = self.env["stock.quant"]
        # Réception : les 40 cartons entrent dans le colis de la palette, et la
        # validation de la réception range la palette, comme le flux réel.
        quants._update_available_quantity(
            pallet.product_id, stock, 40, package_id=package, owner_id=pallet.owner_id
        )
        pallet._wms_store_received()
        pallet._recompute_open_state()
        self.env.invalidate_all()
        self.assertEqual([row["quantity"] for row in package._wms_label_lines()], [40])
        # Expédition : ils en sortent ; la palette suit son stock.
        quants._update_available_quantity(
            pallet.product_id, stock, -40, package_id=package, owner_id=pallet.owner_id
        )
        pallet._recompute_open_state()
        self.env.invalidate_all()
        self.assertEqual(pallet.state, "depleted")
        for state in ("depleted", "shipped"):
            with self.subTest(state=state):
                # Une palette reçue ne change d'état à la main que par un
                # responsable (wms_pallet) : la fixture simule sa sortie.
                pallet.sudo().write({"state": state})
                self.assertFalse(package._wms_label_lines(), "aucune ligne annoncée")
                self.assertEqual(
                    package._wms_label_qr_payload().split("\n"),
                    [pallet.name, "Client: Client Test"],
                )
                html = self._render(package)
                self.assertIn(pallet.name, html)
                expiry = format_date(self.env, date(2027, 3, 31))
                for announced in ("[PA-001] Produit A", "L-LAB-1", "2027-03-31", expiry):
                    self.assertNotIn(announced, html)

    def _template(self, name, **criteria):
        """Un modèle reconnaissable à sa signature sur l'étiquette rendue."""
        return self.env["wms.label.template"].create(
            dict(criteria, name=name, signature_text="Signé : %s" % name)
        )

    def assertLabelTemplate(self, package, template):
        self.assertEqual(package._wms_get_label_template(), template)
        self.assertIn(template.signature_text, self._render(package))

    def test_announced_pallet_label_uses_its_client_and_reception_templates(self):
        """Avant le camion, le colis est vide : le modèle se choisit sur la
        palette (son client, le flux de réception), comme il se choisira une
        fois la marchandise reçue ; flux > client, comme pour tout colis."""
        listing, _action = self._confirmed()
        pallet = self._pallet(listing, "LAB-1")
        package = pallet.package_id
        client = self._template("modèle du client", partner_id=self.owner.id)
        self.assertLabelTemplate(package, client)
        # Reçue, la même palette garde le même modèle : il se lit alors sur
        # le stock du colis.
        self.env["stock.quant"]._update_available_quantity(
            pallet.product_id,
            self.env.ref("stock.stock_location_stock"),
            40,
            package_id=package,
            owner_id=pallet.owner_id,
        )
        self.env.invalidate_all()
        self.assertLabelTemplate(package, client)
        # Le flux d'une palette encore annoncée est la réception.
        announced = self._pallet(listing, "LAB-2").package_id
        reception = self._template("modèle de réception", flow_type="incoming")
        self._template("modèle d'expédition", flow_type="outgoing", sequence=1)
        self.assertLabelTemplate(announced, reception)

    def test_announced_pallet_label_uses_its_category_template(self):
        if "wms_zone_category_id" not in self.env["product.template"]._fields:
            self.skipTest("pas de catégorie sanitaire dans ce registre")
        listing, _action = self._confirmed()
        package = self._pallet(listing, "LAB-3").package_id
        category = self._template(
            "modèle de la catégorie", onssa_category_code=self.category.code
        )
        self.assertLabelTemplate(package, category)

    # ------------------------------------------------------------------
    # À la demande
    # ------------------------------------------------------------------
    def test_listing_prints_its_pallets_on_demand(self):
        listing, _action = self._confirmed()
        action = listing.action_print_pallet_labels()
        packages = listing.line_ids.pallet_id.package_id
        self.assertEqual(len(packages), 3, "un colis par palette, toutes imprimées")
        self.assertPrintsInDepthOrder(action, packages)

    def test_reception_prints_its_pallets_on_demand(self):
        self._skip_without_control()
        listing, _action = self._confirmed()
        action = listing.picking_id.with_user(self.operator).action_wms_print_pallet_labels()
        self.assertPrintsInDepthOrder(action, listing.line_ids.pallet_id.package_id)

    def test_reception_labels_listing_pallets_that_know_no_reception(self):
        """Un listing confirmé avant l'installation de wms_reception_valuation
        laisse des palettes sans réception : la réception du listing les
        étiquette. Une palette partie dans une autre réception (reliquat) y
        reste."""
        self._skip_without_control()
        if "picking_id" not in self.env["wms.pallet"]._fields:
            self.skipTest("wms_reception_valuation n'est pas installé")
        listing, _action = self._confirmed()
        picking = listing.picking_id
        without_reception = self._pallet(listing, "LAB-1")
        in_backorder = self._pallet(listing, "LAB-2")
        backorder = self.env["stock.picking"].create(
            {
                "picking_type_id": picking.picking_type_id.id,
                "location_id": picking.location_id.id,
                "location_dest_id": picking.location_dest_id.id,
                "partner_id": self.owner.id,
            }
        )
        # Le listing est lu par le magasinier, qui ne change pas la réception
        # d'une palette : l'état hérité se pose en superutilisateur.
        without_reception.sudo().write({"picking_id": False})
        in_backorder.sudo().write({"picking_id": backorder.id})
        action = picking.with_user(self.operator).action_wms_print_pallet_labels()
        labelled = self.env["stock.package"].browse(action["context"]["active_ids"])
        self.assertIn(without_reception.package_id, labelled)
        self.assertNotIn(in_backorder.package_id, labelled)
        self.assertIn(self._pallet(listing, "LAB-3").package_id, labelled)

    def test_control_sheet_prints_deepest_destination_first(self):
        self._skip_without_control()
        listing, _action = self._confirmed()
        control = self._control(listing.picking_id)
        self.assertEqual(control.line_ids.pallet_id, listing.line_ids.pallet_id)
        rack = self.env["stock.location"].create(
            {
                "name": "Rayon étiquettes",
                "usage": "internal",
                "location_id": self.env.ref("stock.stock_location_stock").id,
            }
        )
        depths = {"LAB-1": 1, "LAB-2": 9, "LAB-3": 5}
        depth_by_location_id = {}
        for line in control.line_ids:
            ref = line.pallet_id.client_ref
            location = self.env["stock.location"].create(
                {"name": "DEST-%s-P%02d" % (ref, depths[ref]), "usage": "internal",
                 "location_id": rack.id}
            )
            depth_by_location_id[location.id] = depths[ref]
            line.validated_location_id = location
        self._patch_depths(depth_by_location_id)
        deepest_first = [
            self._pallet(listing, ref).package_id.id for ref in ("LAB-2", "LAB-3", "LAB-1")
        ]
        for action in (
            control.with_user(self.operator).action_print_pallet_labels(),
            listing.picking_id.with_user(self.operator).action_wms_print_pallet_labels(),
            listing.action_print_pallet_labels(),
        ):
            self.assertEqual(action["context"]["active_ids"], deepest_first)
        # L'étiquette ne montre jamais d'emplacement (décision 20).
        packages = listing.line_ids.pallet_id.package_id
        html = self._render(packages)
        for location in control.line_ids.validated_location_id:
            self.assertNotIn(location.name, html)
            for package in packages:
                self.assertNotIn(location.name, package._wms_label_qr_payload())

    def test_a_pallet_without_package_is_named_not_skipped(self):
        listing, _action = self._confirmed()
        pallet = self._pallet(listing, "LAB-2")
        pallet.package_id = False
        with self.assertRaisesRegex(UserError, re.escape(pallet.name)):
            listing.action_print_pallet_labels()
        if self.control_available:
            with self.assertRaisesRegex(UserError, re.escape(pallet.name)):
                listing.picking_id.with_user(self.operator).action_wms_print_pallet_labels()
            control = self._control(listing.picking_id)
            # Sa ligne de contrôle lui redonne un colis (décision du
            # 12 novembre 2026) : retiré encore, la fiche la nomme aussi. Sur
            # une fiche, seul un responsable le retire (13 novembre 2026) : le
            # superutilisateur en tient lieu ici.
            pallet.sudo().package_id = False
            with self.assertRaisesRegex(UserError, re.escape(pallet.name)):
                control.with_user(self.operator).action_print_pallet_labels()

    def test_package_print_menu_still_prints_a_pallet(self):
        listing, _action = self._confirmed()
        package = self._pallet(listing, "LAB-3").package_id
        self.assertEqual(self.report.binding_model_id.model, "stock.package")
        self.assertEqual(self.report.binding_type, "report")
        self.assertIn(package.name, self._render(package))

    # ------------------------------------------------------------------
    # Droits : la lecture suffit, et rien ne l'élargit
    # ------------------------------------------------------------------
    def test_printing_writes_nothing(self):
        listing, _action = self._confirmed()
        wizards = self.Wizard.search_count([])
        write_date = listing.write_date
        listing.action_print_pallet_labels()
        if self.control_available:
            listing.picking_id.with_user(self.operator).action_wms_print_pallet_labels()
        self.assertEqual(self.Wizard.search_count([]), wizards, "aucun assistant enregistré")
        self.assertEqual(listing.write_date, write_date)
        # Le magasinier rend lui-même les étiquettes qu'on lui donne à imprimer.
        pallets = listing.line_ids.pallet_id
        html = self._render(pallets.package_id)
        for pallet in pallets:
            self.assertIn(pallet.name, html)

    def test_a_user_who_cannot_read_the_reception_cannot_print_it(self):
        listing, _action = self._confirmed()
        other_company = self.env["res.company"].create({"name": "Société sans accès"})
        outsider = self.env["res.users"].create(
            {
                "name": "Magasinier d'une autre société",
                "login": "labels_outsider",
                "company_id": other_company.id,
                "company_ids": [Command.set(other_company.ids)],
                "group_ids": [Command.set([self.env.ref("stock.group_stock_user").id])],
            }
        )
        with self.assertRaises(AccessError):
            listing.with_user(outsider).action_print_pallet_labels()
        if self.control_available:
            control = self._control(listing.picking_id)
            with self.assertRaises(AccessError):
                listing.picking_id.with_user(outsider).action_wms_print_pallet_labels()
            with self.assertRaises(AccessError):
                control.with_user(outsider).action_print_pallet_labels()
