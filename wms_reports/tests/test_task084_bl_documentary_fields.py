# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""TASK-084 — Bon de livraison cible.

FLOW-092 (INV-133) : une sortie de 10 palettes de 72 cartons, dont une
entamée à 52, doit afficher 10 palettes et 700 cartons sur le BL, en
distinguant la palette entamée.

FLOW-093 (INV-134) : une fois le picking validé, les champs documentaires
sont figés — une tentative de modification est refusée, et un BL réimprimé
est identique au premier.
"""
import lxml.html

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install", "wms_reports")
class TestWmsBlDocumentaryFields(TransactionCase):
    @classmethod
    def _wms_disable_tier_validation(cls):
        """Neutraliser la validation à niveaux, uniquement là où elle existe.

        `stock_picking_tier_validation` n'est pas une dépendance de ce module,
        mais il est installé dans la suite complète : `button_validate()` y
        exige alors une revue préalable. Or FLOW-093 porte sur le gel des
        champs documentaires après validation, pas sur le circuit
        d'approbation — patron repris de
        wms_3pl_billing/tests/common_overrun_billing.py.
        """
        if "tier.definition" not in cls.env:
            return
        cls.env["tier.definition"].search(
            [("model_id.model", "=", "stock.picking")]
        ).unlink()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_disable_tier_validation()
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client TASK-084", "is_company": True}
        )
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.location_stock = cls.warehouse.lot_stock_id
        cls.location_output = cls.env["stock.location"].search(
            [("usage", "=", "customer")], limit=1
        )
        if not cls.location_output:
            cls.location_output = cls.env["stock.location"].create(
                {"name": "Clients TASK-084", "usage": "customer"}
            )
        cls.picking_type_out = cls.env["stock.picking.type"].search(
            [
                ("code", "=", "outgoing"),
                ("warehouse_id", "=", cls.warehouse.id),
            ],
            limit=1,
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article Palette BL",
                "is_storable": True,
                **cls._wms_category_vals(),
            }
        )

    @classmethod
    def _wms_category_vals(cls):
        """Catégorie ONSSA, uniquement là où le champ existe.

        `wms_zone_category_id` vient de wms_zone_constraint et devient
        obligatoire avec wms_onssa_ma, dont ce module ne dépend pas — d'où la
        double garde, reprise de wms_3pl_billing/tests/common_invoice_generation.py.
        Sans elle le test passe installé seul et casse dès que la suite
        complète l'est : c'est exactement ce que l'e2e du BL doit attraper.
        """
        if "wms_zone_category_id" not in cls.env["product.template"]._fields:
            return {}
        category = cls.env.ref(
            "wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False
        )
        return {"wms_zone_category_id": category.id} if category else {}

    def _make_picking(self):
        return self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "partner_id": self.owner.id,
            }
        )

    def _make_pallet(self, name, carton_qty=72):
        package = self.env["stock.package"].create({"name": name})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.location_stock.id,
                "quantity": carton_qty,
                "package_id": package.id,
            }
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "carton_qty": carton_qty,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
            }
        )
        pallet.state = "stored"
        return pallet

    def _render_bl(self, picking):
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_delivery_note", picking.ids
        )
        return html

    # ------------------------------------------------------------------
    # FLOW-092 / INV-133 — double lecture palette et carton
    # ------------------------------------------------------------------
    def test_flow_092_pallets_and_cartons_distinguish_open_pallet(self):
        picking = self._make_picking()
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 9 * 72 + 52,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "state": "assigned",
            }
        )
        full_pallets = [self._make_pallet(f"PK-BL-FULL-{i}") for i in range(9)]
        open_pallet = self._make_pallet("PK-BL-OPEN")

        for pallet in full_pallets:
            self.env["stock.move.line"].create(
                {
                    "picking_id": picking.id,
                    "move_id": move.id,
                    "product_id": self.product.id,
                    "uom_id": self.product.uom_id.id,
                    "location_id": self.location_stock.id,
                    "location_dest_id": self.location_output.id,
                    "package_id": pallet.package_id.id,
                    "quantity": 72,
                }
            )
        self.env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "package_id": open_pallet.package_id.id,
                "quantity": 52,
            }
        )

        pallet_count, carton_total = picking._wms_pallet_totals()
        self.assertEqual(pallet_count, 10, "10 palettes référencées par ce BL")
        self.assertEqual(carton_total, 700, "9x72 + 52 = 700 cartons")

        html = self._render_bl(picking).decode("utf-8")
        self.assertIn("10</span> palette", html)
        self.assertIn("700</span> carton", html)
        self.assertEqual(
            html.count("Palette entamée"), 1, "une seule palette distinguée comme entamée"
        )
        self.assertEqual(html.count("Palette pleine"), 9)

    # ------------------------------------------------------------------
    # Les trois parties : propriétaire, destinataire, dépositaire
    # ------------------------------------------------------------------
    def _make_owned_move_line(self, picking, owner, quantity=5, name=None):
        """Expédier une palette appartenant à `owner`.

        La propriété passe par `wms.pallet.owner_id`, PAS par
        `stock.move.line.owner_id`. Ce dernier est la consignation native
        d'Odoo, que ce dépôt ne renseigne jamais : la ségrégation client
        vit sur la palette (voir
        `wms_picking_strategy.stock_move._wms_reserve_pallets`). Une version
        antérieure de ces tests posait `move_line.owner_id` et validait donc
        une lecture que la donnée réelle n'aurait jamais alimentée.
        """
        package = self.env["stock.package"].create(
            {"name": name or ("PACK-OWNER-%s" % owner.id)}
        )
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.location_stock.id,
                "quantity": quantity,
                "package_id": package.id,
            }
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": self.product.id,
                "carton_qty": quantity,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
            }
        )
        pallet.state = "stored"
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": quantity,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
            }
        )
        return self.env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "package_id": package.id,
                "quantity": quantity,
            }
        )

    def test_expedition_report_finds_lines_when_only_the_pallet_carries_the_owner(self):
        """Le rapport d'expédition par client doit RAMENER des lignes.

        Il filtrait sur ``stock.move.line.owner_id``. Le coeur d'Odoo le
        renseigne à la validation, mais uniquement en recopiant
        ``picking.owner_id`` quand l'en-tête en porte un. Un flux sans
        propriétaire d'en-tête — tout ce qui ne vient pas de
        ``wms_outbound_request`` — sortait donc du rapport en silence, alors
        que ses palettes désignent parfaitement leur client. Un rapport vide
        se lit « aucune expédition », pas « mauvais champ », et le test
        précédent ne vérifiait que le rendu HTML non vide — ce qu'un rapport
        sans lignes satisfait très bien.

        On vérifie donc les deux sens : la ligne du client remonte, et celle
        d'un autre client ne remonte pas.
        """
        other = self.env["res.partner"].create({"name": "Autre client 3PL"})
        picking = self._make_picking()
        self._make_owned_move_line(picking, self.owner, name="PACK-EXP-A")
        self._make_owned_move_line(picking, other, name="PACK-EXP-B")
        # On force l'état plutôt que de valider : `button_validate` ferait
        # intervenir les gardes des modules frères (valeur déclarée, contrôle
        # au chargement), hors sujet ici. Le picking ne portant pas
        # d'`owner_id`, `_action_done` n'aurait de toute façon rien recopié
        # sur les lignes — l'état final testé est donc bien celui de la
        # production pour ce flux.
        picking.move_ids.write({"state": "done"})
        picking.write({"state": "done"})

        report = self.env[
            "report.wms_reports.report_wms_expedition_by_client"
        ]
        mine = report._get_expedition_moves(self.owner.id, False, False)
        theirs = report._get_expedition_moves(other.id, False, False)

        self.assertTrue(
            mine, "Aucune ligne d'expédition trouvée pour le propriétaire réel"
        )
        # La cause racine, épinglée correctement : ce picking ne porte pas
        # d'``owner_id`` d'en-tête, donc `_action_done` n'a rien à recopier
        # sur les lignes et la consignation native reste vide. C'est le cas
        # de tout flux qui ne passe pas par `wms_outbound_request` — et
        # c'est celui que l'ancien filtre perdait en silence.
        self.assertFalse(
            picking.owner_id,
            "Ce scénario vaut pour un picking sans propriétaire d'en-tête",
        )
        self.assertFalse(
            mine.filtered(lambda ml: ml.owner_id),
            "Sans owner_id d'en-tête, la consignation native reste vide : "
            "seule la palette porte la propriété",
        )
        self.assertEqual(
            mine.package_id.mapped("name"),
            ["PACK-EXP-A"],
            "Le rapport doit ramener exactement la palette du client",
        )
        self.assertEqual(
            theirs.package_id.mapped("name"),
            ["PACK-EXP-B"],
            "La palette d'un client ne doit jamais remonter chez un autre",
        )

    def test_owner_and_consignee_are_printed_as_distinct_parties(self):
        """Le BL nomme le propriétaire ET le destinataire, jamais deux fois le même.

        En 3PL le propriétaire de la marchandise et celui qui la reçoit sont
        deux parties distinctes — SAP les sépare de même (fonction partenaire
        `SH` d'un côté, `Owner` porté par le quant de l'autre). Imprimer deux
        fois le même partenaire sous deux libellés ne prouve rien au client.
        """
        consignee = self.env["res.partner"].create(
            {"name": "Destinataire TASK-084", "street": "12 rue du Port"}
        )
        picking = self._make_picking()
        picking.partner_id = consignee
        self._make_owned_move_line(picking, self.owner)

        self.assertEqual(picking._wms_goods_owner(), self.owner)
        self.assertEqual(picking._wms_delivery_address(), consignee)

        html = self._render_bl(picking).decode("utf-8")
        self.assertIn("Client (Propriétaire)", html)
        self.assertIn("Adresse de livraison", html)
        self.assertIn(self.owner.name, html)
        self.assertIn(consignee.name, html)

    def test_owner_block_falls_back_without_duplicating(self):
        """Sans palette expédiée, le BL ne répète pas la même adresse.

        Repli sur `picking.owner_id or picking.partner_id` — la même
        résolution que `wms_picking_strategy._wms_expected_owner`, pour qu'un
        picking ne désigne pas deux clients selon qu'on le réserve ou qu'on
        l'imprime. Le bloc « Adresse de livraison » disparaît alors, faute
        d'une seconde partie à nommer.
        """
        picking = self._make_picking()
        self.assertEqual(
            picking._wms_goods_owner(), picking.owner_id or picking.partner_id
        )

        html = self._render_bl(picking).decode("utf-8")
        self.assertIn(self.owner.name, html)
        self.assertNotIn(
            "Adresse de livraison",
            html,
            "sans second partenaire, ce bloc répéterait l'en-tête",
        )

    def test_multi_owner_picking_is_flagged_not_refused(self):
        """Un transfert multi-propriétaires s'imprime en le signalant.

        TASK-084 déclare `business_workflow: none` : ce document ne bloque
        rien, il rend l'anomalie visible.
        """
        second_owner = self.env["res.partner"].create(
            {"name": "Second propriétaire TASK-084", "is_company": True}
        )
        picking = self._make_picking()
        self._make_owned_move_line(picking, self.owner)
        self._make_owned_move_line(picking, second_owner)

        self.assertEqual(len(picking._wms_goods_owner()), 2)
        html = self._render_bl(picking).decode("utf-8")
        self.assertIn("2</span> propriétaires", html)

    def test_pallet_section_absent_when_no_pallet_involved(self):
        """Cas limite — sortie sans palette : le BL s'imprime normalement."""
        picking = self._make_picking()
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.location_stock.id,
                "quantity": 10,
            }
        )
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 4,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "state": "assigned",
            }
        )
        self.env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "quantity": 4,
            }
        )
        self.assertEqual(picking._wms_pallet_totals(), (0, 0))
        html = self._render_bl(picking)
        self.assertTrue(html, "le BL doit s'imprimer même sans palette")

    def test_dlc_read_on_the_shipped_pallet_not_another(self):
        """La DLC imprimée est celle de la palette expédiée.

        `wms.pallet.lot` n'impose aucune unicité sur `lot_id` : un lot de
        production réparti sur plusieurs palettes — cas normal en 3PL — peut
        porter des DLC différentes. Une lecture globale du lot imprimerait la
        date d'une autre palette sans le signaler.
        """
        lot = self.env["stock.lot"].create(
            {"name": "LOT-DLC-084", "product_id": self.product.id}
        )
        shipped = self._make_pallet("PK-BL-DLC-SHIPPED")
        other = self._make_pallet("PK-BL-DLC-OTHER")
        self.env["wms.pallet.lot"].create(
            {
                "pallet_id": shipped.id,
                "lot_id": lot.id,
                "expiry_date": "2026-11-30",
                "carton_qty": 72,
            }
        )
        self.env["wms.pallet.lot"].create(
            {
                "pallet_id": other.id,
                "lot_id": lot.id,
                "expiry_date": "2026-07-15",
                "carton_qty": 72,
            }
        )

        picking = self._make_picking()
        self.assertEqual(
            picking._wms_lot_expiry(lot, shipped.package_id),
            fields.Date.to_date("2026-11-30"),
            "la DLC doit venir de la palette expédiée",
        )
        self.assertEqual(
            picking._wms_lot_expiry(lot, other.package_id),
            fields.Date.to_date("2026-07-15"),
        )
        # Sans palette identifiable, la date la plus proche est la seule
        # approximation sûre sur une denrée.
        self.assertEqual(
            picking._wms_lot_expiry(lot),
            fields.Date.to_date("2026-07-15"),
        )

    # ------------------------------------------------------------------
    # Le BL se lit dans la langue du client
    # ------------------------------------------------------------------
    def _make_lot_pallet(self, name, lot, carton_qty, expiry_date):
        package = self.env["stock.package"].create({"name": name})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.location_stock.id,
                "quantity": carton_qty,
                "package_id": package.id,
                "lot_id": lot.id,
            }
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "carton_qty": carton_qty,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
                "lot_line_ids": [
                    (
                        0,
                        0,
                        {
                            "lot_id": lot.id,
                            "expiry_date": expiry_date,
                            "carton_qty": carton_qty,
                        },
                    )
                ],
            }
        )
        pallet.state = "stored"
        return pallet

    def test_delivery_note_reads_right_in_the_client_language(self):
        """Un mouvement de 100 servi par deux palettes (60 et 40), en français.

        La quantité demandée est celle du mouvement : imprimée sur chaque
        palette, elle se lirait 200. La DLC, la température et la date suivent
        la langue du client ; un BL pas encore validé est daté de sa date
        prévue, comme le bordereau transporteur.
        """
        self.env["res.lang"]._activate_lang("fr_FR")
        self.owner.lang = "fr_FR"
        lot = self.env["stock.lot"].create(
            {"name": "LOT-BL-232", "product_id": self.product.id}
        )
        pallets = [
            self._make_lot_pallet("PK-BL-232-60", lot, 60, "2027-03-01"),
            self._make_lot_pallet("PK-BL-232-40", lot, 40, "2027-03-01"),
        ]
        picking = self._make_picking()
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 100,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "state": "assigned",
            }
        )
        for pallet in pallets:
            self.env["stock.move.line"].create(
                {
                    "picking_id": picking.id,
                    "move_id": move.id,
                    "product_id": self.product.id,
                    "uom_id": self.product.uom_id.id,
                    "location_id": self.location_stock.id,
                    "location_dest_id": self.location_output.id,
                    "package_id": pallet.package_id.id,
                    "lot_id": lot.id,
                    "quantity": pallet.carton_qty,
                }
            )
        # Après les mouvements : la date prévue du picking se calcule sur eux.
        picking.write(
            {"scheduled_date": "2026-11-05 12:00:00", "wms_temperature": -18.5}
        )
        self.assertFalse(picking.date_done)

        # Imprimé par un utilisateur anglophone : le document suit le client.
        html, _mime = (
            self.env["ir.actions.report"]
            .with_context(lang="en_US")
            ._render_qweb_html("wms_reports.report_wms_delivery_note", picking.ids)
        )
        html = html.decode("utf-8")
        root = lxml.html.fromstring(html)
        rows = root.xpath("(//table[contains(@class, 'table-bordered')])[1]/tbody/tr")
        self.assertEqual(len(rows), 2, "une ligne par palette")
        cells = [[td.text_content().strip() for td in row.xpath("./td")] for row in rows]
        self.assertEqual(
            [row[3] for row in cells],
            ["100,00", ""],
            "la quantité demandée du mouvement ne s'imprime qu'une fois",
        )
        self.assertEqual([row[4] for row in cells], ["60,00", "40,00"])
        self.assertEqual([row[7] for row in cells], ["01/03/2027", "01/03/2027"])
        self.assertNotIn("2027-03-01", html)
        self.assertIn("05/11/2026", html, "un BL non validé porte sa date prévue")
        self.assertIn("18,5", html)
        self.assertNotIn("18.5", html)

    # ------------------------------------------------------------------
    # FLOW-093 / INV-134 — champs documentaires figés après validation
    # ------------------------------------------------------------------
    def _validate_simple_delivery(self, picking):
        # 3PL : la sortie et le stock qu'elle prend appartiennent au client.
        picking.owner_id = self.owner
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.location_stock.id,
                "quantity": 5,
                "owner_id": self.owner.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 5,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.quantity = 5
        if "barcode_scanned" in self.env["stock.move.line"]._fields:
            # TASK-104 : si `wms_scan_enforce` est installé, le type de
            # sortie est armé par défaut — un scan réel, plutôt qu'un
            # désarmement. Ce module ne dépend pas de `wms_scan_enforce` :
            # le champ (et la garde qu'il sert) peuvent être absents.
            picking.move_line_ids.barcode_scanned = True
        picking.with_context(skip_backorder=True).button_validate()

    def test_documentary_fields_editable_before_validation(self):
        picking = self._make_picking()
        picking.write({"wms_vehicle_plate": "1-AAA-000"})
        self.assertEqual(picking.wms_vehicle_plate, "1-AAA-000")

    def test_documentary_fields_frozen_after_validation(self):
        picking = self._make_picking()
        picking.write(
            {
                "wms_vehicle_plate": "1-AAA-000",
                "wms_driver_name": "Karim B.",
                "wms_temperature": -18.0,
                "wms_free_text": "Chambre négative 2",
            }
        )
        self._validate_simple_delivery(picking)
        self.assertEqual(picking.state, "done")

        with self.assertRaises(UserError):
            picking.write({"wms_vehicle_plate": "2-ZZZ-999"})
        self.assertEqual(
            picking.wms_vehicle_plate,
            "1-AAA-000",
            "l'immatriculation n'a pas bougé après le refus",
        )

        # Une écriture sur un champ non documentaire reste possible : la
        # garde ne bloque pas tout le picking, seulement les quatre champs.
        picking.write({"note": "commentaire interne post-validation"})

    def test_reprinted_bl_identical_after_frozen_write_attempt(self):
        picking = self._make_picking()
        picking.write({"wms_vehicle_plate": "1-AAA-000"})
        self._validate_simple_delivery(picking)

        html_before = self._render_bl(picking)
        with self.assertRaises(UserError):
            picking.write({"wms_vehicle_plate": "2-ZZZ-999"})
        html_after = self._render_bl(picking)

        self.assertEqual(
            html_before, html_after, "le BL réimprimé est identique au premier"
        )

    # ------------------------------------------------------------------
    # Régression — le module s'installe et s'imprime sans wms_outbound_request
    # ------------------------------------------------------------------
    def test_client_request_reference_blank_when_no_request_module(self):
        picking = self._make_picking()
        self.assertEqual(picking._wms_client_request_reference(), "")
