# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Un bon de sortie ne naît que d'une demande de sortie.

Une sortie hors demande est une prestation non facturée, ou facturée sans
pièce opposable. Seuls un retour, un reliquat, ou une dérogation motivée par
un coordinateur ou un responsable logistique y échappent.
"""

from datetime import date
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import new_test_user, tagged

from ..models.security import with_server_guard
from .common import HEADER, OutboundRequestCase


@tagged("post_install", "-at_install")
class TestDirectDeliveryLock(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.operator = new_test_user(
            cls.env,
            login="cariste_lock",
            groups="stock.group_stock_user,wms_security.group_cariste",
        )
        cls.coordinator = new_test_user(
            cls.env,
            login="coordinateur_lock",
            groups="stock.group_stock_user,"
            "wms_security.group_coordinateur_logistique",
        )
        cls.internal_type = cls.env.ref("stock.picking_type_internal")

    def _vals(self, **extra):
        vals = {
            "picking_type_id": self.picking_type_out.id,
            "partner_id": self.alpha.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
        }
        vals.update(extra)
        return vals

    def _create_as(self, user, **extra):
        return self.env["stock.picking"].with_user(user).create(self._vals(**extra))

    def test_operator_cannot_create_a_delivery_directly(self):
        with self.assertRaisesRegex(ValidationError, "client request"):
            self._create_as(self.operator)

    def test_a_server_origin_opens_the_lock(self):
        """Le crochet de ``wms_pallet`` : une sortie que le serveur crée pour
        sa propre raison (retour d'une palette en quarantaine) passe, et son
        reliquat aussi ; toute autre reste refusée."""
        picking_class = type(self.env["stock.picking"])
        with patch.object(
            picking_class,
            "_wms_is_legitimate_server_origin",
            lambda picking: picking.origin == "SERVER-ORIGIN",
        ):
            picking = self._create_as(self.operator, origin="SERVER-ORIGIN")
            backorder = picking.with_user(self.operator)._create_backorder_picking()
            self.assertEqual(backorder.backorder_id, picking)
            with self.assertRaisesRegex(ValidationError, "client request"):
                self._create_as(self.operator, origin="ANYTHING")

    def test_operator_cannot_set_the_derogation_reason(self):
        with self.assertRaises(AccessError):
            self._create_as(self.operator, wms_direct_delivery_reason="Urgence")

    def test_direction_generale_sets_the_reason(self):
        """Écart E1 du 2026-10-03 : la Direction générale (niveau Responsable
        logistique, sans le groupe Coordinateur coché) lit et pose le motif."""
        direction = new_test_user(
            self.env,
            login="direction_lock",
            groups="base.group_user,wms_security.group_responsable_logistique,"
            "account.group_account_manager",
        )
        picking = self._create_as(
            direction, wms_direct_delivery_reason="Décision de la direction"
        )
        self.assertEqual(
            picking.with_user(direction).wms_direct_delivery_reason,
            "Décision de la direction",
        )

    def test_coordinator_needs_a_reason(self):
        with self.assertRaises(ValidationError):
            self._create_as(self.coordinator)
        picking = self._create_as(
            self.coordinator, wms_direct_delivery_reason="Camion client déjà à quai"
        )
        self.assertEqual(
            picking.sudo().wms_direct_delivery_reason, "Camion client déjà à quai"
        )

    def test_the_reason_cannot_be_erased_afterwards(self):
        picking = self._create_as(
            self.coordinator, wms_direct_delivery_reason="Camion client déjà à quai"
        )
        with self.assertRaises(ValidationError):
            picking.with_user(self.coordinator).write(
                {"wms_direct_delivery_reason": False}
            )

    def _receipt(self, done):
        vals = {
            "picking_type_id": self.env.ref("stock.picking_type_in").id,
            "partner_id": self.alpha.id,
        }
        # wms_reception_valuation, présent dans la suite complète, exige une
        # valeur déclarée sur toute réception sortie du brouillon.
        if "wms_valeur_declaree" in self.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 1000.0
        receipt = self.env["stock.picking"].create(vals)
        if done:
            # Seul l'état compte ici : une réception validée, que le
            # retour renvoie au client.
            receipt.state = "done"
        return receipt

    def _generated_delivery(self, user):
        request = self._make_request()
        self._import(
            request,
            [
                list(HEADER),
                ["REF-1", "PA-082", "Article A 082", 5, "carton", "", "", ""],
            ],
        )
        return request, request.with_user(user).action_generate_picking()

    def test_the_request_link_cannot_be_forged(self):
        """Posé à la main, le lien vaudrait dérogation sans motif ni trace."""
        request = self._make_request()
        with self.assertRaisesRegex(UserError, "never by hand"):
            self._create_as(self.operator, wms_outbound_request_id=request.id)
        legacy = self.env["stock.picking"].create(self._vals())
        with self.assertRaisesRegex(UserError, "never by hand"):
            legacy.with_user(self.operator).write(
                {"wms_outbound_request_id": request.id}
            )

    def _validated_receipt(self):
        """Une réception réellement validée, que l'assistant peut retourner."""
        receipt = self._receipt(done=False)
        self.env["stock.move"].create(
            {
                "picking_id": receipt.id,
                "product_id": self.product_a.id,
                "uom_id": self.product_a.uom_id.id,
                "product_uom_qty": 2.0,
                "location_id": receipt.location_id.id,
                "location_dest_id": receipt.location_dest_id.id,
            }
        )
        receipt.action_confirm()
        receipt.move_ids.quantity = 2.0
        receipt.move_ids.picked = True
        receipt.move_line_ids.owner_id = self.alpha
        # La validation native du stock, sans les gardes de réception
        # (fiche de contrôle, paliers) : ce test porte sur le retour.
        receipt._action_done()
        self.assertEqual(receipt.state, "done")
        return receipt

    def test_backorders_and_returns_made_by_odoo_pass(self):
        __, linked = self._generated_delivery(self.operator)
        backorder = linked.with_user(self.operator)._create_backorder_picking()
        self.assertEqual(backorder.backorder_id, linked)
        # Le reliquat d'un reliquat reste rattaché à la sortie d'origine.
        backorder.with_user(self.operator)._create_backorder_picking()

        receipt = self._validated_receipt()
        # Odoo 20 retire l'assistant de retour : le bouton « Retour » du
        # transfert crée directement le retour.
        action = receipt.with_user(self.operator).action_return()
        returned = self.env["stock.picking"].browse(action["res_id"])
        self.assertEqual(returned.return_id, receipt)

    def test_origin_links_cannot_be_set_by_hand(self):
        """Posés à la main, ``backorder_id`` et ``return_id`` ne prouvent
        rien — même pointés vers une origine légitime."""
        __, linked = self._generated_delivery(self.operator)
        with self.assertRaisesRegex(UserError, "never by hand"):
            self._create_as(self.operator, backorder_id=linked.id)
        with self.assertRaisesRegex(UserError, "never by hand"):
            self._create_as(self.operator, return_id=self._receipt(done=True).id)
        legacy = self.env["stock.picking"].create(self._vals())
        with self.assertRaisesRegex(UserError, "never by hand"):
            legacy.with_user(self.operator).write({"backorder_id": linked.id})

    def test_context_defaults_never_set_an_origin_link(self):
        """Odoo remplit les champs absents depuis les clés ``default_`` du
        contexte : un lien d'origine venu par là n'ouvre pas la règle, la
        sortie est refusée comme sans la clé."""
        request, linked = self._generated_delivery(self.operator)
        for key, value in (
            ("default_wms_outbound_request_id", request.id),
            ("default_backorder_id", linked.id),
            ("default_return_id", self._receipt(done=True).id),
        ):
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValidationError, "client request"),
            ):
                self.env["stock.picking"].with_user(self.operator).with_context(
                    **{key: value}
                ).create(self._vals())

    def test_personal_defaults_never_set_an_origin_link(self):
        """Une valeur par défaut personnelle (``ir.default``) n'ouvre pas
        davantage la règle : la sortie est refusée comme sans elle."""
        request, linked = self._generated_delivery(self.operator)
        defaults = self.env["ir.default"].with_user(self.operator)
        for name, value in (
            ("wms_outbound_request_id", request.id),
            ("backorder_id", linked.id),
            ("return_id", self._receipt(done=True).id),
        ):
            with self.subTest(field=name):
                defaults.set("stock.picking", name, value, user_id=True)
                with self.assertRaisesRegex(ValidationError, "client request"):
                    self._create_as(self.operator)
                defaults.set("stock.picking", name, False, user_id=True)

    def test_context_defaults_never_set_a_request_server_field(self):
        """Ni l'état ni le bon d'une demande ne viennent d'une clé
        ``default_`` du contexte : elle naît en brouillon, sans bon."""
        legacy = self.env["stock.picking"].create(self._vals())
        request = (
            self.env["wms.outbound.request"]
            .with_user(self.operator)
            .with_context(default_state="done", default_picking_id=legacy.id)
            .create({"owner_id": self.alpha.id, "requested_date": date(2026, 9, 7)})
        )
        self.assertEqual(request.state, "draft")
        self.assertFalse(request.picking_id)

    def test_personal_defaults_never_set_a_request_server_field(self):
        """Une valeur par défaut personnelle (``ir.default``), que tout
        utilisateur interne pose pour lui-même, ne pose pas davantage l'état
        ni le bon d'une demande : elle naît en brouillon, sans bon."""
        legacy = self.env["stock.picking"].create(self._vals())
        defaults = self.env["ir.default"].with_user(self.operator)
        defaults.set("wms.outbound.request", "state", "done", user_id=True)
        defaults.set("wms.outbound.request", "picking_id", legacy.id, user_id=True)
        request = (
            self.env["wms.outbound.request"]
            .with_user(self.operator)
            .create({"owner_id": self.alpha.id, "requested_date": date(2026, 9, 7)})
        )
        self.assertEqual(request.state, "draft")
        self.assertFalse(request.picking_id)

    def test_an_illegitimate_parent_does_not_open_the_lock(self):
        """Même posé par le serveur, le lien ne vaut que ce que vaut le
        transfert désigné."""
        internal = self.env["stock.picking"].create(
            {
                "picking_type_id": self.internal_type.id,
                "location_id": self.stock.id,
                "location_dest_id": self.shelf.id,
            }
        )
        # Une sortie antérieure à la règle, sans demande ni motif.
        legacy = self.env["stock.picking"].create(self._vals())
        guarded = with_server_guard(self.env["stock.picking"].with_user(self.operator))
        for parent in (internal, legacy):
            with self.assertRaisesRegex(ValidationError, "client request"):
                guarded.create(self._vals(backorder_id=parent.id))
        for returned in (self._receipt(done=False), legacy):
            with self.assertRaisesRegex(ValidationError, "client request"):
                guarded.create(self._vals(return_id=returned.id))

    def test_turning_an_internal_transfer_into_a_delivery_is_refused(self):
        internal = self.env["stock.picking"].with_user(self.operator).create(
            {
                "picking_type_id": self.internal_type.id,
                "location_id": self.stock.id,
                "location_dest_id": self.shelf.id,
            }
        )
        with self.assertRaisesRegex(ValidationError, "client request"):
            internal.with_user(self.operator).write(
                {"picking_type_id": self.picking_type_out.id}
            )

    def test_a_request_still_generates_its_delivery_for_an_operator(self):
        """Le parcours nominal reste ouvert au magasinier, sans dérogation."""
        request, picking = self._generated_delivery(self.operator)
        self.assertEqual(picking.wms_outbound_request_id, request)

    def test_the_backorder_of_a_generated_delivery_keeps_its_request(self):
        """Le reliquat natif reprend le lien sous le jeton serveur."""
        request, picking = self._generated_delivery(self.operator)
        backorder = picking.with_user(self.operator)._create_backorder_picking()
        self.assertEqual(backorder.wms_outbound_request_id, request)

    def test_derogations_are_findable(self):
        picking = self._create_as(
            self.coordinator, wms_direct_delivery_reason="Camion client déjà à quai"
        )
        found = self.env["stock.picking"].search(
            [("wms_direct_delivery_reason", "!=", False)]
        )
        self.assertIn(picking, found)
