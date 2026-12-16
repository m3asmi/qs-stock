# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
# pylint: disable=too-many-lines

"""Verify Lot to complete / Expiry date to complete on Pallet reference data."""

import warnings
from datetime import date

from lxml import etree
from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import mute_logger
from odoo.tools.safe_eval import safe_eval

from odoo.addons.wms_reception_listing.models.security import (
    SERVER_GUARD as LISTING_SERVER_GUARD,
    SERVER_GUARD_CONTEXT_KEY as LISTING_SERVER_GUARD_CONTEXT_KEY,
)


@tagged("post_install", "-at_install")
class TestReceptionControl(TransactionCase):
    """FLOW-038..042 and INV-057..062 for the physical control sheet."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env.ref("stock.warehouse0")
        cls.in_type = cls.warehouse.in_type_id
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "Control Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Control Category", "code": "CONTROL_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Control Product",
                "default_code": "CONTROL-001",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref(
            "wms_pallet.pallet_dimension_euro", raise_if_not_found=False
        ) or cls.env["wms.pallet.dimension"].search([], limit=1)
        # The warehouse's own quarantine zones are the operator's data (a
        # client layer delivers one under WH/Stock): archived here, so that a
        # test decides whether the warehouse has one (``_quarantine_zone``).
        cls.env["stock.location"].search(
            [
                ("warehouse_id", "=", cls.warehouse.id),
                ("wms_is_relay_zone", "=", True),
                ("wms_relay_kind", "=", "quarantaine"),
            ]
        ).active = False

    def _make_picking(self, demand=10.0, declared_value=500.0):
        vals = {
            "picking_type_id": self.in_type.id,
            "location_id": self.supplier.id,
            "location_dest_id": self.stock_location.id,
            "move_ids": [
                (
                    0,
                    0,
                    {
                        "product_id": self.product.id,
                        "product_uom_qty": demand,
                        "uom_id": self.product.uom_id.id,
                        "location_id": self.supplier.id,
                        "location_dest_id": self.stock_location.id,
                    },
                )
            ],
        }
        if "wms_valeur_declaree" in self.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = declared_value
        if "owner_id" in self.env["stock.picking"]._fields:
            vals["owner_id"] = self.owner.id
        return self.env["stock.picking"].create(vals)

    def _make_pallet(self, declared_value=500.0):
        return self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": self.dimension.id,
                "carton_qty": 10,
                "declared_value": declared_value,
                "company_id": self.env.company.id,
            }
        )

    def _make_lot(self):
        return self.env["stock.lot"].create(
            {
                "name": self.env["ir.sequence"].next_by_code(
                    "stock.lot.serial"
                )
                or "CONTROL-LOT",
                "product_id": self.product.id,
                "company_id": self.env.company.id,
            }
        )

    def _make_control(self, picking=None, listing=None):
        return self.env["wms.reception.control"].create(
            {
                "picking_id": (picking or self._make_picking()).id,
                "owner_id": self.owner.id,
                "listing_id": listing.id if listing else False,
                "company_id": self.env.company.id,
            }
        )

    def _add_line(
        self,
        control,
        *,
        pallet=None,
        quantity=10.0,
        cartons=10,
        lot=None,
        expiry=None,
        status="conform",
        observation=False,
        location=False,
    ):
        lot = self._make_lot() if lot is None else lot
        expiry = date(2027, 12, 31) if expiry is None else expiry
        return self.env["wms.reception.control.line"].create(
            {
                "control_id": control.id,
                "pallet_id": (pallet or self._make_pallet()).id,
                "product_id": self.product.id,
                "quantity": quantity,
                "uom_id": self.product.uom_id.id,
                "carton_qty": cartons,
                "lot_id": lot.id if lot else False,
                "expiry_date": expiry,
                "line_status": status,
                "observation": observation,
                "validated_location_id": location.id if location else False,
            }
        )

    def _set_done_quantity(self, picking, quantity):
        picking.action_confirm()
        picking.move_ids._set_quantity_done(quantity)
        picking.move_ids.invalidate_recordset(["move_line_ids"])
        move_lines = picking.move_ids.move_line_ids
        control = picking.wms_reception_control_ids[:1]
        values = {}
        if "owner_id" in move_lines._fields:
            values["owner_id"] = (control.owner_id or self.owner).id
        line = control.line_ids[:1]
        if line and len(control.line_ids) == 1:
            values["location_dest_id"] = (
                line.validated_location_id or picking.location_dest_id
            ).id
            if line.product_id.tracking:
                lot = line.lot_id or picking._get_pending_control_lot(line)
                values["lot_id"] = lot.id
        if values:
            move_lines.write(values)

    def _make_listing(self, pallets, quantity=10):
        listing = self.env["wms.reception.listing"].create(
            {"owner_id": self.owner.id, "company_id": self.env.company.id}
        )
        vals_list = []
        for index, pallet in enumerate(pallets, start=1):
            vals_list.append(
                {
                    "listing_id": listing.id,
                    "client_ref": "CONTROL-%s" % index,
                    "product_id": self.product.id,
                    "quantity": quantity,
                    "cartons_per_pallet": quantity,
                    "pallet_ref": pallet.name,
                    "pallet_id": pallet.id,
                    "state": "imported",
                }
            )
        return (
            self.env["wms.reception.listing.line"]
            .with_context(
                **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
            )
            .create(vals_list)
            .listing_id
        )

    def _approve_tiers(self, picking):
        supervisor = self._make_tier_user(
            "Supervisor", "group_n2_chef_entrepot", "task062_tier_supervisor"
        )
        manager = self._make_tier_user(
            "Manager", "group_n3_resp_logistique", "task062_tier_manager", True
        )
        if not picking.review_ids:
            picking.with_user(supervisor).request_validation()
        for reviewer in (supervisor, manager):
            picking.with_user(reviewer).validate_tier()
        self.assertEqual(picking.validation_status, "validated")
        picking.invalidate_recordset(
            ["need_validation", "validation_status", "validated"]
        )

    def _make_tier_user(self, name, group_name, login, manager=False):
        existing = self.env["res.users"].search([("login", "=", login)], limit=1)
        if existing:
            return existing
        stock_group = self.env.ref(
            "stock.group_stock_manager"
            if manager
            else "stock.group_stock_user"
        )
        tier_group = self.env.ref("wms_picking_workflow.%s" % group_name)
        return self.env["res.users"].create(
            {
                "name": "Tier Reception %s" % name,
                "login": login,
                "group_ids": [(6, 0, (stock_group | tier_group).ids)],
            }
        )

    def _assert_tier_reset(self, picking):
        picking.invalidate_recordset(
            ["review_ids", "validation_status", "validated"]
        )
        self.assertFalse(picking.review_ids)
        self.assertNotEqual(picking.validation_status, "validated")
        self.assertFalse(picking.validated)

    def _populate_bulk_control(self, picking, announced, received):
        pallet_vals = {
            "owner_id": self.owner.id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "dimension_id": self.dimension.id,
            "carton_qty": 1,
            "company_id": self.env.company.id,
        }
        if "declared_value" in self.env["wms.pallet"]._fields:
            pallet_vals["declared_value"] = 1.0
        pallets = self.env["wms.pallet"].create(
            [dict(pallet_vals) for _index in range(announced)]
        )
        listing = self._make_listing(pallets, quantity=1)
        listing.with_context(
            **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
        ).write({"state": "confirmed", "picking_id": picking.id})
        control = self._make_control(picking=picking, listing=listing)
        self.env["wms.reception.control.line"].create(
            [
                {
                    "control_id": control.id,
                    "pallet_id": pallet.id,
                    "product_id": self.product.id,
                    "quantity": 1.0,
                    "uom_id": self.product.uom_id.id,
                    "carton_qty": 1,
                    "expiry_date": date(2027, 12, 31),
                }
                for pallet in pallets[:received]
            ]
        )
        return control

    def test_flow038_missing_dlc_tags_pallet_without_blocking_control(self):
        picking = self._make_picking()
        control = self._make_control(picking=picking)
        line = self._add_line(control, expiry=False)
        self.assertFalse(line.missing_lot)
        self.assertTrue(line.missing_dlc)
        self.assertEqual(
            line.line_status, "to_complete", "Expiry date to complete must stay open"
        )
        self.assertTrue(line.pallet_id.wms_missing_dlc)
        self.assertIn(
            line.pallet_id,
            self.env["wms.pallet"].search([("wms_missing_dlc", "=", True)]),
        )
        self._set_done_quantity(picking, 10.0)
        if not picking._has_reception_tier_process():
            with self.assertRaises(UserError) as caught:
                picking.button_validate()
            self.assertIn("workflow hiérarchique", str(caught.exception))

    def test_flow039_missing_lot_tags_pallet_and_is_filterable(self):
        control = self._make_control()
        line = self._add_line(control, lot=False)
        self.assertTrue(line.missing_lot)
        self.assertFalse(line.missing_dlc)
        self.assertEqual(
            line.line_status, "to_complete", "Lot to complete must stay open"
        )
        self.assertTrue(line.pallet_id.wms_missing_lot)
        self.assertIn(
            line.pallet_id,
            self.env["wms.pallet"].search([("wms_missing_lot", "=", True)]),
        )

    def test_missing_lot_and_dlc_create_both_tags(self):
        line = self._add_line(self._make_control(), lot=False, expiry=False)
        self.assertTrue(line.missing_lot)
        self.assertTrue(line.missing_dlc)
        self.assertEqual(
            line.line_status,
            "to_complete",
            "Lot to complete and Expiry date to complete must stay open",
        )

    def test_the_first_line_starts_the_control_without_a_button(self):
        """Décision du 15 octobre 2026 : la fiche passe en contrôle à sa
        première ligne, et le bouton « Passer en contrôle » a disparu."""
        form_view = self.env.ref("wms_reception_control.wms_reception_control_form")
        arch = etree.fromstring(
            self.env["wms.reception.control"].get_view(form_view.id, "form")["arch"]
        )
        self.assertFalse(arch.xpath("//button[@name='action_start_checking']"))
        control = self._make_control()
        self.assertEqual(control.state, "to_check")
        self._add_line(control)
        self.assertEqual(control.state, "checking")

    def test_flow040_gap_observation_is_automatic_and_idempotent(self):
        pallets = (
            self._make_pallet() | self._make_pallet() | self._make_pallet()
        )
        listing = self._make_listing(pallets)
        control = self._make_control(listing=listing)
        self._add_line(control, pallet=pallets[0])
        self.assertEqual(control.announced_pallet_qty, 3)
        self.assertEqual(control.received_pallet_qty, 1)
        self.assertEqual(control.gap_pallet_qty, 2)
        first_message = control.gap_observation
        self.assertIn("3 palettes", first_message)
        self._add_line(control, pallet=pallets[1])
        self.assertTrue(control.gap_observation)
        self.assertNotEqual(control.gap_observation, first_message)
        self._add_line(control, pallet=pallets[2])
        self.assertFalse(control.gap_observation)
        self.assertEqual(control.received_pallet_qty, 3)

    def test_flow041_tier_validation_remains_in_chain_when_installed(self):
        picking = self._make_picking()
        if not picking._has_reception_tier_process():
            self.skipTest(
                "wms_picking_workflow is optional in reduced configuration"
            )
        control = self._make_control(picking=picking)
        self._add_line(control)
        self._set_done_quantity(picking, 10.0)
        with self.assertRaises(ValidationError) as caught:
            picking.button_validate()
        self.assertIn("validation", str(caught.exception).lower())
        self.assertNotEqual(control.state, "validated")

    def test_flow041_approved_tiers_finalize_control(self):
        picking = self._make_picking()
        if not picking._has_reception_tier_process():
            self.skipTest(
                "wms_picking_workflow is optional in reduced configuration"
            )
        control = self._make_control(picking=picking)
        self._add_line(control)
        self._set_done_quantity(picking, 10.0)
        self._approve_tiers(picking)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(control.state, "validated")

    def test_direct_orm_evidence_changes_reset_tier_approval(self):
        picking = self._make_picking()
        if not picking._has_reception_tier_process():
            self.skipTest("Tier workflow is optional in reduced configuration")
        control = self._make_control(picking=picking)
        line = self._add_line(control)
        self._approve_tiers(picking)
        control.write({"truck_plate": "12345-A-6"})
        self._assert_tier_reset(picking)

        # Le transporteur et le chauffeur disent qui a livré, comme
        # l'immatriculation : les corriger après approbation la remet en jeu.
        self._approve_tiers(picking)
        carrier = self.env["res.partner"].create({"name": "Transports Preuve"})
        control.write({"carrier_id": carrier.id})
        self._assert_tier_reset(picking)

        self._approve_tiers(picking)
        control.write({"driver_name": "Driss Amrani"})
        self._assert_tier_reset(picking)

        self._approve_tiers(picking)
        line.write({"carton_qty": 9})
        self._assert_tier_reset(picking)

        self._approve_tiers(picking)
        self._add_line(control, quantity=1.0, cartons=1)
        self._assert_tier_reset(picking)

        self._approve_tiers(picking)
        line.unlink()
        self._assert_tier_reset(picking)

        self._approve_tiers(picking)
        control.unlink()
        self._assert_tier_reset(picking)

    def test_oversized_flag_only_preserves_approved_tiers_but_mixed_edit_resets(self):
        picking = self._make_picking()
        if not picking._has_reception_tier_process():
            self.skipTest("Tier workflow is optional in reduced configuration")
        control = self._make_control(picking=picking)
        line = self._add_line(control)
        self._approve_tiers(picking)
        approved_reviews = picking.review_ids
        operator = self.env["res.users"].create(
            {
                "name": "Oversize operator",
                "login": "oversize_operator_tiers",
                "group_ids": [(6, 0, self.env.ref("stock.group_stock_user").ids)],
            }
        )

        line.with_user(operator).write({"oversized_pallet": True})
        picking.invalidate_recordset(["review_ids", "validation_status"])
        self.assertEqual(picking.review_ids, approved_reviews)
        self.assertEqual(picking.validation_status, "validated")

        line.with_user(operator).write({"oversized_pallet": False, "carton_qty": 9})
        self._assert_tier_reset(picking)

    def test_oversized_digest_preserves_pending_tier_reviews(self):
        picking = self._make_picking()
        if not picking._has_reception_tier_process():
            self.skipTest("Tier workflow is optional in reduced configuration")
        control = self._make_control(picking=picking)
        line = self._add_line(control)
        line.write({"oversized_pallet": True})
        supervisor = self._make_tier_user(
            "Supervisor", "group_n2_chef_entrepot", "task062_tier_supervisor"
        )
        picking.with_user(supervisor).request_validation()
        pending_reviews = picking.review_ids
        self.assertTrue(pending_reviews)
        self.assertNotEqual(picking.validation_status, "validated")

        recipient = supervisor.partner_id
        recipient.email = "oversize.tier@example.com"
        self.env["ir.config_parameter"].sudo().set_str(
            "wms_reception_control.oversize_recipient_ids", str(recipient.id)
        )
        mail = self.env["wms.reception.control"]._cron_wms_oversize_digest()
        self.assertEqual(len(mail), 1)
        self.assertIn(picking.name, mail.body_html)
        self.assertTrue(picking.oversize_digest_date)
        picking.invalidate_recordset(["review_ids", "validation_status"])
        self.assertEqual(picking.review_ids, pending_reviews)
        self.assertNotEqual(picking.validation_status, "validated")

    def test_attachment_rpc_commands_enforce_ownership_and_reset_tiers(self):
        picking = self._make_picking()
        control = self._make_control(picking=picking)
        self._add_line(control)
        loose_attachment = self.env["ir.attachment"].create(
            {"name": "untrusted.pdf", "raw": b"untrusted"}
        )
        with self.assertRaises(AccessError):
            control.write({"bl_attachment_ids": [(4, loose_attachment.id)]})

        other_control = self._make_control()
        owned_attachment = self.env["ir.attachment"].create(
            {
                "name": "other-control.pdf",
                "raw": b"other",
                "res_model": other_control._name,
                "res_id": other_control.id,
                "company_id": other_control.company_id.id,
            }
        )
        with self.assertRaises(AccessError):
            control.write({"bl_attachment_ids": [(4, owned_attachment.id)]})
        with self.assertRaises(ValidationError):
            self.env["ir.attachment"].create(
                {
                    "name": "wrong-company.pdf",
                    "raw": b"wrong-company",
                    "res_model": control._name,
                    "res_id": control.id,
                    "company_id": self.env["res.company"].create(
                        {"name": "Other Attachment Company"}
                    ).id,
                }
            )

        control.write(
            {"bl_attachment_ids": [(0, 0, {"name": "bl.pdf", "raw": b"bl"})]}
        )
        attachment = control.bl_attachment_ids
        self.assertEqual(attachment.res_model, control._name)
        self.assertEqual(attachment.res_id, control.id)
        self.assertEqual(attachment.company_id, control.company_id)

        if not picking._has_reception_tier_process():
            return
        self._approve_tiers(picking)
        attachment.write({"raw": b"amended-bl"})
        self._assert_tier_reset(picking)

    def _quarantine_zone(self):
        return self.env["stock.location"].create(
            {
                "name": "Quarantaine contrôle",
                "usage": "internal",
                "location_id": self.stock_location.id,
                "wms_is_relay_zone": True,
                "wms_relay_kind": "quarantaine",
            }
        )

    def _picking_without_moves(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        if "wms_valeur_declaree" in picking._fields:
            picking.wms_valeur_declaree = 1000.0
        if "owner_id" in picking._fields:
            picking.owner_id = self.owner
        return picking

    def test_non_conform_pallet_is_received_in_quarantine(self):
        """Décision du 11 octobre 2026 : la palette non conforme ne bloque plus
        la réception, elle entre en zone de quarantaine, rangée mais marquée."""
        zone = self._quarantine_zone()
        picking = self._picking_without_moves()
        if not picking._has_reception_tier_process():
            self.skipTest("Stock finalization requires the tier workflow")
        control = self._make_control(picking=picking)
        good = self._add_line(control)
        bad = self._add_line(
            control, status="non_conform", observation="Damaged packaging"
        )
        self.assertEqual(control.state, "with_reserves")
        self._approve_tiers(picking)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(control.state, "validated")
        held, received = bad.pallet_id, good.pallet_id
        self.assertEqual(held.package_id.location_id, zone)
        self.assertEqual(held.location_id, zone)
        self.assertEqual(held.state, "stored")
        self.assertTrue(held.wms_quarantined)
        self.assertEqual(received.location_id, self.stock_location)
        self.assertEqual(received.state, "stored")
        self.assertFalse(received.wms_quarantined)

    def test_waiting_delivery_never_reserves_the_quarantined_pallet(self):
        """La réservation qu'Odoo relance à la fin de la réception
        (``_trigger_assign``) ne prend pas la palette non conforme reçue."""
        self._quarantine_zone()
        delivery_vals = {
            "picking_type_id": self.warehouse.out_type_id.id,
            "location_id": self.stock_location.id,
            "location_dest_id": self.env.ref("stock.stock_location_customers").id,
            "partner_id": self.owner.id,
            "move_ids": [
                (
                    0,
                    0,
                    {
                        "product_id": self.product.id,
                        "product_uom_qty": 20.0,
                        "uom_id": self.product.uom_id.id,
                        "location_id": self.stock_location.id,
                        "location_dest_id": self.env.ref(
                            "stock.stock_location_customers"
                        ).id,
                    },
                )
            ],
        }
        if "owner_id" in self.env["stock.picking"]._fields:
            delivery_vals["owner_id"] = self.owner.id
        if "wms_picking_strategy" in self.env["stock.picking"]._fields:
            delivery_vals["wms_picking_strategy"] = "fifo"
        delivery = self.env["stock.picking"].create(delivery_vals)
        delivery.action_confirm()
        self.assertFalse(delivery.move_ids.move_line_ids)
        picking = self._picking_without_moves()
        if not picking._has_reception_tier_process():
            self.skipTest("Stock finalization requires the tier workflow")
        control = self._make_control(picking=picking)
        good = self._add_line(control)
        bad = self._add_line(
            control, status="non_conform", observation="Damaged packaging"
        )
        self._approve_tiers(picking)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        reserved = delivery.move_ids.move_line_ids.package_id
        self.assertIn(good.pallet_id.package_id, reserved)
        self.assertNotIn(bad.pallet_id.package_id, reserved)

    def test_non_conform_without_quarantine_zone_blocks_validation(self):
        picking = self._picking_without_moves()
        control = self._make_control(picking=picking)
        line = self._add_line(
            control,
            status="non_conform",
            observation="Damaged packaging",
        )
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        self.assertIn("quarantine relay zone", str(caught.exception))
        self.assertNotEqual(picking.state, "done")
        self.assertFalse(picking.move_ids)
        self.assertEqual(line.pallet_id.state, "draft")
        self.assertFalse(line.pallet_id.wms_quarantined)
        self.assertEqual(control.state, "with_reserves")

    def test_non_conform_line_still_requires_an_observation(self):
        self._quarantine_zone()
        with self.assertRaises(ValidationError):
            self._add_line(self._make_control(), status="non_conform")

    def test_reserve_line_requires_an_observation(self):
        """Guide A.4 : une ligne « Avec réserve » sans observation est refusée."""
        with self.assertRaisesRegex(ValidationError, "doit porter une observation"):
            self._add_line(self._make_control(), status="with_reserve")
        line = self._add_line(
            self._make_control(), status="with_reserve", observation="Film déchiré"
        )
        self.assertEqual(line.line_status, "with_reserve")
        # Même règle quand une ligne conforme passe « Avec réserve ».
        conform = self._add_line(self._make_control())
        with self.assertRaisesRegex(ValidationError, "doit porter une observation"):
            conform.write({"line_status": "with_reserve"})

    def test_receptionist_cannot_be_changed(self):
        """Guide A.3 : le réceptionniste est l'utilisateur connecté, non modifiable."""
        control = self._make_control()
        receptionist = control.receptionist_id
        self.assertEqual(receptionist, self.env.user)
        other = self.env["res.users"].create(
            {"name": "Autre réceptionniste", "login": "a3_other_receptionist"}
        )
        with self.assertRaisesRegex(
            AccessError, "The receptionist identity cannot be changed."
        ):
            control.write({"receptionist_id": other.id})
        self.assertEqual(control.receptionist_id, receptionist)
        # À la création, un autre réceptionniste fourni est remplacé.
        created = self.env["wms.reception.control"].create(
            {
                "picking_id": self._make_picking().id,
                "owner_id": self.owner.id,
                "company_id": self.env.company.id,
                "receptionist_id": other.id,
            }
        )
        self.assertEqual(created.receptionist_id, self.env.user)

    def test_inv060_controlled_quantity_must_match_stock_quantity(self):
        picking = self._make_picking()
        control = self._make_control(picking=picking)
        self._add_line(control, quantity=7.0, cartons=7)
        self._set_done_quantity(picking, 6.0)
        with self.assertRaises(UserError) as caught:
            picking._check_reception_control_quantities()
        self.assertIn("quantité contrôlée", str(caught.exception).lower())
        self._set_done_quantity(picking, 7.0)
        picking._check_reception_control_quantities()

    def test_incoming_picking_without_control_cannot_validate(self):
        picking = self._make_picking()
        picking.action_confirm()
        picking.move_ids._set_quantity_done(10.0)
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        self.assertIn("fiche de contrôle", str(caught.exception).lower())

    def test_wrong_stock_owner_is_rejected(self):
        picking = self._make_picking()
        control = self._make_control(picking=picking)
        self._add_line(control)
        self._set_done_quantity(picking, 10.0)
        picking.move_line_ids.owner_id = False
        with self.assertRaises(UserError) as caught:
            picking._check_reception_control_quantities()
        self.assertIn("propriétaire", str(caught.exception).lower())

    def test_pallet_cannot_appear_on_two_controls(self):
        pallet = self._make_pallet()
        first = self._make_control()
        second = self._make_control()
        self._add_line(first, pallet=pallet)
        with self.assertRaises(IntegrityError):
            self._add_line(second, pallet=pallet)

    def test_swapped_pallet_cartons_generate_gap_observation(self):
        pallets = self.env["wms.pallet"].create(
            [
                {
                    "owner_id": self.owner.id,
                    "product_id": self.product.id,
                    "sanitary_category_id": self.category.id,
                    "dimension_id": self.dimension.id,
                    "carton_qty": quantity,
                    "company_id": self.env.company.id,
                }
                for quantity in (8, 12)
            ]
        )
        listing = self._make_listing(pallets, quantity=10)
        control = self._make_control(listing=listing)
        self._add_line(control, pallet=pallets[0], cartons=12)
        self._add_line(control, pallet=pallets[1], cartons=8)
        self.assertTrue(control.gap_observation)

    def test_physical_cartons_atomically_update_canonical_pallet_lot(self):
        pallet = self._make_pallet()
        lot = self._make_lot()
        lot_line = self.env["wms.pallet.lot"].create(
            {
                "pallet_id": pallet.id,
                "lot_id": lot.id,
                "expiry_date": date(2027, 12, 31),
                "carton_qty": 10,
            }
        )
        picking = self._make_picking(demand=8.0)
        control = self._make_control(picking=picking)
        self._add_line(
            control,
            pallet=pallet,
            quantity=8.0,
            cartons=8,
            lot=lot,
        )
        picking._sync_reception_pallet_tracking()
        self.assertEqual(pallet.carton_qty, 8)
        self.assertEqual(lot_line.carton_qty, 8)
        self.assertEqual(lot_line.residual_carton_qty, 8)

    def test_multi_lot_pallet_requires_controlled_exception(self):
        pallet = self._make_pallet()
        self.env["wms.pallet.lot"].create(
            [
                {
                    "pallet_id": pallet.id,
                    "lot_id": self._make_lot().id,
                    "carton_qty": 5,
                }
                for _index in range(2)
            ]
        )
        with self.assertRaises(ValidationError) as caught:
            self._add_line(self._make_control(), pallet=pallet)
        self.assertIn("multi-lot", str(caught.exception))

    def test_multi_lot_added_after_control_line_blocks_validation(self):
        pallet = self._make_pallet()
        picking = self._make_picking()
        control = self._make_control(picking=picking)
        self._add_line(control, pallet=pallet)
        pallet.lot_line_ids.write(
            {"carton_qty": 5, "residual_carton_qty": 5}
        )
        self.env["wms.pallet.lot"].create(
            {
                "pallet_id": pallet.id,
                "lot_id": self._make_lot().id,
                "carton_qty": 5,
            }
        )
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        self.assertIn("multi-lots", str(caught.exception))

    # ── Palette multi-lots acceptée par le réglage (décision du 11 octobre 2026)

    def _make_multi_lot_pallet(self, lots=None):
        """Une palette de 10 cartons en deux affectations : 4 puis 6."""
        pallet = self._make_pallet()
        lots = lots or (self._make_lot(), self._make_lot())
        self.env["wms.pallet.lot"].create(
            [
                {
                    "pallet_id": pallet.id,
                    "lot_id": lot.id if lot else False,
                    "expiry_date": expiry,
                    "carton_qty": cartons,
                }
                for lot, expiry, cartons in zip(
                    lots, (date(2027, 6, 30), date(2027, 9, 30)), (4, 6)
                )
            ]
        )
        return pallet

    def _add_allocation_line(self, control, allocation, **values):
        vals = {
            "control_id": control.id,
            "pallet_id": allocation.pallet_id.id,
            "pallet_lot_id": allocation.id,
            "product_id": self.product.id,
            "uom_id": self.product.uom_id.id,
            "quantity": allocation.carton_qty,
            "carton_qty": allocation.carton_qty,
            "lot_id": allocation.lot_id.id,
            "expiry_date": allocation.expiry_date,
        }
        vals.update(values)
        return self.env["wms.reception.control.line"].create(vals)

    def _make_multi_lot_listing(self, pallet):
        listing = self.env["wms.reception.listing"].create(
            {"owner_id": self.owner.id, "company_id": self.env.company.id}
        )
        self.env["wms.reception.listing.line"].with_context(
            **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
        ).create(
            [
                {
                    "listing_id": listing.id,
                    "client_ref": "ML-%s" % allocation.id,
                    "product_id": self.product.id,
                    "quantity": allocation.carton_qty,
                    "cartons_per_pallet": pallet.carton_qty,
                    "pallet_ref": pallet.name,
                    "pallet_id": pallet.id,
                    "lot_name": allocation.lot_id.name,
                    "lot_id": allocation.lot_id.id,
                    "expiry_date": allocation.expiry_date,
                    "weight": 100.0,
                    "state": "imported",
                }
                for allocation in pallet.lot_line_ids
            ]
        )
        return listing

    def test_multi_lot_setting_off_keeps_refusals(self):
        self.assertFalse(self.env.company.wms_accept_multi_lot_pallet)
        pallet = self._make_multi_lot_pallet()
        with self.assertRaises(ValidationError) as caught:
            self._add_allocation_line(self._make_control(), pallet.lot_line_ids[0])
        self.assertIn("multi-lot", str(caught.exception))
        listing = self._make_multi_lot_listing(pallet)
        control = self._make_control(listing=listing)
        self.assertEqual(control._wms_prefill_line_commands(listing), [])

    def test_multi_lot_prefill_gives_one_line_per_lot(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._make_multi_lot_pallet()
        listing = self._make_multi_lot_listing(pallet)
        control = self._make_control(listing=listing)
        commands = control._wms_prefill_line_commands(listing)
        values = [command[2] for command in commands]
        self.assertEqual(
            [
                (
                    vals["pallet_id"],
                    vals["pallet_lot_id"],
                    vals["lot_id"],
                    vals["expiry_date"],
                    vals["carton_qty"],
                    vals["quantity"],
                    vals["weight"],
                )
                for vals in values
            ],
            [
                (
                    pallet.id,
                    allocation.id,
                    allocation.lot_id.id,
                    allocation.expiry_date,
                    allocation.carton_qty,
                    allocation.carton_qty,
                    100.0,
                )
                for allocation in pallet.lot_line_ids
            ],
        )
        control.write({"line_ids": commands})
        self.assertEqual(len(control.line_ids), 2)
        self.assertEqual(control.received_pallet_qty, 1, "one pallet, two lots")
        self.assertEqual(control.announced_pallet_qty, 1)
        self.assertFalse(control.gap_observation, "everything matches")
        self.assertEqual(control.state, "checking")
        self.assertEqual(pallet.carton_qty, 10)

    def test_multi_lot_swapped_cartons_record_a_gap(self):
        """Announced 4 + 6 and received 6 + 4: same pallet total, but each
        lot differs from the listing, so the reception records a gap."""
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._make_multi_lot_pallet()
        listing = self._make_multi_lot_listing(pallet)
        control = self._make_control(listing=listing)
        commands = control._wms_prefill_line_commands(listing)
        first, second = (command[2] for command in commands)
        first.update(carton_qty=6, quantity=6)
        second.update(carton_qty=4, quantity=4)
        control.write({"line_ids": commands})
        self.assertEqual(sum(control.line_ids.mapped("carton_qty")), 10)
        self.assertTrue(control.gap_observation, "cartons per lot differ")

    def test_multi_lot_named_lots_swapped_cartons_record_a_gap(self):
        """As imported: listing lines name their lot (``lot_name``) without
        ``lot_id``, and confirmation creates the lots on the pallet only."""
        self.env.company.wms_accept_multi_lot_pallet = True
        listing = self.env["wms.reception.listing"].create(
            {"owner_id": self.owner.id, "company_id": self.env.company.id}
        )
        lines = self.env["wms.reception.listing.line"].with_context(
            **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
        ).create(
            [
                {
                    "listing_id": listing.id,
                    "client_ref": "NL-%s" % lot_name,
                    "product_id": self.product.id,
                    "quantity": cartons,
                    "cartons_per_pallet": 10,
                    "pallet_ref": "PAL-NL",
                    "lot_name": lot_name,
                    "weight": 100.0,
                    "state": "valid",
                }
                for lot_name, cartons in (("NL-A", 4), ("NL-B", 6))
            ]
        )
        pallet = self._make_pallet()
        listing._materialize_pallet_lots(lines, pallet, self.env["wms.pallet.lot"])
        self.assertFalse(lines.lot_id, "the listing keeps lot names only")
        control = self._make_control(listing=listing)
        commands = control._wms_prefill_line_commands(listing)
        control.write({"line_ids": commands})
        self.assertFalse(control.gap_observation, "everything matches")
        for line in control.line_ids:
            line.carton_qty = 6 if line.lot_id.name == "NL-A" else 4
        self.assertEqual(sum(control.line_ids.mapped("carton_qty")), 10)
        self.assertTrue(control.gap_observation, "cartons per lot differ")

    def test_multi_lot_blind_prefill_hides_the_announcement(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        self.owner.wms_blind_reception = True
        pallet = self._make_multi_lot_pallet()
        listing = self._make_multi_lot_listing(pallet)
        commands = self._make_control(listing=listing)._wms_prefill_line_commands(
            listing
        )
        self.assertEqual(
            [command[2] for command in commands],
            [
                {
                    "pallet_id": pallet.id,
                    "pallet_lot_id": allocation.id,
                    "product_id": self.product.id,
                    "uom_id": self.product.uom_id.id,
                }
                for allocation in pallet.lot_line_ids
            ],
        )

    def test_multi_lot_lines_update_each_allocation(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._make_multi_lot_pallet()
        first, second = pallet.lot_line_ids
        control = self._make_control()
        new_lot = self._make_lot()
        self._add_allocation_line(control, first, carton_qty=3, quantity=3)
        self._add_allocation_line(
            control, second, lot_id=new_lot.id, expiry_date=date(2028, 1, 31)
        )
        self.assertEqual(
            [(first.lot_id, first.carton_qty), (second.lot_id, second.carton_qty)],
            [(first.lot_id, 3), (new_lot, 6)],
        )
        self.assertEqual(second.expiry_date, date(2028, 1, 31))
        self.assertEqual(pallet.carton_qty, 9, "the pallet holds the sum of its lots")
        self.assertEqual(pallet.residual_carton_qty, 9)
        self.assertEqual(control.received_pallet_qty, 1)

    def test_multi_lot_line_must_name_its_allocation(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._make_multi_lot_pallet()
        with self.assertRaises(ValidationError):
            self._add_line(self._make_control(), pallet=pallet)
        other = self._make_multi_lot_pallet()
        with self.assertRaises(ValidationError):
            self._add_allocation_line(
                self._make_control(),
                other.lot_line_ids[0],
                pallet_id=pallet.id,
            )

    def test_multi_lot_allocation_is_received_once(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        allocation = self._make_multi_lot_pallet().lot_line_ids[0]
        self._add_allocation_line(self._make_control(), allocation)
        with mute_logger("odoo.sql_db"), self.assertRaises(IntegrityError):
            self._add_allocation_line(self._make_control(), allocation)

    def test_whole_pallet_line_excludes_lot_lines(self):
        """A pallet never has a line without allocation and one with."""
        pallet = self._make_pallet()
        allocation = self.env["wms.pallet.lot"].create(
            {"pallet_id": pallet.id, "lot_id": self._make_lot().id, "carton_qty": 10}
        )
        control = self._make_control()
        self._add_line(control, pallet=pallet, lot=allocation.lot_id)
        with mute_logger("odoo.sql_db"), self.assertRaises(IntegrityError):
            self._add_allocation_line(self._make_control(), allocation)

    def test_lot_lines_exclude_whole_pallet_line(self):
        pallet = self._make_pallet()
        allocation = self.env["wms.pallet.lot"].create(
            {"pallet_id": pallet.id, "lot_id": self._make_lot().id, "carton_qty": 10}
        )
        self._add_allocation_line(self._make_control(), allocation)
        with mute_logger("odoo.sql_db"), self.assertRaises(IntegrityError):
            self._add_line(self._make_control(), pallet=pallet, lot=allocation.lot_id)

    def test_database_refuses_whole_line_next_to_lot_lines(self):
        """The database itself, without the ORM, keeps a pallet received once:
        as a whole or once per lot."""
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._make_multi_lot_pallet()
        control = self._make_control()
        first = self._add_allocation_line(control, pallet.lot_line_ids[0])
        self._add_allocation_line(control, pallet.lot_line_ids[1])
        self.env.flush_all()
        # Each expected failure rolls back its own savepoint, so the next
        # statement runs in a valid transaction.
        with mute_logger("odoo.sql_db"), self.assertRaises(
            IntegrityError
        ), self.env.cr.savepoint():
            self.env.cr.execute(
                "UPDATE wms_reception_control_line SET pallet_lot_key = NULL "
                "WHERE id = %s",
                [first.id],
            )
        with mute_logger("odoo.sql_db"), self.assertRaises(
            IntegrityError
        ), self.env.cr.savepoint():
            self.env.cr.execute(
                "UPDATE wms_reception_control_line SET pallet_lot_key = %s "
                "WHERE id = %s",
                [pallet.lot_line_ids[1].id, first.id],
            )
        self.env.cr.execute(
            "SELECT pallet_lot_key FROM wms_reception_control_line WHERE id = %s",
            [first.id],
        )
        self.assertEqual(self.env.cr.fetchone()[0], pallet.lot_line_ids[0].id)

    def test_multi_lot_validation_requires_every_lot(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._make_multi_lot_pallet()
        picking = self._make_picking()
        control = self._make_control(picking=picking)
        self._add_allocation_line(control, pallet.lot_line_ids[0])
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        message = str(caught.exception)
        self.assertIn(pallet.name, message)
        self.assertIn(pallet.lot_line_ids[1].lot_id.name, message)
        self.assertNotEqual(control.state, "validated")

    def test_multi_lot_absent_lot_is_counted_at_zero(self):
        """A lot counted at zero keeps its announcement, like a pallet counted
        at zero, and satisfies the every-lot rule."""
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._make_multi_lot_pallet()
        first, second = pallet.lot_line_ids
        picking = self._make_picking()
        control = self._make_control(picking=picking)
        self._add_allocation_line(control, first, carton_qty=0, quantity=0.0)
        self._add_allocation_line(control, second, carton_qty=5, quantity=5.0)
        self.assertEqual((first.carton_qty, second.carton_qty), (4, 5))
        self.assertEqual(pallet.carton_qty, 9)
        picking._check_multi_lot_pallets(control.line_ids)

    def test_multi_lot_prefill_weighs_each_listing_line_once(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._make_multi_lot_pallet(lots=(False, False))
        listing = self._make_multi_lot_listing(pallet)
        commands = self._make_control(listing=listing)._wms_prefill_line_commands(
            listing
        )
        self.assertEqual(
            sum(command[2]["weight"] for command in commands),
            sum(listing.line_ids.mapped("weight")),
        )

    def test_multi_lot_lotless_allocations_get_distinct_pending_lots(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        self.product.tracking = "lot"
        pallet = self._make_multi_lot_pallet(lots=(False, False))
        control = self._make_control()
        lines = self._add_allocation_line(
            control, pallet.lot_line_ids[0]
        ) | self._add_allocation_line(control, pallet.lot_line_ids[1])
        self.assertEqual(len(lines.pending_lot_id), 2)
        self.assertEqual(
            pallet.lot_line_ids.lot_id, lines.pending_lot_id,
            "each allocation carries its own pending lot",
        )

    def test_multi_lot_pallet_lands_in_one_location(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._make_multi_lot_pallet()
        picking = self._make_picking()
        control = self._make_control(picking=picking)
        bin_location = self.env["stock.location"].create(
            {
                "name": "Multi-lot bin",
                "usage": "internal",
                "location_id": self.stock_location.id,
            }
        )
        first, second = pallet.lot_line_ids
        self._add_allocation_line(control, first, validated_location_id=bin_location.id)
        self._add_allocation_line(control, second)
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        self.assertIn(pallet.name, str(caught.exception))
        self.assertNotEqual(control.state, "validated")

    def test_pallet_identity_is_rechecked_before_validation(self):
        pallet = self._make_pallet()
        picking = self._make_picking()
        control = self._make_control(picking=picking)
        self._add_line(control, pallet=pallet)
        pallet.owner_id = self.env["res.partner"].create(
            {"name": "Wrong Control Owner"}
        )
        with self.assertRaises(ValidationError) as caught:
            picking.button_validate()
        self.assertIn("owner", str(caught.exception))

    def test_reduced_stack_fails_closed_before_stock_finalization(
        self,
    ):
        picking = self._make_picking()
        if picking._has_reception_tier_process():
            self.skipTest(
                "Successful tier approval is covered by workflow module tests"
            )
        control = self._make_control(picking=picking)
        self._add_line(control)
        quantity_before = self.env["stock.quant"]._get_available_quantity(
            self.product, self.stock_location
        )
        self._set_done_quantity(picking, 10.0)
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        quantity_after = self.env["stock.quant"]._get_available_quantity(
            self.product, self.stock_location
        )
        self.assertIn("workflow hiérarchique", str(caught.exception))
        self.assertNotEqual(picking.state, "done")
        self.assertNotEqual(control.state, "validated")
        self.assertEqual(quantity_after, quantity_before)

    def test_direct_validated_state_write_is_refused(self):
        control = self._make_control()
        with self.assertRaises(AccessError):
            control.write({"state": "validated"})

    def test_direct_validated_state_create_is_refused(self):
        with self.assertRaises(AccessError):
            self.env["wms.reception.control"].create(
                {
                    "picking_id": self._make_picking().id,
                    "owner_id": self.owner.id,
                    "company_id": self.env.company.id,
                    "state": "validated",
                }
            )

    def test_reference_is_always_generated_and_immutable(self):
        control = self.env["wms.reception.control"].create(
            {
                "name": "FORGED-REFERENCE",
                "picking_id": self._make_picking().id,
                "owner_id": self.owner.id,
                "company_id": self.env.company.id,
            }
        )
        self.assertNotEqual(control.name, "FORGED-REFERENCE")
        with self.assertRaises(AccessError):
            control.name = "REWRITTEN-REFERENCE"

    def test_control_identity_is_immutable(self):
        control = self._make_control()
        with self.assertRaises(AccessError):
            control.picking_id = self._make_picking()
        with self.assertRaises(AccessError):
            control.listing_id = self.env["wms.reception.listing"].create(
                {"owner_id": self.owner.id}
            )

    def test_picking_identity_is_immutable_after_control(self):
        control = self._make_control()
        with self.assertRaises(AccessError):
            control.picking_id.owner_id = self.env["res.partner"].create(
                {"name": "Wrong Picking Owner"}
            )

    def test_validated_control_lines_are_immutable(self):
        control = self._make_control()
        line = self._add_line(control)
        control._mark_validated()
        with self.assertRaises(AccessError):
            line.write({"quantity": 9.0})
        with self.assertRaises(AccessError):
            self._add_line(control)
        with self.assertRaises(AccessError):
            control.write({"gap_observation": "Late mutation"})

    def test_reduced_stack_rejects_inventory_manager_without_tier_workflow(self):
        picking = self._make_picking()
        # La porte de test installe le workflow hiérarchique : sans lui pour
        # cette réception, le refus doit tenir, au lieu d'être sauté.
        self.patch(type(picking), "_has_reception_tier_process", lambda self: False)
        control = self._make_control(picking=picking)
        self._add_line(control)
        self._set_done_quantity(picking, 10.0)
        stock_manager = self.env["res.users"].create(
            {
                "name": "Reception Manager",
                "login": "task062_reception_manager",
                "group_ids": [
                    (6, 0, self.env.ref("stock.group_stock_manager").ids)
                ],
            }
        )
        with self.assertRaises(UserError) as caught:
            picking.with_user(stock_manager).button_validate()
        self.assertIn("workflow hiérarchique", str(caught.exception))
        self.assertNotEqual(control.state, "validated")

    def test_empty_control_sheet_blocks_validation_before_authorization_gate(self):
        picking = self._make_picking()
        self._make_control(picking=picking)
        self._set_done_quantity(picking, 10.0)
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        self.assertIn("au moins une ligne", str(caught.exception))
        self.assertNotEqual(picking.state, "done")

    def test_listing_picking_without_moves_uses_physical_control(self):
        pallet = self._make_pallet()
        listing = self._make_listing(pallet)
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        if picking._has_reception_tier_process():
            self.skipTest("Tier workflow finalization is tested separately")
        listing.with_context(
            **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
        ).write({"state": "confirmed", "picking_id": picking.id})
        control = self._make_control(picking=picking, listing=listing)
        self._add_line(control, pallet=pallet)
        self.assertFalse(picking.move_ids)
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        self.assertIn("workflow hiérarchique", str(caught.exception))
        self.assertFalse(picking.move_ids)
        self.assertNotEqual(control.state, "validated")

    def test_materializing_two_moves_emits_no_union_deprecation(self):
        """A moveless reception whose control has two lines gets one move per
        line, finalized together, without Odoo 20's warning on a union()
        given several recordsets instead of one iterable."""
        picking = self._picking_without_moves()
        control = self._make_control(picking=picking)
        lines = self._add_line(control, quantity=4.0) | self._add_line(
            control, quantity=6.0
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            picking._materialize_reception_control_moves()
        moves = picking.move_ids
        self.assertEqual(len(moves), 2)
        self.assertEqual(moves.mapped("state"), ["assigned", "assigned"])
        for move, line in zip(moves.sorted("id"), lines):
            self.assertEqual(move.product_id, line.product_id)
            self.assertEqual(move.quantity, line.quantity)
            if "owner_id" in move.move_line_ids._fields:
                self.assertEqual(move.move_line_ids.owner_id, self.owner)
            self.assertEqual(
                move.move_line_ids.result_package_id, line.pallet_id.package_id
            )
            self.assertTrue(line.pallet_id.package_id)
        self.assertFalse(
            [str(w.message) for w in caught if "union()" in str(w.message)]
        )

    def test_unauthorized_tiers_cannot_materialize_reception_stock(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        control = self._make_control(picking=picking)
        pallet = self._make_pallet()
        self._add_line(control, pallet=pallet)
        self.assertFalse(picking.move_ids)
        if "picking_id" in pallet._fields:
            self.assertFalse(pallet.picking_id)

        expected_exception = (
            ValidationError if picking._has_reception_tier_process() else UserError
        )
        with self.assertRaises(expected_exception) as caught:
            picking.button_validate()

        self.assertIn("workflow", str(caught.exception).lower())
        self.assertFalse(picking.move_ids)
        self.assertFalse(picking.move_line_ids)
        if "picking_id" in pallet._fields:
            self.assertFalse(pallet.picking_id)

    def test_tracked_product_without_lot_uses_one_pending_lot_everywhere(self):
        self.product.tracking = "lot"
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        control = self._make_control(picking=picking)
        line = self._add_line(control, lot=False)
        self.assertTrue(line.missing_lot)
        self.assertEqual(
            line.line_status, "to_complete", "Lot to complete must stay open"
        )
        self.assertTrue(line.pending_lot_id)
        self.assertEqual(line.pallet_id.lot_line_ids.lot_id, line.pending_lot_id)
        picking._materialize_reception_control_moves()
        self.assertEqual(picking.move_line_ids.lot_id, line.pending_lot_id)

    def _task073_pending_fixture(self):
        self.product.tracking = "lot"
        package = self.env["stock.package"].create({"name": "TASK073-PENDING"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.stock_location.id,
                "quantity": 10,
                "package_id": package.id,
            }
        )
        pallet = self._make_pallet()
        line = self._add_line(
            self._make_control(), pallet=pallet, lot=False, expiry=False
        )
        pallet.write({"package_id": package.id})
        return pallet, line

    def _task073_filter_nodes(self):
        arch = self.env.ref(
            "wms_pallet.wms_pallet_view_search"
        ).get_combined_arch()
        return {
            node.get("name"): node
            for node in etree.fromstring(arch).xpath("//filter")
        }

    def _assert_task073_semantic_filters(self, pallet):
        nodes = self._task073_filter_nodes()
        for name in (
            "filter_no_lot",
            "filter_no_expiry",
            "filter_incomplete_traceability",
            "filter_client_follow_up",
        ):
            domain_text = nodes[name].get("domain")
            self.assertIn("wms_missing_", domain_text)
            self.assertIn(
                pallet,
                self.env["wms.pallet"].search(safe_eval(domain_text)),
                "%s must include the real PENDING-* lot case" % name,
            )

    def _task073_activity(self, pallet):
        alert_types = (
            self.env.ref("wms_pallet.activity_type_traceability_follow_up")
            | self.env.ref("wms_pallet.activity_type_traceability_critical")
        )
        activities = self.env["mail.activity"].search(
            [
                ("activity_type_id", "in", alert_types.ids),
                ("res_model", "=", "wms.pallet"),
                ("automated", "=", True),
            ]
        )
        return activities.filtered(lambda candidate: candidate.res_id == pallet.id)

    def test_task073_all_filters_use_semantic_pending_traceability(self):
        pallet, line = self._task073_pending_fixture()
        self.assertTrue(line.pending_lot_id.name.startswith("PENDING-"))
        self.assertEqual(pallet.lot_id, line.pending_lot_id)
        self.assertTrue(pallet.wms_missing_lot)
        self.assertTrue(pallet.wms_missing_dlc)
        self._assert_task073_semantic_filters(pallet)
        self.env["wms.pallet"]._cron_missing_traceability_alert()
        activity = self._task073_activity(pallet)
        self.assertTrue(
            activity, "The semantic PENDING-* tag must drive the cron"
        )
        action = activity.action_open_document()
        self.assertIn(
            pallet, self.env["wms.pallet"].search(action["domain"])
        )
        actual_lot = self._make_lot()
        line.write(
            {"lot_id": actual_lot.id, "expiry_date": date(2027, 12, 31)}
        )
        self.assertFalse(pallet.wms_missing_lot)
        self.assertFalse(pallet.wms_missing_dlc)
        self.env["wms.pallet"]._cron_missing_traceability_alert()
        self.assertFalse(activity.exists())

    def _assert_pending_lot_trace(self, line, pending_lot, actual_lot):
        trace = line.pallet_id.message_ids.filtered(
            lambda message: message.subtype_id
            == self.env.ref("wms_pallet.mt_pallet_traceability_audit")
            and pending_lot.name in (message.body or "")
            and actual_lot.name in (message.body or "")
        )[:1]
        self.assertTrue(trace)
        self.assertEqual(trace.author_id, self.env.user.partner_id)
        self.assertTrue(trace.date)

    def _assert_reconciled_lot_stock(self, line, pending_lot, actual_lot):
        available = self.env["stock.quant"]._get_available_quantity
        self.assertEqual(
            available(self.product, self.stock_location, lot_id=actual_lot),
            line.quantity,
        )
        self.assertEqual(
            available(self.product, self.stock_location, lot_id=pending_lot),
            0.0,
        )

    def test_serial_product_requires_one_unit_per_control_line(self):
        self.product.tracking = "serial"
        control = self._make_control()
        with self.assertRaises(ValidationError):
            self._add_line(control, quantity=2.0)

    def test_serial_product_without_lot_uses_matching_pending_serial(self):
        self.product.tracking = "serial"
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        control = self._make_control(picking=picking)
        line = self._add_line(control, quantity=1.0, cartons=1, lot=False)
        self.assertTrue(line.missing_lot)
        self.assertEqual(line.pending_lot_id, line.pallet_id.lot_line_ids.lot_id)
        picking._materialize_reception_control_moves()
        self.assertEqual(
            picking.move_line_ids.lot_id.name,
            "PENDING-%s" % line.pallet_id.name,
        )

    def test_pending_lot_reconciles_before_authorized_validation(self):
        self.product.tracking = "lot"
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        control = self._make_control(picking=picking)
        line = self._add_line(control, lot=False)
        pending_lot = line.pending_lot_id
        picking._materialize_reception_control_moves()
        self.assertEqual(picking.move_line_ids.lot_id, pending_lot)

        actual_lot = self._make_lot()
        line.write({"lot_id": actual_lot.id})
        self.assertFalse(line.pending_lot_id)
        self.assertEqual(line.pallet_id.lot_line_ids.lot_id, actual_lot)
        self.assertEqual(picking.move_line_ids.lot_id, actual_lot)
        self._assert_pending_lot_trace(line, pending_lot, actual_lot)

        if not picking._has_reception_tier_process():
            with self.assertRaises(UserError):
                picking.button_validate()
            return

        self._approve_tiers(picking)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(control.state, "validated")
        self._assert_reconciled_lot_stock(line, pending_lot, actual_lot)

    def test_flow040_100_announced_97_received_puts_97_in_stock(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        if "wms_valeur_declaree" in picking._fields:
            picking.wms_valeur_declaree = 500.0
        if not picking._has_reception_tier_process():
            self.skipTest("Stock finalization requires the tier workflow")
        control = self._populate_bulk_control(picking, 100, 97)
        quantity_before = self.env["stock.quant"]._get_available_quantity(
            self.product, self.stock_location
        )
        self._approve_tiers(picking)
        picking.button_validate()
        quantity_after = self.env["stock.quant"]._get_available_quantity(
            self.product, self.stock_location
        )
        self.assertEqual(control.announced_pallet_qty, 100)
        self.assertEqual(control.received_pallet_qty, 97)
        self.assertEqual(control.gap_pallet_qty, 3)
        self.assertEqual(quantity_after - quantity_before, 97.0)
        self.assertIn("100", control.gap_observation)
        self.assertIn("97", control.gap_observation)

    def test_full_stack_listing_links_value_before_tier_validation(self):
        if "wms_valeur_declaree" not in self.env["stock.picking"]._fields:
            self.skipTest("Reception valuation is optional")
        pallet = self._make_pallet()
        if "declared_value" not in pallet._fields:
            self.skipTest("Pallet valuation is optional")
        pallet.declared_value = 500.0
        listing = self._make_listing(pallet)
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        if not picking._has_reception_tier_process():
            self.skipTest("Tier workflow is optional")
        listing.with_context(
            **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
        ).write({"state": "confirmed", "picking_id": picking.id})
        control = self._make_control(picking=picking, listing=listing)
        self._add_line(control, pallet=pallet)
        picking._materialize_reception_control_moves()
        self.assertEqual(pallet.picking_id, picking)
        self.assertEqual(picking.wms_valeur_declaree, 500.0)
        self._approve_tiers(picking)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(control.state, "validated")

    def test_done_picking_rejects_control_identity(self):
        picking = self._make_picking()
        control = self._make_control(picking=picking)
        self._add_line(control)
        self._set_done_quantity(picking, 10.0)
        if not picking._has_reception_tier_process():
            self.skipTest("Stock finalization requires the tier workflow")
        self._approve_tiers(picking)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        with self.assertRaises(ValidationError):
            control._check_reception_identity()

    def test_gap_observation_cannot_be_manually_changed(self):
        control = self._make_control()
        with self.assertRaises(AccessError):
            control.write({"gap_observation": "Forged discrepancy"})

    def test_inv062_declared_value_gate_remains_in_chain_when_installed(self):
        picking = self._make_picking(declared_value=0.0)
        if "wms_valeur_declaree" not in picking._fields:
            self.skipTest(
                "wms_reception_valuation is optional in reduced configuration"
            )
        control = self._make_control(picking=picking)
        self._add_line(control, pallet=self._make_pallet(declared_value=0.0))
        picking.move_ids._set_quantity_done(10.0)
        picking.move_ids.move_line_ids.owner_id = self.owner
        if not picking._has_reception_tier_process():
            with self.assertRaises(UserError) as caught:
                picking.button_validate()
            self.assertIn("workflow hiérarchique", str(caught.exception))
            return
        self._approve_tiers(picking)
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        self.assertIn("valeur déclarée", str(caught.exception).lower())
        self.assertNotEqual(control.state, "validated")

    def test_incompatible_location_is_rejected(self):
        incompatible = self.env["wms.zone.category"].create(
            {
                "name": "Incompatible Control Category",
                "code": "CONTROL_INCOMPATIBLE",
                "incompatible_category_ids": [(6, 0, self.category.ids)],
            }
        )
        location = self.env["stock.location"].create(
            {
                "name": "Incompatible Control Location",
                "location_id": self.stock_location.id,
                "usage": "internal",
                "wms_zone_category_id": incompatible.id,
                "company_id": self.env.company.id,
            }
        )
        with self.assertRaises(ValidationError):
            self._add_line(self._make_control(), location=location)

    def _chamber_bin(self, name, category):
        """Une chambre catégorisée et un casier sans catégorie qu'elle contient."""
        chamber = self.env["stock.location"].create(
            {
                "name": name,
                "location_id": self.stock_location.id,
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": category.id,
                "company_id": self.env.company.id,
            }
        )
        return self.env["stock.location"].create(
            {
                "name": "%s - casier" % name,
                "location_id": chamber.id,
                "usage": "internal",
                "company_id": self.env.company.id,
            }
        )

    def test_bin_of_incompatible_chamber_is_rejected(self):
        incompatible = self.env["wms.zone.category"].create(
            {
                "name": "Incompatible Chamber Category",
                "code": "CONTROL_CHAMBER_INCOMPATIBLE",
                "incompatible_category_ids": [(6, 0, self.category.ids)],
            }
        )
        forbidden_bin = self._chamber_bin("Chambre interdite", incompatible)
        self.assertFalse(forbidden_bin.wms_zone_category_id)
        with self.assertRaises(ValidationError):
            self._add_line(self._make_control(), location=forbidden_bin)
        allowed_bin = self._chamber_bin("Chambre compatible", self.category)
        line = self._add_line(self._make_control(), location=allowed_bin)
        self.assertEqual(line.validated_location_id, allowed_bin)

    # ------------------------------------------------------------------
    # Trois propositions d'emplacement, avec leur capacite
    # ------------------------------------------------------------------

    def _make_compatible_location(self, name):
        return self.env["stock.location"].create(
            {
                "name": name,
                "location_id": self.stock_location.id,
                "usage": "internal",
                "wms_zone_category_id": self.category.id,
                "company_id": self.env.company.id,
            }
        )

    class _StubEngine:
        """Moteur de proposition simule : seule son indication nous interesse."""

        @staticmethod
        def wms_capacity_hint(pallet, location):
            return "capacite de %s" % location.name

    def test_three_suggestion_ranks_are_stored_with_their_capacity(self):
        """Le métier veut trois propositions affichees, chacune avec sa capacite.

        L'ecran n'en montrait qu'une : le moteur etait appele avec une limite
        de 1. Les rangs 2 et 3 doivent desormais etre portes par la ligne,
        chacun accompagne de son indication de capacite.
        """
        line = self._add_line(self._make_control())
        candidates = [
            self._make_compatible_location("Proposition A"),
            self._make_compatible_location("Proposition B"),
            self._make_compatible_location("Proposition C"),
        ]
        line.write(
            line._wms_suggestion_values(
                self._StubEngine, line.pallet_id, candidates
            )
        )
        self.assertEqual(line.suggested_location_id, candidates[0])
        self.assertEqual(line.suggested_location_2_id, candidates[1])
        self.assertEqual(line.suggested_location_3_id, candidates[2])
        self.assertEqual(line.suggested_capacity, "capacite de Proposition A")
        self.assertEqual(line.suggested_capacity_2, "capacite de Proposition B")
        self.assertEqual(line.suggested_capacity_3, "capacite de Proposition C")

    def test_unfilled_ranks_are_cleared_not_left_stale(self):
        """Une proposition perimee affichee a cote d'une fraiche egare l'operateur."""
        line = self._add_line(self._make_control())
        first_run = [
            self._make_compatible_location("Ancienne 1"),
            self._make_compatible_location("Ancienne 2"),
            self._make_compatible_location("Ancienne 3"),
        ]
        line.write(
            line._wms_suggestion_values(self._StubEngine, line.pallet_id, first_run)
        )
        second_run = [self._make_compatible_location("Nouvelle 1")]
        line.write(
            line._wms_suggestion_values(self._StubEngine, line.pallet_id, second_run)
        )
        self.assertEqual(line.suggested_location_id, second_run[0])
        self.assertFalse(
            line.suggested_location_2_id,
            "Le rang 2 de la proposition precedente doit disparaitre",
        )
        self.assertFalse(line.suggested_location_3_id)
        self.assertFalse(line.suggested_capacity_2)
        self.assertFalse(line.suggested_capacity_3)

    def test_operator_chooses_among_the_three_suggestions(self):
        """« L'operateur confirme ou choisit parmi les suggestions »."""
        line = self._add_line(self._make_control())
        candidates = [
            self._make_compatible_location("Choix 1"),
            self._make_compatible_location("Choix 2"),
            self._make_compatible_location("Choix 3"),
        ]
        line.write(
            line._wms_suggestion_values(self._StubEngine, line.pallet_id, candidates)
        )
        line.action_choose_suggestion_2()
        self.assertEqual(
            line.validated_location_id,
            candidates[1],
            "Le deuxieme choix doit etre retenu tel quel",
        )
        line.action_choose_suggestion_3()
        self.assertEqual(line.validated_location_id, candidates[2])

    def test_choosing_an_empty_rank_does_nothing(self):
        """Un bouton de rang vide reste inoffensif : il ne vide pas la validation."""
        line = self._add_line(self._make_control())
        candidates = [self._make_compatible_location("Seule proposition")]
        line.write(
            line._wms_suggestion_values(self._StubEngine, line.pallet_id, candidates)
        )
        line.action_choose_suggestion_1()
        line.action_choose_suggestion_3()
        self.assertEqual(
            line.validated_location_id,
            candidates[0],
            "Choisir un rang vide ne doit pas effacer l'emplacement deja retenu",
        )

    def test_suggestion_asks_the_engine_for_three_candidates(self):
        """Le moteur doit etre interroge pour trois propositions, pas une.

        Test d'integration : il ne s'execute que lorsque le moteur optionnel
        est installe, le module de controle restant utilisable sans lui.
        """
        if "wms.location.engine" not in self.env:
            self.skipTest("wms_location_engine absent de cette installation")
        captured = {}
        engine = self.env["wms.location.engine"]
        original = type(engine).suggest_locations

        def spy(self_engine, pallet, limit=5):
            captured["limit"] = limit
            return original(self_engine, pallet, limit=limit)

        self.patch(type(engine), "suggest_locations", spy)
        self._add_line(self._make_control())._suggest_location()
        self.assertEqual(
            captured.get("limit"),
            3,
            "Le métier exige les trois meilleurs emplacements, pas le premier",
        )

    def test_no_candidate_clears_the_previous_suggestion(self):
        """Recette du 28 octobre 2026 : le niveau proposé hier ne prend plus la
        palette ; « Suggérer » ne laisse pas l'ancienne position affichée."""
        if "wms.location.engine" not in self.env:
            self.skipTest("wms_location_engine absent de cette installation")
        line = self._add_line(self._make_control())
        stale = self._make_compatible_location("Ancienne proposition")
        line.write(
            line._wms_suggestion_values(self._StubEngine, line.pallet_id, [stale])
        )
        engine = self.env["wms.location.engine"]
        self.patch(
            type(engine),
            "suggest_locations",
            lambda self_engine, pallet, limit=5: self.env["stock.location"],
        )
        line.action_suggest_location()
        self.assertFalse(line.suggested_location_id)
        self.assertFalse(line.suggested_capacity)

    # ------------------------------------------------------------------
    # Le fil d'ariane doit nommer la ligne, pas le modèle
    # ------------------------------------------------------------------

    def test_une_ligne_se_nomme_par_ce_qu_elle_controle(self):
        """Odoo affichait « wms.reception.control.line,2 » dans le fil d'ariane.

        Relevé en parcourant l'écran : la ligne s'ouvre en pleine page depuis
        la fiche, et son fil d'ariane donnait le nom technique du modèle suivi
        de l'identifiant. Le test vérifie les deux choses qui comptent — que
        le nom du modèle a disparu, et que ce qui le remplace désigne
        réellement la ligne — plutôt qu'une chaîne exacte, qui figerait une
        mise en forme sans rien prouver.
        """
        control = self._make_control()
        line = self._add_line(control)
        libelle = line.display_name
        self.assertNotIn("wms.reception.control.line", libelle)
        self.assertIn(control.name, libelle)
        self.assertIn(line.pallet_id.name, libelle)

    # ------------------------------------------------------------------
    # Réception guidée (2026-09-23) : la fiche dit l'étape suivante.
    # ------------------------------------------------------------------
    def test_the_reception_says_what_comes_next(self):
        picking = self._make_picking()
        self.assertEqual(picking.wms_reception_next_step, "control")
        self.assertEqual(picking.wms_reception_control_count, 0)
        control = self._make_control(picking)
        picking.invalidate_recordset(
            ["wms_reception_next_step", "wms_reception_control_count"]
        )
        # Fiche ouverte sur une réception en brouillon : la marquer à faire
        # d'abord (recette client du 29 octobre 2026), puis terminer la fiche.
        self.assertEqual(picking.wms_reception_next_step, "make_ready")
        picking.action_confirm()
        self.assertEqual(picking.wms_reception_next_step, "finish_control")
        self.assertEqual(picking.wms_reception_control_count, 1)
        self.assertEqual(
            picking.action_wms_control_reception()["res_id"], control.id
        )

    def test_a_reception_without_listing_is_not_promised_its_pallets(self):
        """Une réception saisie à la main (arrivage non annoncé) n'a pas de
        listing : son bandeau ne promet pas une fiche remplie des palettes
        annoncées, puisqu'elle s'ouvre vide."""
        picking = self._make_picking()
        self.assertEqual(picking.wms_reception_stage, "announced")
        self.assertEqual(picking.wms_reception_next_step, "control")
        self.assertFalse(picking.wms_reception_listing_id)
        arch = etree.fromstring(
            self.env["stock.picking"].get_view(view_type="form")["arch"]
        )
        banner = arch.xpath(
            "//div[@role='status'][@invisible=\"wms_reception_next_step != 'control'\"]"
        )
        self.assertEqual(len(banner), 1)

        def shown(listing_id):
            return " ".join(
                " ".join("".join(span.itertext()).split())
                for span in banner[0].iter("span")
                if not safe_eval(
                    span.get("invisible") or "False",
                    {"wms_reception_listing_id": listing_id},
                )
            )

        promise = "remplie des palettes annoncées par le listing"
        self.assertNotIn(promise, shown(picking.wms_reception_listing_id.id))
        self.assertIn("s'ouvre vide", shown(picking.wms_reception_listing_id.id))
        self.assertIn(promise, shown(1))
        self.assertNotIn("s'ouvre vide", shown(1))

    def test_the_reception_form_guides_and_hides_dead_ends(self):
        arch = etree.fromstring(
            self.env["stock.picking"].get_view(view_type="form")["arch"]
        )
        self.assertTrue(
            arch.xpath("//header/button[@name='action_wms_control_reception']")
        )
        box = "//div[@name='button_box']/button[@name='%s']"
        self.assertTrue(arch.xpath(box % "action_wms_open_reception_controls"))
        self.assertTrue(arch.xpath(box % "action_wms_open_reception_listing"))
        self.assertTrue(
            arch.xpath("//div[@role='status'][contains(@invisible, 'wms_reception_next_step')]")
        )
        for button in arch.xpath("//header/button[@name='button_validate']"):
            self.assertIn("wms_reception_control_count", button.get("invisible"))
        confirm = arch.xpath("//header/button[@name='action_confirm']")[0]
        self.assertIn("move_ids", confirm.get("invisible"))

    # ------------------------------------------------------------------
    # Décisions du 9 octobre 2026 : l'arrivée nomme le transporteur et le
    # chauffeur ; chaque choix d'emplacement laisse sa trace au fil de la fiche.
    # ------------------------------------------------------------------

    def _sheet_messages(self, control):
        """Tous les messages du fil de la fiche, quel qu'en soit le type."""
        return self.env["mail.message"].search(
            [("model", "=", control._name), ("res_id", "=", control.id)]
        )

    def _line_with_three_proposals(self, control):
        line = self._add_line(control)
        candidates = [
            self._make_compatible_location("Trace %s" % rank) for rank in (1, 2, 3)
        ]
        line.write(
            line._wms_suggestion_values(self._StubEngine, line.pallet_id, candidates)
        )
        return line, candidates

    @staticmethod
    def _chosen(line, location):
        """Ce que dit la trace d'un choix d'emplacement pour la ligne."""
        return "Location chosen for pallet %s: %s" % (
            line.pallet_id.display_name,
            location.display_name,
        )

    def _assert_location_trace(self, messages, author, headline, candidates):
        """Un seul message, de l'utilisateur qui agit, qui dit ce qui a changé
        (``headline``) et rappelle chacune des propositions avec sa capacité.
        Rend le corps du message."""
        self.assertEqual(len(messages), 1, "un changement, une trace")
        self.assertEqual(messages.author_id, author, "qui")
        self.assertTrue(messages.date, "quand")
        body = str(messages.body)
        self.assertIn(headline, body)
        for rank, location in enumerate(candidates, start=1):
            self.assertIn(
                "Proposal %s: %s (capacite de %s)"
                % (rank, location.display_name, location.name),
                body,
            )
        return body

    def test_arrival_requires_a_carrier_and_keeps_the_driver(self):
        """Le transporteur est exigé à l'arrivée, le chauffeur noté s'il est
        connu ; la fiche les garde et les montre."""
        picking = self._make_picking()
        carrier = self.env["res.partner"].create({"name": "Transports Atlas"})
        action = picking.action_wms_register_arrival()
        arrival = Form(self.env[action["res_model"]].with_context(**action["context"]))
        arrival.truck_plate = "12345-A-6"
        arrival.driver_name = "Karim Benali"
        with self.assertRaisesRegex(AssertionError, "carrier_id"):
            arrival.save()
        with mute_logger("odoo.sql_db"), self.assertRaises(IntegrityError):
            self.env["wms.reception.arrival"].create(
                {"picking_id": picking.id, "truck_plate": "12345-A-6"}
            )
        self.assertFalse(picking.wms_reception_control_ids)

        arrival.carrier_id = carrier
        arrival.save().action_register()
        control = picking.wms_reception_control_ids
        self.assertEqual(control.carrier_id, carrier)
        self.assertEqual(control.driver_name, "Karim Benali")
        form_view = self.env.ref("wms_reception_control.wms_reception_control_form")
        arch = etree.fromstring(
            self.env["wms.reception.control"].get_view(form_view.id, "form")["arch"]
        )
        for name in ("carrier_id", "driver_name"):
            self.assertTrue(arch.xpath("//field[@name='%s']" % name), name)

    def test_choosing_a_suggestion_leaves_one_trace(self):
        """Qui, quand, parmi quelles propositions, lequel : l'auteur et la date
        du message, son corps pour le reste."""
        control = self._make_control()
        line, candidates = self._line_with_three_proposals(control)
        storekeeper = self.env["res.users"].create(
            {
                "name": "Magasinier Trace",
                "login": "task113_storekeeper",
                "group_ids": [(6, 0, self.env.ref("stock.group_stock_user").ids)],
            }
        )
        before = self._sheet_messages(control)
        line.with_user(storekeeper).action_choose_suggestion_2()
        self._assert_location_trace(
            self._sheet_messages(control) - before,
            storekeeper.partner_id,
            self._chosen(line, candidates[1]),
            candidates,
        )

    def test_setting_the_location_by_hand_leaves_one_trace(self):
        """Saisi à la main dans la fiche, retiré, ou posé sur une ligne
        nouvelle : l'emplacement laisse la même trace qu'une proposition."""
        control = self._make_control()
        line, candidates = self._line_with_three_proposals(control)
        by_hand = self._make_compatible_location("Saisie manuelle")

        before = self._sheet_messages(control)
        with Form(control) as sheet:
            with sheet.line_ids.edit(0) as row:
                row.validated_location_id = by_hand
        self._assert_location_trace(
            self._sheet_messages(control) - before,
            self.env.user.partner_id,
            self._chosen(line, by_hand),
            candidates,
        )

        before = self._sheet_messages(control)
        line.write({"validated_location_id": False})
        trace = self._sheet_messages(control) - before
        self.assertEqual(len(trace), 1)
        self.assertIn(
            "Chosen location removed for pallet %s." % line.pallet_id.display_name,
            str(trace.body),
        )

        before = self._sheet_messages(control)
        other = self._add_line(control, location=by_hand)
        trace = self._sheet_messages(control) - before
        self.assertEqual(len(trace), 1)
        self.assertIn(
            "Location chosen for pallet %s: %s"
            % (other.pallet_id.display_name, by_hand.display_name),
            str(trace.body),
        )
        self.assertIn("No proposal.", str(trace.body))

    def test_no_trace_when_the_chosen_location_does_not_change(self):
        """Ni un choix répété, ni l'écriture d'autres champs ou de nouvelles
        propositions ne laissent de trace : seul un changement en laisse une."""
        control = self._make_control()
        line, candidates = self._line_with_three_proposals(control)
        before = self._sheet_messages(control)
        line.action_choose_suggestion_1()
        self.assertEqual(len(self._sheet_messages(control) - before), 1)

        before = self._sheet_messages(control)
        line.action_choose_suggestion_1()
        line.write({"validated_location_id": candidates[0].id})
        line.write({"carton_qty": 9, "observation": "Film abîmé"})
        line.write(
            line._wms_suggestion_values(
                self._StubEngine, line.pallet_id, list(reversed(candidates))
            )
        )
        self.assertFalse(self._sheet_messages(control) - before)
        self.assertEqual(line.validated_location_id, candidates[0])

    def test_moving_a_line_to_another_sheet_leaves_one_trace(self):
        """Une ligne qui change de fiche avec son emplacement retenu y arrive
        avec sa trace : la fiche d'où elle vient, l'emplacement déjà choisi
        là-bas et les propositions, sans faire passer le déplacement pour un
        choix. Un déplacement qui change aussi l'emplacement est un choix, qui
        nomme la fiche d'origine. Réécrire la même fiche, ou déplacer une ligne
        sans emplacement retenu, ne laisse rien."""
        source = self._make_control()
        line, candidates = self._line_with_three_proposals(source)
        line.action_choose_suggestion_3()
        unplaced = self._add_line(source)
        target = self._make_control()

        def both_sheets_messages():
            return self._sheet_messages(source) | self._sheet_messages(target)

        def moved_from(origin):
            return (
                "Pallet %s moved from control sheet %s, where its location had "
                "already been chosen: %s"
                % (
                    line.pallet_id.display_name,
                    origin.display_name,
                    candidates[2].display_name,
                )
            )

        before = both_sheets_messages()
        line.write({"control_id": target.id})
        trace = both_sheets_messages() - before
        body = self._assert_location_trace(
            trace, self.env.user.partner_id, moved_from(source), candidates
        )
        self.assertEqual(trace.res_id, target.id, "la trace suit la ligne")
        self.assertNotIn("Location chosen", body, "déplacer n'est pas choisir")

        before = both_sheets_messages()
        line.write({"control_id": target.id})
        unplaced.write({"control_id": target.id})
        self.assertFalse(both_sheets_messages() - before)

        # Rattachée par la liste de l'autre fiche (import, API) : même trace.
        before = both_sheets_messages()
        source.write({"line_ids": [(4, line.id)]})
        trace = both_sheets_messages() - before
        body = self._assert_location_trace(
            trace, self.env.user.partner_id, moved_from(target), candidates
        )
        self.assertEqual(trace.res_id, source.id)
        self.assertNotIn("Location chosen", body)

        before = both_sheets_messages()
        line.write({"control_id": target.id, "validated_location_id": candidates[0].id})
        trace = both_sheets_messages() - before
        body = self._assert_location_trace(
            trace,
            self.env.user.partner_id,
            self._chosen(line, candidates[0]),
            candidates,
        )
        self.assertEqual(trace.res_id, target.id)
        self.assertIn("Line moved from control sheet %s." % source.display_name, body)

    def test_replacing_the_pallet_of_a_placed_line_leaves_one_trace(self):
        """Une autre palette mise sur une ligne dont l'emplacement est déjà
        choisi y prend cet emplacement : la trace nomme la nouvelle palette,
        celle qu'elle remplace, l'emplacement et les propositions, sans faire
        passer le changement pour un choix. Changer aussi l'emplacement ne
        laisse qu'un message ; réécrire la même palette, aucun."""
        control = self._make_control()
        line, candidates = self._line_with_three_proposals(control)
        line.action_choose_suggestion_2()
        first, second, third = (
            line.pallet_id,
            self._make_pallet(),
            self._make_pallet(),
        )

        before = self._sheet_messages(control)
        line.write({"pallet_id": second.id})
        body = self._assert_location_trace(
            self._sheet_messages(control) - before,
            self.env.user.partner_id,
            "Pallet %s replaces pallet %s on this line, whose location had "
            "already been chosen: %s"
            % (
                second.display_name,
                first.display_name,
                candidates[1].display_name,
            ),
            candidates,
        )
        self.assertNotIn("Location chosen", body, "changer de palette n'est pas choisir")

        before = self._sheet_messages(control)
        line.write({"pallet_id": second.id})
        self.assertFalse(self._sheet_messages(control) - before)

        before = self._sheet_messages(control)
        line.write({"pallet_id": third.id, "validated_location_id": candidates[0].id})
        body = self._assert_location_trace(
            self._sheet_messages(control) - before,
            self.env.user.partner_id,
            self._chosen(line, candidates[0]),
            candidates,
        )
        self.assertIn("This line previously held pallet %s." % second.display_name, body)

    # ------------------------------------------------------------------
    # Les marchandises annoncées gardent leur palette
    # ------------------------------------------------------------------
    def _announced_line(self):
        """Une fiche liée à son listing, et la ligne de sa palette annoncée."""
        announced = self._make_pallet()
        listing = self._make_listing(announced)
        control = self._make_control(listing=listing)
        return control, self._add_line(control, pallet=announced)

    def _stock_user(self, login, manager=False):
        group = "stock.group_stock_manager" if manager else "stock.group_stock_user"
        return self.env["res.users"].create(
            {
                "name": login,
                "login": login,
                "group_ids": [(6, 0, self.env.ref(group).ids)],
            }
        )

    def test_announced_pallet_cannot_be_swapped_by_a_storekeeper(self):
        """Mettre une autre palette sur la ligne d'une palette annoncée ferait
        passer ses marchandises sur une palette inconnue du listing."""
        control, line = self._announced_line()
        announced, fresh = line.pallet_id, self._make_pallet()
        storekeeper = self._stock_user("announced_swap_storekeeper")
        with self.assertRaisesRegex(AccessError, "announced on the listing"):
            line.with_user(storekeeper).write({"pallet_id": fresh.id})
        self.assertEqual(line.pallet_id, announced)
        # Réécrire la même palette, ou corriger le reste de la ligne, reste permis.
        line.with_user(storekeeper).write(
            {"pallet_id": announced.id, "carton_qty": 8}
        )
        self.assertEqual(line.carton_qty, 8)
        self.assertEqual(control.line_ids, line)

    def test_announced_pallet_swap_stays_open_to_a_stock_manager(self):
        _control, line = self._announced_line()
        fresh = self._make_pallet()
        manager = self._stock_user("announced_swap_manager", manager=True)
        line.with_user(manager).write({"pallet_id": fresh.id})
        self.assertEqual(line.pallet_id, fresh)

    def test_unannounced_pallet_swap_and_extra_pallet_stay_open(self):
        """Hors annonce, le magasinier change la palette d'une ligne ; sur une
        réception annoncée, il ajoute une palette en plus du listing."""
        control, _line = self._announced_line()
        storekeeper = self._stock_user("announced_extra_storekeeper")
        extra = (
            self.env["wms.reception.control.line"]
            .with_user(storekeeper)
            .create(
                {
                    "control_id": control.id,
                    "pallet_id": self._make_pallet().id,
                    "product_id": self.product.id,
                    "uom_id": self.product.uom_id.id,
                    "carton_qty": 5,
                    "quantity": 5,
                }
            )
        )
        other = self._make_pallet()
        extra.with_user(storekeeper).write({"pallet_id": other.id})
        self.assertEqual(extra.pallet_id, other)
        self.assertEqual(len(control.line_ids), 2)
