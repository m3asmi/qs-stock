# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Bordereau transporteur.

L'exploitation demande un document distinct du bon de livraison :
expédition, poids, destinataire, informations transporteur. Le risque propre à
ce document est le poids — un transporteur signe ce qu'on lui annonce. Une
palette sans poids déclaré ne vaut donc pas zéro : le bordereau dit qu'il est
incomplet, et combien de palettes manquent à l'appel.
"""
from unittest.mock import patch

from lxml import html as lxml_html

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


def _wms_category_vals(env):
    """Catégorie ONSSA, uniquement là où le champ existe.

    `wms_zone_category_id` vient de wms_zone_constraint et devient obligatoire
    avec wms_onssa_ma, dont ce module ne dépend pas — d'où la double garde. Cette
    fonction prend `env` en paramètre plutôt que d'être une méthode de classe :
    une classe de test ne doit jamais emprunter le curseur d'une autre, qui est
    déjà fermé au moment où la seconde démarre.
    """
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


def _visible_text(html):
    """Le texte que lit le transporteur, sans l'en-tête ni les attributs.

    Le HTML brut porte les liens des feuilles de style, dont le nom contient
    une empreinte hexadécimale (``/web/assets/f49874d/…``) : chercher un
    montant dans ce HTML échoue au hasard de cette empreinte.
    """
    root = lxml_html.fromstring(html)
    for node in root.xpath("//head | //script | //style | //link"):
        node.drop_tree()
    return root.text_content()


# Les montants que la fixture pose sur l'article et la palette : leur partie
# entière, qui couvre toute précision d'affichage (987.7, 987.650), et les deux
# formes à deux décimales selon la langue.
_HIDDEN_AMOUNTS = (
    "987", "876", "765",
    "987.65", "987,65",  # list_price
    "876.54", "876,54",  # standard_price
    "765.43", "765,43",  # declared_value de la palette
)


@tagged("post_install", "-at_install", "wms_reports")
class TestWmsCarrierNote(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # `stock_picking_tier_validation` n'est pas une dépendance de ce
        # module mais l'est dans la suite complète : ces tests mesurent un
        # document, pas un circuit d'approbation.
        if "tier.definition" in cls.env:
            cls.env["tier.definition"].search(
                [("model_id.model", "=", "stock.picking")]
            ).unlink()
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Bordereau", "is_company": True}
        )
        cls.recipient = cls.env["res.partner"].create(
            {
                "name": "Supermarché Atlas",
                "street": "12 rue des Oliviers",
                "city": "Casablanca",
                "zip": "20000",
                "phone": "+212 522 00 00 00",
            }
        )
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.location_stock = cls.warehouse.lot_stock_id
        cls.location_output = cls.env["stock.location"].search(
            [("usage", "=", "customer")], limit=1
        ) or cls.env["stock.location"].create(
            {"name": "Clients Bordereau", "usage": "customer"}
        )
        cls.picking_type_out = cls.env["stock.picking.type"].search(
            [("code", "=", "outgoing"), ("warehouse_id", "=", cls.warehouse.id)],
            limit=1,
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article Bordereau",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )

    # ── Fabriques ────────────────────────────────────────────────────────

    def _make_picking(self):
        return self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "partner_id": self.recipient.id,
            }
        )

    def _make_pallet(self, name, carton_qty=72, weight=0.0):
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
                "weight": weight,
            }
        )
        pallet.state = "stored"
        return pallet

    def _ship(self, picking, pallets, qty_each=72):
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": qty_each * len(pallets),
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
                    "quantity": qty_each,
                }
            )
        return move

    def _render(self, picking):
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_carrier_note", picking.ids
        )
        return html.decode("utf-8")

    # ── Le document existe et s'imprime ──────────────────────────────────

    def test_carrier_note_is_offered_on_the_print_menu(self):
        action = self.env.ref("wms_reports.action_report_wms_carrier_note")
        self.assertEqual(action.model, "stock.picking")
        self.assertEqual(
            action.binding_model_id, self.env.ref("stock.model_stock_picking")
        )
        self.assertEqual(action.report_type, "qweb-pdf")

    def test_carrier_note_is_distinct_from_the_delivery_note(self):
        """Deux lecteurs, deux documents, nommés séparément."""
        carrier = self.env.ref("wms_reports.action_report_wms_carrier_note")
        delivery = self.env.ref("wms_reports.action_report_wms_delivery_note")
        self.assertNotEqual(carrier.report_name, delivery.report_name)

    def test_carrier_note_renders_html(self):
        picking = self._make_picking()
        self._ship(picking, [self._make_pallet("PK-BORD-1", weight=310.0)])
        html = self._render(picking)
        self.assertTrue(html, "rendu vide — un chemin de champ casse probablement")
        self.assertIn("Bordereau transporteur", html)

    def test_carrier_note_signs_for_the_company(self):
        """Le bloc de signature nomme la société du transfert, en dur nulle part."""
        picking = self._make_picking()
        self._ship(picking, [self._make_pallet("PK-SIGN-1", weight=120.0)])
        html = self._render(picking)
        self.assertIn(f"Pour {picking.company_id.name}", html)

    # ── Les quatre contenus exigés du bordereau ───────────────────────────

    def test_carrier_note_carries_the_transport_details(self):
        picking = self._make_picking()
        picking.write(
            {
                "wms_carrier_name": "Transports Chaouia",
                "wms_vehicle_plate": "1-AAA-000",
                "wms_driver_name": "Karim B.",
            }
        )
        self._ship(picking, [self._make_pallet("PK-BORD-2", weight=250.0)])

        html = self._render(picking)

        self.assertIn("Transports Chaouia", html)
        self.assertIn("1-AAA-000", html)
        self.assertIn("Karim B.", html)

    def test_carrier_note_does_not_name_the_goods_owners(self):
        """Le transporteur n'a pas à savoir qui d'autre entrepose dans l'entrepôt."""
        picking = self._make_picking()
        self._ship(picking, [self._make_pallet("PK-BORD-O1", weight=100.0)])

        html = self._render(picking)

        self.assertNotIn(self.owner.name, html)

    def test_carrier_note_names_neither_the_article_nor_its_value(self):
        """Guide C.10 : ni le détail article par article, ni la valeur."""
        self.product.write(
            {
                "default_code": "REF-BORD-42",
                "list_price": 987.65,
                "standard_price": 876.54,
            }
        )
        picking = self._make_picking()
        pallet = self._make_pallet("PK-BORD-A1", weight=100.0)
        pallet.declared_value = 765.43
        self._ship(picking, [pallet])

        html = self._render(picking)

        self.assertIn(picking.name, html)
        self.assertNotIn(self.product.name, html)
        self.assertNotIn("REF-BORD-42", html)
        # Le nom d'expédition vient d'une séquence (WH/OUT/00987 un jour) : il
        # est retiré avant de chercher la partie entière des montants.
        text = _visible_text(html).replace(picking.name, "")
        for amount in _HIDDEN_AMOUNTS:
            self.assertNotIn(amount, text)

    def test_visible_text_ignores_asset_links_but_keeps_amounts(self):
        """Une empreinte d'asset n'est pas un montant ; un montant affiché, si."""
        head = (
            '<html><head><link href="/web/assets/f49874d/987.65.min.css"/>'
            '<script src="/web/assets/876,54.js"></script></head>'
            '<body><img src="/x/765.43.png"/>'
        )
        # Sur le HTML brut, la recherche aurait échoué.
        self.assertIn("987.65", head)
        clean = _visible_text(head + "<p>Bordereau</p></body></html>")
        self.assertIn("Bordereau", clean)
        for amount in _HIDDEN_AMOUNTS:
            self.assertNotIn(amount, clean)
        shown = _visible_text(head + "<td>Valeur : 765,43</td></body></html>")
        self.assertIn("765,43", shown)
        rounded = _visible_text(head + "<td>987.7</td></body></html>")
        self.assertTrue(any(a in rounded for a in _HIDDEN_AMOUNTS))

    def test_carrier_note_names_the_recipient(self):
        picking = self._make_picking()
        self._ship(picking, [self._make_pallet("PK-BORD-3", weight=100.0)])

        html = self._render(picking)

        self.assertIn("Supermarché Atlas", html)
        self.assertIn("Casablanca", html)

    def test_carrier_note_states_the_shipment_reference(self):
        picking = self._make_picking()
        self._ship(picking, [self._make_pallet("PK-BORD-4", weight=100.0)])
        html = self._render(picking)
        self.assertIn(picking.name, html)

    # ── Le poids ─────────────────────────────────────────────────────────

    def test_weight_sums_the_declared_pallet_weights(self):
        picking = self._make_picking()
        self._ship(
            picking,
            [
                self._make_pallet("PK-BORD-W1", weight=310.5),
                self._make_pallet("PK-BORD-W2", weight=289.5),
            ],
        )

        weight = picking._wms_shipment_weight()

        self.assertEqual(weight["value"], 600.0)
        self.assertEqual(weight["unit_count"], 2)
        self.assertEqual(weight["missing"], 0)
        self.assertTrue(weight["complete"])
        self.assertEqual(weight["source"], "pallet")
        self.assertIn("600.00", self._render(picking))

    def test_weight_declares_itself_incomplete_rather_than_lying(self):
        """Une palette sans poids ne vaut pas zéro : le bordereau le dit."""
        picking = self._make_picking()
        self._ship(
            picking,
            [
                self._make_pallet("PK-BORD-M1", weight=310.0),
                self._make_pallet("PK-BORD-M2", weight=0.0),
            ],
        )

        weight = picking._wms_shipment_weight()

        self.assertEqual(weight["missing"], 1)
        self.assertEqual(weight["weighed"], 1)
        self.assertFalse(weight["complete"])
        self.assertEqual(
            weight["value"],
            310.0,
            "value ne compte que les poids connus — la palette non pesée "
            "n'invente pas de poids",
        )
        html = self._render(picking)
        self.assertIn("Total indisponible", html)
        self.assertNotIn(
            "Poids total",
            html,
            "un tonnage sous-estimé ne se présente jamais comme un total : "
            "le transporteur le signe",
        )

    def test_weight_falls_back_to_the_native_shipping_weight(self):
        """Sans palette sur l'expédition, le poids natif d'Odoo prend le relais."""
        picking = self._make_picking()
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 3,
                "uom_id": self.product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
            }
        )
        picking.shipping_weight = 42.0

        weight = picking._wms_shipment_weight()

        self.assertEqual(weight["source"], "native")
        self.assertEqual(weight["value"], 42.0)
        self.assertTrue(weight["complete"])

    def test_weight_without_any_source_is_reported_as_unknown(self):
        picking = self._make_picking()

        weight = picking._wms_shipment_weight()

        self.assertFalse(weight["complete"])
        self.assertIn("aucun poids renseigné", self._render(picking))

    # ── Le gel documentaire ──────────────────────────────────────────────

    def test_carrier_name_is_frozen_after_validation(self):
        """INV-134 couvre le transporteur comme les autres mentions."""
        picking = self._make_picking()
        # 3PL : la sortie et le stock qu'elle prend appartiennent au client.
        picking.write(
            {"wms_carrier_name": "Transports Chaouia", "owner_id": self.owner.id}
        )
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
        self.assertEqual(picking.state, "done")

        with self.assertRaises(UserError):
            picking.write({"wms_carrier_name": "Un autre transporteur"})
        self.assertEqual(picking.wms_carrier_name, "Transports Chaouia")


@tagged("post_install", "-at_install", "wms_reports")
class TestWmsClientReportMailer(TransactionCase):
    """Envoi automatique du rapport client.

    « Excel envoyé manuellement » → « PDF automatique par email ». L'édition
    existait ; la main qui l'envoie manquait. La tâche planifiée écrit à des
    tiers : elle est livrée désactivée, et ce test le vérifie.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Mailer = cls.env["wms.client.report.mailer"]
        cls.Mail = cls.env["mail.mail"]
        cls.Params = cls.env["ir.config_parameter"].sudo()
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article Rapport Client",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )

    def _owner_with_stock(self, name, email=None):
        owner = self.env["res.partner"].create({"name": name, "email": email})
        package = self.env["stock.package"].create({"name": "PK-%s" % name})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.warehouse.lot_stock_id.id,
                "quantity": 10,
                "package_id": package.id,
            }
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": self.product.id,
                "carton_qty": 10,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
            }
        )
        pallet.state = "stored"
        return owner

    def _mails_for(self, owner):
        return self.Mail.search(
            [("model", "=", "res.partner"), ("res_id", "=", owner.id)]
        )

    # ── La tâche planifiée ───────────────────────────────────────────────

    def test_cron_is_delivered_inactive(self):
        """Elle écrit à des tiers : son activation est une décision."""
        cron = self.env.ref("wms_reports.ir_cron_wms_client_report_mail")
        self.assertFalse(
            cron.active,
            "la tâche d'envoi aux clients ne doit jamais s'armer toute seule",
        )
        self.assertEqual(cron.interval_type, "months")
        self.assertIn("action_send_monthly_client_reports", cron.code)

    # ── L'envoi ──────────────────────────────────────────────────────────

    def test_each_client_with_stock_receives_its_report(self):
        owner = self._owner_with_stock("Client Rapport", "client@example.com")

        sent = self.Mailer.action_send_monthly_client_reports()

        self.assertGreaterEqual(sent, 1)
        mails = self._mails_for(owner)
        self.assertTrue(mails, "le client avec du stock reçoit son rapport")
        self.assertIn(owner, mails[-1].recipient_ids)
        self.assertTrue(
            mails[-1].attachment_ids, "le rapport part en pièce jointe, pas en corps"
        )

    def test_a_client_without_email_is_skipped_not_crashed(self):
        """L'envoi ne s'arrête pas au premier contact incomplet."""
        mute = self._owner_with_stock("Client Sans Adresse", False)
        heard = self._owner_with_stock("Client Joignable", "joignable@example.com")

        sent = self.Mailer.action_send_monthly_client_reports()

        self.assertGreaterEqual(sent, 1)
        self.assertFalse(self._mails_for(mute))
        self.assertTrue(self._mails_for(heard))

    def test_one_failing_client_does_not_silence_the_others(self):
        """Une donnée fautive chez un client n'annule pas l'envoi des autres."""
        broken = self._owner_with_stock("Client Fautif", "fautif@example.com")
        healthy = self._owner_with_stock("Client Sain", "sain@example.com")
        real_render = type(self.Mailer)._wms_render_client_report

        def render(model, owner, report_date):
            if owner == broken:
                raise ValueError("rendu impossible pour ce client")
            return real_render(model, owner, report_date)

        with patch.object(
            type(self.Mailer), "_wms_render_client_report", render
        ):
            sent = self.Mailer.action_send_monthly_client_reports()

        self.assertGreaterEqual(sent, 1)
        self.assertFalse(self._mails_for(broken))
        self.assertTrue(
            self._mails_for(healthy),
            "le client sain reçoit son rapport malgré l'échec du voisin",
        )

    def test_a_client_without_stock_receives_nothing(self):
        idle = self.env["res.partner"].create(
            {"name": "Client Sans Stock", "email": "idle@example.com"}
        )

        self.Mailer.action_send_monthly_client_reports()

        self.assertFalse(self._mails_for(idle))

    def test_copies_go_to_the_configured_recipients(self):
        owner = self._owner_with_stock("Client Copie", "copie@example.com")
        watcher = self.env["res.partner"].create(
            {"name": "Exploitation", "email": "exploit@example.com"}
        )
        self.Params.set_str(
            self.Mailer.COPY_RECIPIENTS_PARAM, str(watcher.id)
        )

        self.Mailer.action_send_monthly_client_reports()

        self.assertIn(watcher, self._mails_for(owner)[-1].recipient_ids)

    def test_a_deleted_template_sends_nothing_and_says_so(self):
        self._owner_with_stock("Client Modèle Absent", "absent@example.com")
        self.env.ref("wms_reports.mail_template_client_report").unlink()

        self.assertEqual(self.Mailer.action_send_monthly_client_reports(), 0)

    # ── La date d'arrêté ─────────────────────────────────────────────────

    def test_report_date_is_the_day_of_sending(self):
        """L'édition ne sait pas remonter le temps : elle n'annonce pas d'arrêté.

        `wms.report.stock.wizard` lit `stock.quant`, qui ne porte que les
        quantités courantes ; le contexte `to_date` qu'elle pose n'est lu par
        aucun code du socle pour ce modèle. Annoncer une fin de mois tout en
        envoyant le stock du jour ferait un document faux, que le client
        comparerait à sa facture.
        """
        self.assertEqual(self.Mailer._wms_report_date(), fields.Date.today())

    def test_an_external_contact_is_never_put_in_copy(self):
        """La copie voit passer le stock de tous les clients."""
        portal_partner = self.env["res.partner"].create(
            {"name": "Contact client externe", "email": "externe@example.com"}
        )
        self.env["res.users"].create(
            {
                "name": "Utilisateur portail",
                "login": "portail_copie_rapport",
                "partner_id": portal_partner.id,
                "group_ids": [(6, 0, [self.env.ref("base.group_portal").id])],
            }
        )
        self.Params.set_str(
            self.Mailer.COPY_RECIPIENTS_PARAM, str(portal_partner.id)
        )

        self.assertNotIn(portal_partner, self.Mailer._wms_copy_recipients())

    def test_a_blank_email_is_not_an_email(self):
        owner = self._owner_with_stock("Client Adresse Blanche", "   ")

        self.Mailer.action_send_monthly_client_reports()

        self.assertFalse(self._mails_for(owner))

    def test_report_date_can_be_forced(self):
        forced = self.Mailer._wms_report_date("2026-06-30")
        self.assertEqual(forced.isoformat(), "2026-06-30")
