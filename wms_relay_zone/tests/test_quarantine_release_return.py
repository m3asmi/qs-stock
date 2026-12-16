# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Libération et retour d'une palette en quarantaine (décision du 11 octobre
2026) : le responsable la libère vers un emplacement de stockage ou la rend à
son client par une sortie."""

from odoo.exceptions import AccessError, UserError
from odoo.tests import Form
from odoo.tests.common import new_test_user

from .test_wms_relay_zone import TestWmsRelayZoneBase


class TestQuarantineReleaseReturn(TestWmsRelayZoneBase):
    @classmethod
    def _disable_tier_validation(cls):
        """Neutraliser les paliers d'approbation des transferts, comme les
        tests de wms_pallet et wms_outbound_request : ces tests valident un
        retour, ils ne mesurent pas l'approbation. Ce module ne dépend pas de
        ``wms_picking_workflow`` : en installation isolée le modèle n'existe
        pas, d'où la garde."""
        if "tier.definition" not in cls.env:
            return
        cls.env["tier.definition"].search(
            [("model_id.model", "=", "stock.picking")]
        ).unlink()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._disable_tier_validation()
        cls.manager = new_test_user(
            cls.env,
            login="qrr_manager",
            groups="stock.group_stock_manager",
        )
        cls.stock_user = new_test_user(
            cls.env,
            login="qrr_user",
            groups="stock.group_stock_user",
        )
        cls.landing = cls.env["stock.location"].create(
            {"name": "Chambre libération", "usage": "internal", "location_id": cls.stock.id}
        )
        cls.customers = cls.env.ref("stock.stock_location_customers")

    def _quarantined_pallet(self):
        # As a reception with an owner leaves it: the quants carry the
        # pallet's owner, which the return's picking owner requires.
        package = self.env["stock.package"].create({"name": "PACK-QUARANTINE"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.quarantaine.id,
                "quantity": 10.0,
                "package_id": package.id,
                "owner_id": self.owner.id,
            }
        )
        pallet = self.env["wms.pallet"].create(self._pallet_vals(package_id=package.id))
        pallet.state = "stored"
        pallet._wms_set_quarantined()
        self.assertTrue(pallet.wms_relay_entered_at)
        return pallet, package

    def _outgoing_from_stock(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_out").id,
                "location_id": self.stock.id,
                "location_dest_id": self.customers.id,
                "partner_id": self.owner.id,
                "owner_id": self.owner.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 10.0,
                "location_id": self.stock.id,
                "location_dest_id": self.customers.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _release(self, pallet, location, user=None):
        wizard = (
            self.env["wms.quarantine.release"]
            .with_user(user or self.manager)
            .create({"pallet_id": pallet.id, "location_dest_id": location.id})
        )
        return wizard.action_release()

    # ------------------------------------------------------------------ #
    # Libération
    # ------------------------------------------------------------------ #
    def test_release_moves_the_pallet_by_an_internal_transfer(self):
        pallet, package = self._quarantined_pallet()
        self._release(pallet, self.landing)
        pallet.invalidate_recordset()

        picking = self.env["stock.picking"].search(
            [("wms_quarantine_pallet_id", "=", pallet.id)]
        )
        self.assertEqual(len(picking), 1)
        self.assertEqual(picking.picking_type_code, "internal")
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.location_id, self.quarantaine)
        self.assertEqual(picking.location_dest_id, self.landing)
        self.assertEqual(picking.move_line_ids.package_id, package)
        self.assertEqual(picking.move_line_ids.result_package_id, package)

        self.assertEqual(package.location_id, self.landing)
        self.assertEqual(pallet.location_id, self.landing)
        self.assertEqual(set(package.quant_ids.location_id.ids), {self.landing.id})
        self.assertFalse(pallet.wms_quarantined)
        self.assertFalse(pallet.wms_relay_entered_at)
        self.assertEqual(pallet.wms_relay_since, 0)
        self.assertEqual(pallet.residual_carton_qty, 10)

        body = pallet.message_ids[:1].body
        self.assertIn(self.manager.name, body)
        self.assertIn(self.landing.display_name, body)
        self.assertIn(picking.name, body)

        # Servable again: an ordinary outgoing flow reserves it from stock.
        out = self._outgoing_from_stock()
        self.assertEqual(out.move_ids.state, "assigned")
        self.assertEqual(out.move_ids.move_line_ids.package_id, package)

    def test_release_takes_only_this_pallet_from_the_zone(self):
        pallet, package = self._quarantined_pallet()
        other, other_package = self._quarantined_pallet()
        self._release(pallet, self.landing)
        self.assertEqual(package.location_id, self.landing)
        self.assertEqual(other_package.location_id, self.quarantaine)
        self.assertTrue(other.wms_quarantined)

    def test_release_refusals(self):
        pallet, package = self._quarantined_pallet()
        with self.assertRaises(UserError):
            self._release(pallet, self.transfert)
        relay_child = self.env["stock.location"].create(
            {"name": "Sous-relais", "usage": "internal", "location_id": self.reception.id}
        )
        with self.assertRaises(UserError):
            self._release(pallet, relay_child)
        with self.assertRaises(UserError):
            self._release(pallet, self.customers)
        with self.assertRaises(UserError):
            pallet.with_user(self.manager)._wms_release_quarantine(
                self.env["stock.location"]
            )
        self.assertTrue(pallet.wms_quarantined)
        self.assertEqual(package.location_id, self.quarantaine)

        free, _free_package = self._place_pallet(self.quarantaine)
        free.state = "stored"
        with self.assertRaises(UserError):
            self._release(free, self.landing)
        self.assertFalse(
            self.env["stock.picking"].search(
                [("wms_quarantine_pallet_id", "in", (pallet | free).ids)]
            )
        )

    # ------------------------------------------------------------------ #
    # Droits
    # ------------------------------------------------------------------ #
    def test_stock_user_can_neither_release_nor_return(self):
        pallet, package = self._quarantined_pallet()
        as_user = pallet.with_user(self.stock_user)
        with self.assertRaises(AccessError):
            as_user._wms_release_quarantine(self.landing)
        with self.assertRaises(AccessError):
            as_user.wms_action_return_quarantine()
        with self.assertRaises(AccessError):
            as_user.wms_action_open_quarantine_release()
        with self.assertRaises(AccessError):
            self._release(pallet, self.landing, user=self.stock_user)
        self.assertTrue(pallet.wms_quarantined)
        self.assertEqual(package.location_id, self.quarantaine)
        self.assertFalse(
            self.env["stock.picking"].search(
                [("wms_quarantine_pallet_id", "=", pallet.id)]
            )
        )

    def _releaser(self):
        """Profil qualité : la libération de quarantaine, sans aucun droit
        de stock (décision du 15 octobre 2026)."""
        releaser = new_test_user(
            self.env,
            login="qrr_releaser",
            groups="base.group_user,wms_relay_zone.group_quarantine_release",
        )
        self.assertFalse(releaser.has_group("stock.group_stock_user"))
        return releaser

    def test_stock_manager_holds_the_release_group(self):
        self.assertTrue(self.manager.has_group("wms_relay_zone.group_quarantine_release"))
        self.assertFalse(
            self.stock_user.has_group("wms_relay_zone.group_quarantine_release")
        )

    def test_releaser_without_stock_rights_releases_the_pallet(self):
        releaser = self._releaser()
        pallet, package = self._quarantined_pallet()
        as_releaser = pallet.with_user(releaser)
        # The pallet form opens for them, with its release button.
        form = Form(as_releaser)
        self.assertTrue(form.wms_quarantined)
        action = as_releaser.wms_action_open_quarantine_release()
        self.assertEqual(action["res_model"], "wms.quarantine.release")

        action = self._release(pallet, self.landing, user=releaser)
        # They cannot read transfers: the wizard closes on the pallet.
        self.assertEqual(action, {"type": "ir.actions.act_window_close"})
        pallet.invalidate_recordset()
        picking = self.env["stock.picking"].search(
            [("wms_quarantine_pallet_id", "=", pallet.id)]
        )
        self.assertEqual(len(picking), 1)
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.location_id, self.quarantaine)
        self.assertEqual(picking.location_dest_id, self.landing)
        self.assertEqual(picking.owner_id, self.owner)
        self.assertEqual(picking.move_line_ids.package_id, package)
        self.assertEqual(picking.move_line_ids.result_package_id, package)
        self.assertEqual(package.location_id, self.landing)
        self.assertFalse(pallet.wms_quarantined)
        message = pallet.message_ids[:1]
        self.assertIn(releaser.name, message.body)
        self.assertEqual(message.author_id, releaser.partner_id)

    def test_releaser_without_stock_rights_returns_the_pallet(self):
        releaser = self._releaser()
        pallet, package = self._quarantined_pallet()
        action = pallet.with_user(releaser).wms_action_return_quarantine()
        self.assertEqual(action, {"type": "ir.actions.act_window_close"})
        picking = self.env["stock.picking"].search(
            [("wms_quarantine_pallet_id", "=", pallet.id)]
        )
        self.assertEqual(len(picking), 1)
        self.assertEqual(picking.picking_type_code, "outgoing")
        self.assertEqual(picking.state, "assigned")
        self.assertEqual(picking.partner_id, self.owner)
        self.assertEqual(picking.owner_id, self.owner)
        self.assertEqual(picking.move_line_ids.package_id, package)
        self.assertEqual(pallet.message_ids[:1].author_id, releaser.partner_id)

    def test_releaser_opens_a_pallet_with_lot_lines(self):
        releaser = self._releaser()
        pallet, _package = self._quarantined_pallet()
        self.env["wms.pallet.lot"].create(
            {"pallet_id": pallet.id, "carton_qty": pallet.carton_qty}
        )
        form = Form(pallet.with_user(releaser))
        self.assertEqual(len(form.lot_line_ids), 1)

    def test_releaser_cannot_act_on_another_company_pallet(self):
        releaser = self._releaser()
        other_company = self.env["res.company"].create({"name": "QRR Other"})
        pallet = self.env["wms.pallet"].create(
            self._pallet_vals(company_id=other_company.id)
        )
        with self.assertRaises(AccessError):
            pallet.with_user(releaser).wms_action_return_quarantine()
        with self.assertRaises(AccessError):
            pallet.with_user(releaser)._wms_release_quarantine(self.landing)
        self.assertFalse(
            self.env["stock.picking"].search(
                [("wms_quarantine_pallet_id", "=", pallet.id)]
            )
        )

    # ------------------------------------------------------------------ #
    # Retour au client
    # ------------------------------------------------------------------ #
    def test_return_creates_one_outgoing_picking_reserved_on_the_pallet(self):
        pallet, package = self._quarantined_pallet()
        other, other_package = self._quarantined_pallet()
        pallet.with_user(self.manager).wms_action_return_quarantine()

        picking = self.env["stock.picking"].search(
            [("wms_quarantine_pallet_id", "=", pallet.id)]
        )
        self.assertEqual(len(picking), 1)
        self.assertEqual(picking.picking_type_code, "outgoing")
        self.assertEqual(picking.location_id, self.quarantaine)
        self.assertEqual(picking.location_dest_id, self.owner.property_stock_customer)
        self.assertEqual(picking.partner_id, self.owner)
        self.assertEqual(picking.owner_id, self.owner)
        self.assertEqual(picking.state, "assigned")
        self.assertEqual(picking.move_line_ids.package_id, package)
        self.assertEqual(sum(picking.move_line_ids.mapped("quantity")), 10.0)
        self.assertTrue(pallet.wms_quarantined, "Quarantined until it has left")
        self.assertIn(picking.name, pallet.message_ids[:1].body)

        picking.move_line_ids.picked = True
        self._mark_scanned(picking)
        before = pallet.message_ids
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        pallet.invalidate_recordset()
        self.assertFalse(
            package.quant_ids.filtered(
                lambda quant: quant.location_id.usage == "internal" and quant.quantity
            )
        )
        self.assertEqual(pallet.residual_carton_qty, 0)
        self.assertFalse(
            pallet.wms_quarantined, "Nothing of it is left in the zone: no longer quarantined"
        )
        self.assertEqual(
            len(self._left_quarantine_messages(pallet, before, picking)),
            1,
            "The validation itself posts the clearance, naming the return",
        )
        self.assertEqual(other_package.location_id, self.quarantaine)
        self.assertTrue(other.wms_quarantined)

    def test_second_return_while_one_is_open_is_refused(self):
        pallet, package = self._quarantined_pallet()
        pallet.with_user(self.manager).wms_action_return_quarantine()
        with self.assertRaises(UserError):
            pallet.with_user(self.manager).wms_action_return_quarantine()
        # A release would take the pallet the open return holds.
        with self.assertRaises(UserError):
            self._release(pallet, self.landing)
        self.assertEqual(
            self.env["stock.picking"].search_count(
                [("wms_quarantine_pallet_id", "=", pallet.id)]
            ),
            1,
        )
        self.assertEqual(package.location_id, self.quarantaine)

    def test_return_of_a_pallet_not_in_quarantine_is_refused(self):
        pallet, _package = self._place_pallet(self.quarantaine)
        pallet.state = "stored"
        with self.assertRaises(UserError):
            pallet.with_user(self.manager).wms_action_return_quarantine()

    # ------------------------------------------------------------------ #
    # Le retour reste lié à sa palette
    # ------------------------------------------------------------------ #
    def _mark_scanned(self, picking):
        if "barcode_scanned" in self.env["stock.move.line"]._fields:
            # Si `wms_scan_enforce` est installé (avec sa dépendance
            # `stock_barcodes`), le type de sortie est armé : un scan réel,
            # comme les tests de wms_3pl_billing. Ce module ne dépend pas de
            # `wms_scan_enforce` : le champ peut être absent.
            picking.move_line_ids.write(
                {"barcode_scanned": True, "barcode_scan_state": "done"}
            )

    def _return(self, pallet):
        action = pallet.with_user(self.manager).wms_action_return_quarantine()
        return self.env["stock.picking"].browse(action["res_id"])

    def _left_quarantine_messages(self, pallet, before, picking):
        """Messages posted on the pallet since ``before`` that clear its mark
        and name ``picking``."""
        return (pallet.message_ids - before).filtered(
            lambda message: "Left quarantine" in (message.body or "")
            and picking.name in message.body
        )

    def _ordinary_exit(self, **picking_vals):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_internal").id,
                "location_id": self.quarantaine.id,
                "location_dest_id": self.landing.id,
                **picking_vals,
            }
        )
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 10.0,
                "location_id": self.quarantaine.id,
                "location_dest_id": self.landing.id,
            }
        )
        picking.action_confirm()
        return picking, move

    def _line_vals(self, move, package, picking):
        return {
            "move_id": move.id,
            "picking_id": picking.id,
            "product_id": self.product.id,
            "uom_id": self.product.uom_id.id,
            "location_id": self.quarantaine.id,
            "location_dest_id": self.landing.id,
            "package_id": package.id,
            "owner_id": self.owner.id,
            "quantity": 10.0,
        }

    def test_an_ordinary_move_cannot_borrow_the_return_transfer(self):
        """La ligne d'un mouvement ordinaire posée sur le transfert du retour
        n'ouvre pas la sortie : le transfert du mouvement compte aussi."""
        pallet, package = self._quarantined_pallet()
        returned = self._return(pallet)
        returned.action_cancel()
        _picking, move = self._ordinary_exit()
        with self.assertRaisesRegex(UserError, pallet.name):
            self.env["stock.move.line"].create(
                self._line_vals(move, package, returned)
            )
        self.assertEqual(package.location_id, self.quarantaine)

    def test_a_forged_backorder_of_a_return_cannot_take_the_pallet(self):
        """Un transfert ordinaire qui se dit reliquat d'un retour n'en reçoit
        pas le lien : seul le serveur le pose sur un vrai reliquat."""
        pallet, package = self._quarantined_pallet()
        returned = self._return(pallet)
        returned.do_unreserve()
        picking, move = self._ordinary_exit(backorder_id=returned.id)
        self.assertFalse(picking.wms_quarantine_pallet_id)
        with self.assertRaisesRegex(UserError, pallet.name):
            self.env["stock.move.line"].create(
                self._line_vals(move, package, picking)
            )
        self.assertEqual(package.location_id, self.quarantaine)

    def _done_ordinary_exit_of(self, package, quantity):
        """Sortie ordinaire faite depuis la zone, avant toute quarantaine."""
        picking, move = self._ordinary_exit()
        move.product_uom_qty = quantity
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, package)
        picking.move_line_ids.quantity = quantity
        picking.move_line_ids.picked = True
        picking.move_ids._action_done()
        self.assertEqual(move.state, "done")
        return move

    def test_a_line_added_to_a_done_transfer_cannot_take_the_pallet(self):
        """Une ligne créée sur un mouvement fait déplace le stock aussitôt :
        elle est vérifiée comme une autre."""
        plain = self.env["stock.package"].create({"name": "PACK-PLAIN"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.quarantaine.id,
                "quantity": 10.0,
                "package_id": plain.id,
                "owner_id": self.owner.id,
            }
        )
        move = self._done_ordinary_exit_of(plain, 10.0)
        pallet, package = self._quarantined_pallet()
        with self.assertRaisesRegex(UserError, pallet.name):
            self.env["stock.move.line"].create(
                self._line_vals(move, package, move.picking_id)
            )
        self.assertEqual(package.location_id, self.quarantaine)

    def test_a_done_exit_cannot_grow_once_the_pallet_is_quarantined(self):
        """Une sortie faite avant la quarantaine ne prend pas davantage de la
        palette une fois celle-ci en quarantaine."""
        pallet, package = self._quarantined_pallet()
        pallet._wms_set_quarantined(False)
        move = self._done_ordinary_exit_of(package, 4.0)
        pallet._wms_set_quarantined()
        with self.assertRaisesRegex(UserError, pallet.name):
            move.move_line_ids.quantity = 6.0
        self.assertEqual(package.quant_ids.quantity, 6.0)

    def test_a_done_exit_cannot_switch_to_another_lot_of_the_pallet(self):
        """Changer le lot d'une sortie faite rejoue le mouvement : il ne prend
        pas un lot de la palette une fois celle-ci en quarantaine."""
        self.product.tracking = "lot"
        lot_a, lot_b = self.env["stock.lot"].create(
            [
                {"name": "LOT-QA", "product_id": self.product.id},
                {"name": "LOT-QB", "product_id": self.product.id},
            ]
        )
        pallet, package = self._quarantined_pallet()
        pallet._wms_set_quarantined(False)
        package.quant_ids.lot_id = lot_a
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.quarantaine.id,
                "quantity": 10.0,
                "package_id": package.id,
                "owner_id": self.owner.id,
                "lot_id": lot_b.id,
            }
        )
        picking, move = self._ordinary_exit()
        move.product_uom_qty = 4.0
        self.env["stock.move.line"].create(
            dict(self._line_vals(move, package, picking), quantity=4.0, lot_id=lot_a.id)
        )
        move.picked = True
        move._action_done()
        pallet._wms_set_quarantined()
        with self.assertRaisesRegex(UserError, pallet.name):
            move.move_line_ids.lot_id = lot_b
        self.assertEqual(
            package.quant_ids.filtered(lambda q: q.lot_id == lot_b).quantity, 10.0
        )

    def test_the_owner_of_a_return_cannot_be_changed(self):
        pallet, _package = self._quarantined_pallet()
        picking = self._return(pallet)
        other = self.env["res.partner"].create({"name": "Autre client QRR"})
        with self.assertRaisesRegex(UserError, pallet.name):
            picking.owner_id = other
        self.assertEqual(picking.owner_id, pallet.owner_id)
        # Réécrire le même propriétaire reste permis.
        picking.owner_id = pallet.owner_id

    def test_reassigning_a_return_reserves_only_its_pallet(self):
        # Two pallets of the same owner and product in the zone: whatever the
        # removal order, a plain reservation of one of the two returns would
        # take the other pallet. Each return is reassigned alone.
        first, first_package = self._quarantined_pallet()
        second, second_package = self._quarantined_pallet()
        returns = self._return(first) | self._return(second)
        returns.do_unreserve()
        for picking, package, other_package in (
            (returns[0], first_package, second_package),
            (returns[1], second_package, first_package),
        ):
            picking.action_assign()
            self.assertEqual(picking.move_line_ids.package_id, package)
            self.assertEqual(sum(picking.move_line_ids.mapped("quantity")), 10.0)
            self.assertFalse(other_package.quant_ids.filtered("reserved_quantity"))
            picking.do_unreserve()

    def test_a_return_cannot_ship_another_pallet(self):
        pallet, _package = self._quarantined_pallet()
        other, other_package = self._quarantined_pallet()
        picking = self._return(pallet)
        # Another quarantined pallet has its own exit: refused on the line.
        with self.assertRaisesRegex(UserError, other.name):
            picking.move_line_ids.write(
                {"package_id": other_package.id, "result_package_id": other_package.id}
            )
        # A pallet that is not in quarantine: refused at validation.
        _free, other_package = self._place_pallet(self.quarantaine)
        picking.move_line_ids.write(
            {"package_id": other_package.id, "result_package_id": other_package.id}
        )
        picking.move_line_ids.picked = True
        self._mark_scanned(picking)
        with self.assertRaisesRegex(UserError, pallet.name):
            picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(other_package.location_id, self.quarantaine)

    def test_the_pallet_link_is_set_by_the_server_only(self):
        pallet, _package = self._quarantined_pallet()
        picking = self._return(pallet)
        for user in (self.stock_user, self.manager):
            with self.assertRaises(AccessError):
                picking.with_user(user).write({"wms_quarantine_pallet_id": False})
            with self.assertRaises(AccessError):
                self.env["stock.picking"].with_user(user).create(
                    {
                        "picking_type_id": self.env.ref("stock.picking_type_internal").id,
                        "location_id": self.quarantaine.id,
                        "location_dest_id": self.landing.id,
                        "wms_quarantine_pallet_id": pallet.id,
                    }
                )
        self.assertEqual(picking.wms_quarantine_pallet_id, pallet)

    def test_a_return_cannot_be_redirected_to_another_client(self):
        pallet, _package = self._quarantined_pallet()
        picking = self._return(pallet)
        with self.assertRaisesRegex(UserError, pallet.name):
            picking.with_user(self.manager).write({"partner_id": self.other_owner.id})
        self.assertEqual(picking.partner_id, self.owner)
        # A contact of the owner stays the owner's client.
        contact = self.env["res.partner"].create(
            {"name": "Quai Alpha", "parent_id": self.owner.id}
        )
        picking.with_user(self.manager).write({"partner_id": contact.id})
        self.assertEqual(picking.partner_id, contact)
        self.assertTrue(picking._wms_is_legitimate_server_origin())

    def test_the_exemption_holds_only_for_the_owner(self):
        pallet, _package = self._quarantined_pallet()
        picking = self._return(pallet)
        self.assertTrue(picking._wms_is_legitimate_server_origin())
        # A path that skips the ORM write guard: the exemption itself refuses.
        self.env.cr.execute(
            "UPDATE stock_picking SET partner_id = %s WHERE id = %s",
            (self.other_owner.id, picking.id),
        )
        picking.invalidate_recordset(["partner_id"])
        self.assertFalse(picking._wms_is_legitimate_server_origin())

    def test_release_carries_the_pallet_owner(self):
        pallet, package = self._quarantined_pallet()
        int_type = self.quarantaine.warehouse_id.int_type_id
        if "owner_restriction" in int_type._fields:
            # OCA stock_owner_restriction: only the picking's partner's stock.
            int_type.owner_restriction = "picking_partner"
        self._release(pallet, self.landing)
        picking = self.env["stock.picking"].search(
            [("wms_quarantine_pallet_id", "=", pallet.id)]
        )
        self.assertEqual(picking.owner_id, self.owner)
        self.assertEqual(picking.partner_id, self.owner)
        self.assertEqual(package.location_id, self.landing)

    def test_the_pallet_link_cannot_come_from_a_default(self):
        pallet, _package = self._quarantined_pallet()
        with self.assertRaises(AccessError):
            self.env["stock.picking"].with_user(self.manager).with_context(
                default_wms_quarantine_pallet_id=pallet.id
            ).create(
                {
                    "picking_type_id": self.env.ref("stock.picking_type_internal").id,
                    "location_id": self.quarantaine.id,
                    "location_dest_id": self.landing.id,
                }
            )

    def test_release_refused_when_putaway_sends_it_to_a_relay_zone(self):
        pallet, package = self._quarantined_pallet()
        relay_below = self.env["stock.location"].create(
            {
                "name": "Relais sous la chambre",
                "usage": "internal",
                "location_id": self.landing.id,
                "wms_is_relay_zone": True,
                "wms_relay_kind": "transfert",
            }
        )
        self.env["stock.putaway.rule"].create(
            {
                "product_id": self.product.id,
                "location_in_id": self.landing.id,
                "location_out_id": relay_below.id,
            }
        )
        with self.assertRaisesRegex(UserError, relay_below.name):
            self._release(pallet, self.landing)
        self.assertTrue(pallet.wms_quarantined)
        self.assertEqual(package.location_id, self.quarantaine)

    def test_release_message_names_the_actual_destination(self):
        pallet, package = self._quarantined_pallet()
        shelf = self.env["stock.location"].create(
            {"name": "Étagère libérée", "usage": "internal", "location_id": self.landing.id}
        )
        self.env["stock.putaway.rule"].create(
            {
                "product_id": self.product.id,
                "location_in_id": self.landing.id,
                "location_out_id": shelf.id,
            }
        )
        self._release(pallet, self.landing)
        self.assertEqual(package.location_id, shelf)
        self.assertIn(shelf.display_name, pallet.message_ids[:1].body)

    def _ship_part(self, picking, quantity):
        picking.move_line_ids.write(
            {"quantity": quantity, "result_package_id": False, "picked": True}
        )
        self._mark_scanned(picking)
        picking.with_user(self.manager).with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        return backorder

    def test_a_partial_return_keeps_its_pallet_on_the_backorder(self):
        pallet, package = self._quarantined_pallet()
        picking = self._return(pallet)
        before = pallet.message_ids
        backorder = self._ship_part(picking, 4.0)
        self.assertEqual(backorder.wms_quarantine_pallet_id, pallet)
        self.assertNotIn(backorder.state, ("done", "cancel"))
        self.assertTrue(pallet.wms_quarantined, "Part of it is still in the zone")
        self.assertFalse(self._left_quarantine_messages(pallet, before, picking))
        # The backorder is the open return: no second one, no release.
        with self.assertRaises(UserError):
            pallet.with_user(self.manager).wms_action_return_quarantine()
        with self.assertRaises(UserError):
            self._release(pallet, self.landing)
        backorder.do_unreserve()
        backorder.action_assign()
        self.assertEqual(backorder.move_line_ids.package_id, package)
        # The backorder ships the rest out of the zone: it is the return.
        backorder.move_line_ids.picked = True
        self._mark_scanned(backorder)
        before = pallet.message_ids
        backorder.with_user(self.manager).with_context(
            skip_backorder=True
        ).button_validate()
        self.assertEqual(backorder.state, "done")
        self.assertFalse(
            package.quant_ids.filtered(
                lambda quant: quant.location_id == self.quarantaine and quant.quantity
            )
        )
        self.assertFalse(pallet.wms_quarantined, "The backorder took the rest out")
        self.assertEqual(len(self._left_quarantine_messages(pallet, before, backorder)), 1)

    def test_a_return_done_without_its_rest_keeps_the_mark(self):
        """Rule of 1 November 2026: the mark stays while part of the pallet is
        still in the zone, even when the return is closed without backorder."""
        pallet, package = self._quarantined_pallet()
        picking = self._return(pallet)
        picking.move_line_ids.write(
            {"quantity": 4.0, "result_package_id": False, "picked": True}
        )
        self._mark_scanned(picking)
        picking.with_user(self.manager).with_context(
            skip_backorder=True, picking_ids_not_to_backorder=picking.ids
        ).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.backorder_ids)
        self.assertTrue(
            package.quant_ids.filtered(
                lambda quant: quant.location_id == self.quarantaine and quant.quantity
            )
        )
        self.assertTrue(pallet.wms_quarantined)

    def test_a_partial_return_passes_the_outbound_origin_rule(self):
        """With wms_outbound_request installed, the return and its backorder
        are legitimate deliveries: no client request, a server origin."""
        if "wms_direct_delivery_reason" not in self.env["stock.picking"]._fields:
            self.skipTest("wms_outbound_request is not installed")
        pallet, _package = self._quarantined_pallet()
        picking = self._return(pallet)
        backorder = self._ship_part(picking, 4.0)
        self.assertEqual(backorder.wms_quarantine_pallet_id, pallet)
