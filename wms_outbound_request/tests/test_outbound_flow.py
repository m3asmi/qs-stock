# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""TASK-082 — Proposition de palettes, génération du picking et lien.

Couvre FLOW-089 (cloisonnement par propriétaire dans la proposition),
INV-127 (aucune palette d'un autre client, même à DLC plus courte) et
INV-129 (le lien demande ↔ picking survit à la validation).
"""

import re
from datetime import date

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form
from odoo.tests.common import tagged

from ..models.security import with_server_guard
from .common import HEADER, OutboundRequestCase


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestOutboundFlow(OutboundRequestCase):
    def setUp(self):
        super().setUp()
        # Article partagé : Alpha et Gamma en possèdent tous deux ; la
        # palette de Gamma porte la DLC la plus courte (piège FEFO).
        self.alpha_shared = self._make_pallet(
            self.product_shared,
            30,
            owner=self.alpha,
            expiry_date=date(2027, 5, 1),
            name="SA",
        )
        self.gamma_shared = self._make_pallet(
            self.product_shared,
            30,
            owner=self.gamma,
            expiry_date=date(2026, 1, 1),
            name="SG",
        )

    def _shared_request(self, quantity=10, strategy=None):
        request = self._make_request(owner=self.alpha, strategy=strategy)
        rows = [list(HEADER)] + [
            [
                "REF-S",
                "PS-082",
                "Article Partagé 082",
                quantity,
                "carton",
                "",
                "",
                "",
            ]
        ]
        return self._import(request, rows)

    # ------------------------------------------------------------------
    # FLOW-089 / INV-127 — cloisonnement par propriétaire
    # ------------------------------------------------------------------
    def test_flow_089_only_the_owner_pallets_are_proposed(self):
        request = self._shared_request()
        request.action_propose_pallets()
        line = request.line_ids
        self.assertEqual(request.state, "proposed")
        self.assertIn(self.alpha_shared, line.proposed_pallet_ids)
        self.assertNotIn(self.gamma_shared, line.proposed_pallet_ids)

    def test_availability_ignores_the_other_client_stock(self):
        request = self._shared_request(quantity=50)
        line = request.line_ids
        # Alpha n'a que 30 cartons ; les 30 de Gamma ne comptent pas.
        self.assertEqual(line.quantity, 30)
        self.assertTrue(line.is_partial)

    def test_cartons_reserved_by_another_delivery_are_not_available(self):
        """Audit logistics, point 4 : la palette de 30 cartons dont 20 sont déjà
        réservés par une première sortie n'en offre que 10 à la seconde."""
        first = self._shared_request(quantity=20)
        picking = first.action_generate_picking()
        self.assertEqual(sum(picking.move_ids.mapped("quantity")), 20)
        second = self._shared_request(quantity=30)
        line = second.line_ids
        self.assertEqual(second._wms_available_cartons(self.product_shared), 10)
        self.assertEqual(line.quantity_available, 10)
        self.assertEqual(line.quantity, 10)
        self.assertTrue(line.is_partial)

    def test_a_fractional_reservation_takes_a_whole_carton(self):
        first = self._shared_request(quantity=20)
        picking = first.action_generate_picking()
        picking.move_line_ids.quantity = 20.5
        second = self._make_request(owner=self.alpha)
        self.assertEqual(second._wms_available_cartons(self.product_shared), 9)

    def test_quarantined_pallet_is_neither_proposed_nor_available(self):
        """Décision du 11 octobre 2026 : la palette non conforme reçue en
        quarantaine n'est servie à aucune sortie, même à DLC plus courte."""
        held = self._make_pallet(
            self.product_shared,
            20,
            owner=self.alpha,
            expiry_date=date(2026, 2, 1),
            name="SQ",
        )
        held._wms_set_quarantined()
        request = self._shared_request()
        self.assertEqual(request._wms_available_cartons(self.product_shared), 30)
        request.action_propose_pallets()
        line = request.line_ids
        self.assertIn(self.alpha_shared, line.proposed_pallet_ids)
        self.assertNotIn(held, line.proposed_pallet_ids)

    def test_proposal_lists_the_locations_for_the_coordinator(self):
        request = self._shared_request()
        request.action_propose_pallets()
        self.assertIn(self.shelf, request.line_ids.proposed_location_ids)
        self.assertIn(self.shelf, request.proposed_location_ids)

    def test_open_pallet_strategy_is_honoured(self):
        """Le mode est transmis au moteur de TASK-081, pas réimplémenté."""
        request = self._shared_request(strategy="palette_entamee")
        # Aucune palette entamée : la proposition est vide, la demande reste
        # exploitable et le picking reste générable (jamais un blocage).
        request.action_propose_pallets()
        self.assertFalse(request.line_ids.proposed_pallet_ids)
        self.alpha_shared.write(
            {
                "is_open": True,
                "residual_carton_qty": 12,
                "lot_line_ids": [
                    (1, self.alpha_shared.lot_line_ids.id, {"residual_carton_qty": 12})
                ],
            }
        )
        request.action_propose_pallets()
        self.assertIn(self.alpha_shared, request.line_ids.proposed_pallet_ids)

    def test_precise_pallet_of_another_owner_is_refused(self):
        with self.assertRaises(ValidationError):
            self._make_request(
                owner=self.alpha,
                strategy="palette_precise",
                pallet=self.gamma_shared,
            )

    def test_precise_mode_requires_a_pallet(self):
        with self.assertRaises(ValidationError):
            self._make_request(owner=self.alpha, strategy="palette_precise")

    # ------------------------------------------------------------------
    # INV-129 — le lien demande ↔ picking
    # ------------------------------------------------------------------
    def test_generate_picking_links_both_ways(self):
        request = self._shared_request()
        picking = request.action_generate_picking()
        self.assertEqual(request.state, "done")
        self.assertEqual(request.picking_id, picking)
        self.assertEqual(picking.wms_outbound_request_id, request)
        self.assertEqual(picking.owner_id, self.alpha)
        self.assertEqual(picking.origin, request.name)
        self.assertEqual(len(picking.move_ids), 1)
        self.assertEqual(picking.move_ids.product_uom_qty, 10)
        self.assertEqual(request.line_ids.move_id, picking.move_ids)

    def test_picking_is_planned_on_the_requested_day(self):
        """Le bon est planifié le jour demandé, lu dans le fuseau de la société,
        et chaque mouvement porte cette date : sans elle, Odoo replanifiait le
        bon à l'heure de sa génération."""
        self.env.company.partner_id.tz = "America/Bogota"
        request = self._shared_request()
        picking = request.action_generate_picking()
        local = fields.Datetime.context_timestamp(
            picking.with_context(tz="America/Bogota"), picking.scheduled_date
        )
        self.assertEqual(local.date(), date(2026, 9, 7))
        self.assertEqual(set(picking.move_ids.mapped("date")), {picking.scheduled_date})

    def test_picking_carries_the_requested_strategy(self):
        request = self._shared_request(strategy="fifo")
        picking = request.action_generate_picking()
        self.assertEqual(picking.wms_picking_strategy, "fifo")

    def test_default_strategy_is_the_one_of_task_081(self):
        request = self._make_request()
        self.assertEqual(request.wms_picking_strategy, "fefo")

    def test_link_survives_validation(self):
        request = self._shared_request()
        picking = request.action_generate_picking()
        picking.action_assign()
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.wms_outbound_request_id, request)
        self.assertEqual(request.picking_id, picking)

    def test_backorder_keeps_the_outbound_request_link(self):
        """INV-129 — un RELIQUAT RÉEL sert encore la demande d'origine.

        ``test_link_survives_validation`` ne prouve le lien qu'à travers une
        validation complète (``skip_backorder=True``) : aucun second picking
        n'y est jamais créé. Ce test déclenche le vrai magasin à reliquat
        d'Odoo — préparation partielle, assistant
        ``stock.backorder.confirmation`` — pour prouver que le second
        picking ainsi créé porte, lui aussi, ``wms_outbound_request_id``.
        C'est ce lien, posé sur CHAQUE picking émis pour la demande, que le
        contrôle au chargement (``wms_scan_enforce``) doit pouvoir
        retrouver, y compris sur un reliquat.

        Hors société 3PL, Odoo pose encore la question : la sortie 3PL, qui
        reporte d'elle-même, est prouvée par
        ``test_3pl_partial_delivery_backorders_without_asking``.
        """
        self.env.company.wms_3pl = False
        request = self._shared_request(quantity=10)
        picking = self._partial_picking(request)
        res_dict = picking.button_validate()
        backorder_wizard = Form(
            self.env["stock.backorder.confirmation"].with_context(
                **res_dict["context"]
            )
        ).save()
        backorder_wizard.process()
        self.assertEqual(picking.state, "done")

        backorder = self.env["stock.picking"].search(
            [("backorder_id", "=", picking.id)]
        )
        self.assertTrue(backorder, "Odoo aurait dû générer un reliquat")
        self.assertEqual(backorder.wms_outbound_request_id, request)

        # Le lien côté demande (``picking_id``) est un many2one unique posé
        # à la génération : il désigne toujours le picking d'origine, pas le
        # reliquat. C'est le champ posé sur CHAQUE picking, retrouvable par
        # recherche, qui rend le rapprochement au chargement possible sur les deux.
        self.assertEqual(request.picking_id, picking)
        pickings_of_the_request = self.env["stock.picking"].search(
            [("wms_outbound_request_id", "=", request.id)]
        )
        self.assertEqual(pickings_of_the_request, picking | backorder)

    def _partial_picking(self, request):
        picking = request.action_generate_picking()
        picking.action_assign()
        picking.move_ids.picked = True
        # Préparation partielle : 6 sur les 10 demandés -> reliquat.
        picking.move_ids.quantity = 6
        return picking

    def test_3pl_partial_delivery_backorders_without_asking(self):
        """CDC v3 §7.2, décision du client du 17/11 : sur une sortie 3PL, la
        demande non préparée part au reliquat à la validation, sans
        l'assistant « Créer un reliquat ? ». Le reliquat garde la demande et
        le propriétaire, et reste une sortie du même type."""
        self.env.company.wms_3pl = True
        request = self._shared_request(quantity=10)
        picking = self._partial_picking(request)
        self.assertEqual(picking.picking_type_id.create_backorder, "ask")
        result = picking.button_validate()
        self.assertNotEqual(
            isinstance(result, dict) and result.get("res_model"),
            "stock.backorder.confirmation",
        )
        self.assertEqual(picking.state, "done")
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1, "Odoo aurait dû générer un reliquat")
        self.assertEqual(backorder.wms_outbound_request_id, request)
        self.assertTrue(backorder.owner_id)
        self.assertEqual(backorder.owner_id, request.owner_id)
        self.assertEqual(backorder.picking_type_id, picking.picking_type_id)
        self.assertEqual(backorder.move_ids.product_uom_qty, 4)
        self.assertEqual(sum(picking.move_ids.mapped("quantity")), 6)

    def test_3pl_partial_delivery_keeps_a_no_backorder_type(self):
        """Un type de sortie réglé « Jamais de reliquat » le reste : la
        validation annule le reste, comme dans Odoo."""
        self.env.company.wms_3pl = True
        request = self._shared_request(quantity=10)
        picking = self._partial_picking(request)
        picking.picking_type_id.create_backorder = "never"
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.backorder_ids)

    def test_the_link_cannot_be_rewritten(self):
        request = self._shared_request()
        picking = request.action_generate_picking()
        other = self._make_request(owner=self.alpha)
        with self.assertRaises(UserError):
            picking.write({"wms_outbound_request_id": other.id})

    def test_generating_twice_is_refused(self):
        request = self._shared_request()
        request.action_generate_picking()
        with self.assertRaises(UserError):
            request.action_generate_picking()

    def test_generating_without_any_accepted_line_is_refused(self):
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-U", "PB-082", "Article B 082", 3, "carton", "", "", ""]
        ]
        self._import(request, rows)
        with self.assertRaises(UserError):
            request.action_generate_picking()

    def test_cancelled_request_generates_nothing(self):
        request = self._shared_request()
        request.action_cancel()
        self.assertEqual(request.state, "cancel")
        with self.assertRaises(UserError):
            request.action_generate_picking()

    def test_refusals_name_the_state_by_its_label(self):
        """« Annulé », dans la langue de l'utilisateur, jamais le code."""
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["wms_outbound_request"], ["fr_FR"], overwrite=True
        )
        request = self._shared_request()
        request.action_cancel()
        request = request.with_context(lang="fr_FR")
        refusals = {
            request.action_propose_pallets: "son état est « Annulé »",
            request.action_generate_picking: "est déjà close (Annulé)",
        }
        for action, expected in refusals.items():
            with (
                self.subTest(action=action.__name__),
                self.assertRaises(UserError) as caught,
            ):
                action()
            self.assertIn(expected, str(caught.exception))
            self.assertNotIn("cancel", str(caught.exception))

    def test_reserved_pallet_belongs_to_the_owner(self):
        """Régression : ``stock_owner_restriction`` reste opposable.

        La réservation native, orientée par TASK-081, ne doit jamais poser la
        main sur le colis de Gamma — même s'il porte la DLC la plus courte.
        """
        request = self._shared_request()
        picking = request.action_generate_picking()
        picking.action_assign()
        packages = picking.move_ids.move_line_ids.mapped("package_id")
        self.assertNotIn(self.gamma_shared.package_id, packages)
        self.assertIn(self.alpha_shared.package_id, packages)

    def test_link_field_name_honours_the_delivery_note_contract(self):
        """Le champ porte le nom que le BL cherche — vérifié sans dépendance."""
        field = self.env["stock.picking"]._fields["wms_outbound_request_id"]
        self.assertEqual(field.type, "many2one")
        self.assertEqual(field.comodel_name, "wms.outbound.request")


@tagged("post_install", "-at_install")
class TestOutboundDeliveryNoteContract(OutboundRequestCase):
    """Contrat croisé avec ``wms_reports`` (TASK-084 en amont).

    ``post_install`` est indispensable : les tests ``at_install`` d'un module
    s'exécutent dès son chargement, donc **avant** celui de
    ``wms_reports`` — le contrôle serait toujours ignoré et le contrat
    croisé jamais vérifié.
    """

    def test_delivery_note_prints_the_client_request_reference(self):
        request = self._make_request(owner=self.alpha)
        rows = [list(HEADER)] + [
            ["REF-S", "PS-082", "Article Partagé 082", 5, "carton", "", "", ""]
        ]
        pallet = self._make_pallet(
            self.product_shared,
            30,
            owner=self.alpha,
            expiry_date=date(2027, 5, 1),
            name="BL",
        )
        self.assertTrue(pallet)
        self._import(request, rows)
        picking = request.action_generate_picking()
        if not hasattr(picking, "_wms_client_request_reference"):
            self.skipTest("wms_reports is not installed in this run")
        self.assertIn(
            "wms_outbound_request_ref",
            picking._wms_bl_client_request_field_candidates(),
        )
        self.assertEqual(picking._wms_client_request_reference(), "REF-S")

    # ------------------------------------------------------------------
    # Références client des lignes, jamais le numéro de la demande
    # ------------------------------------------------------------------
    def _client_ref_on_note(self, picking):
        """Le texte imprimé après « Référence demande client : »."""
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_delivery_note", picking.ids
        )
        match = re.search(
            r"Référence demande client :</strong>\s*<span>([^<]*)</span>",
            html.decode("utf-8"),
        )
        self.assertTrue(match, "la ligne de référence client est imprimée")
        return match.group(1).strip()

    def _picking_with_client_refs(self, refs, products=None):
        """Une sortie générée d'une demande dont les lignes portent ``refs``.

        ``products`` donne le code et la désignation de chaque ligne ; un code
        inconnu fait rejeter la ligne par l'import, comme dans la réalité.
        """
        product_extra = self._make_product("Article X 509", "PX-509")
        self._make_pallet(
            self.product_shared, 30, owner=self.alpha, expiry_date=date(2027, 5, 1)
        )
        self._make_pallet(
            product_extra, 30, owner=self.alpha, expiry_date=date(2027, 5, 1)
        )
        if products is None:
            products = [
                ("PA-082", "Article A 082"),
                ("PS-082", "Article Partagé 082"),
                ("PX-509", "Article X 509"),
            ]
        request = self._make_request(owner=self.alpha)
        rows = [list(HEADER)] + [
            [ref, code, name, 5, "carton", "", "", ""]
            for ref, (code, name) in zip(refs, products, strict=True)
        ]
        self._import(request, rows)
        self.assertEqual(len(request.line_ids), len(refs))
        picking = request.action_generate_picking()
        if not hasattr(picking, "_wms_client_request_reference"):
            self.skipTest("wms_reports is not installed in this run")
        return request, picking

    def test_delivery_note_prints_distinct_line_client_refs_in_order(self):
        request, picking = self._picking_with_client_refs(["CMD-A", "CMD-B", "CMD-A"])
        self.assertEqual(picking._wms_client_request_reference(), "CMD-A, CMD-B")
        printed = self._client_ref_on_note(picking)
        self.assertEqual(printed, "CMD-A, CMD-B")
        self.assertNotIn(request.name, printed)

    def test_delivery_note_client_ref_empty_when_lines_have_none(self):
        request, picking = self._picking_with_client_refs(["", "", ""])
        self.assertEqual(picking._wms_client_request_reference(), "")
        printed = self._client_ref_on_note(picking)
        self.assertEqual(printed, "")
        self.assertNotIn(request.name, printed)

    def test_delivery_note_skips_rejected_line_client_ref(self):
        request, picking = self._picking_with_client_refs(
            ["CMD-OK", "CMD-KO"],
            products=[("PA-082", "Article A 082"), ("PZ-513", "Inconnu 513")],
        )
        self.assertEqual(
            request.line_ids.mapped("state"), ["accepted", "rejected"]
        )
        self.assertEqual(picking._wms_client_request_reference(), "CMD-OK")
        self.assertEqual(self._client_ref_on_note(picking), "CMD-OK")

    def test_delivery_note_prints_shared_accepted_ref_once(self):
        _request, picking = self._picking_with_client_refs(
            ["CMD-S", "CMD-S"],
            products=[("PA-082", "Article A 082"), ("PS-082", "Article Partagé 082")],
        )
        self.assertEqual(self._client_ref_on_note(picking), "CMD-S")

    def test_delivery_note_skips_accepted_line_without_quantity(self):
        request, picking = self._picking_with_client_refs(
            ["CMD-A", "CMD-Z"],
            products=[("PA-082", "Article A 082"), ("PS-082", "Article Partagé 082")],
        )
        # Aucun chemin métier ne retient 0 carton sur une ligne acceptée
        # (l'import rejette, la modification urgente refuse 0) : la ligne est
        # écrite par la frontière serveur, seule autorisée à la toucher.
        line = request.line_ids.filtered(lambda rec: rec.client_ref == "CMD-Z")
        with_server_guard(line).write({"quantity": 0})
        self.assertEqual(line.state, "accepted")
        self.assertEqual(picking._wms_client_request_reference(), "CMD-A")
        self.assertEqual(self._client_ref_on_note(picking), "CMD-A")

    def test_delivery_note_client_ref_blank_without_request(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_in").id,
                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": self.stock.id,
                "owner_id": self.alpha.id,
            }
        )
        if not hasattr(picking, "_wms_client_request_reference"):
            self.skipTest("wms_reports is not installed in this run")
        self.assertFalse(picking.wms_outbound_request_id)
        self.assertEqual(picking._wms_client_request_reference(), "")
        self.assertEqual(self._client_ref_on_note(picking), "")
