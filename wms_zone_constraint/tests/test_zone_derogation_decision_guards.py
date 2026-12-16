# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Ce qu'un coordinateur a décidé ne se réécrit pas par un write() direct.

Deux contournements relevés par la sonde des droits (2026-10-21), joués en
utilisateurs réels, jamais en sudo :
- le demandeur vidait ``corrective_move_id`` d'une dérogation régularisée, et
  le signalement (``is_flagged``) tombait sans qu'aucun transfert correctif
  n'ait été validé ;
- le demandeur réécrivait la justification d'une dérogation déjà confirmée
  par un coordinateur.
"""
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user

from ..models import wms_zone_derogation as derogation_module
from .test_zone_derogation import TestZoneDerogationBase


class TestZoneDerogationDecisionGuards(TestZoneDerogationBase):
    def _corrective_move(self, derog):
        return self.env["stock.move"].create(
            {
                "product_id": self.product_fish.id,
                "product_uom_qty": 1.0,
                "uom_id": self.product_fish.uom_id.id,
                "location_id": self.loc_zone_produce.id,
                "location_dest_id": self.loc_compatible.id,
                "company_id": derog.company_id.id,
            }
        )

    def test_01_le_demandeur_ne_retire_pas_le_transfert_correctif(self):
        derog = self.env["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Chambre compatible pleine cette nuit.",
            }
        )
        self.assertEqual(derog.state, "active")
        derog.with_context(
            wms_zone_derogation_internal_write=derogation_module._INTERNAL_WRITE
        ).write({"state": "regularized", "corrective_move_id": self._corrective_move(derog).id})
        self.assertTrue(derog.is_flagged)

        with self.assertRaises((AccessError, UserError, ValidationError)):
            derog.with_user(self.user_cariste).write({"corrective_move_id": False})
        derog.invalidate_recordset()
        self.assertTrue(derog.corrective_move_id)
        self.assertTrue(
            derog.is_flagged,
            "le signalement ne tombe qu'à la validation du transfert correctif",
        )

    def test_02_justification_figee_une_fois_confirmee(self):
        derog = (
            self.env["wms.zone.derogation"]
            .with_user(self.user_cariste)
            .create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "Deux jours seulement, chambre froide en réparation.",
                }
            )
        )
        self.assertEqual(derog.state, "draft")
        # En brouillon, le demandeur peut encore préciser sa demande.
        derog.with_user(self.user_cariste).write(
            {"justification": "Deux jours, chambre froide n°2 en réparation."}
        )
        derog.with_user(self.user_coordinateur).action_confirm()
        self.assertEqual(derog.state, "active")

        with self.assertRaises((AccessError, UserError, ValidationError)):
            derog.with_user(self.user_cariste).write(
                {"justification": "Indéfiniment, sans raison."}
            )
        derog.invalidate_recordset()
        self.assertEqual(
            derog.justification, "Deux jours, chambre froide n°2 en réparation."
        )

    def _create_guard_targets(self):
        """A value for each field a derogation is born without."""
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        picking = self.env["stock.picking"].create(
            {"picking_type_id": warehouse.int_type_id.id}
        )
        move = self.env["stock.move"].create(
            {
                "product_id": self.product_fish.id,
                "product_uom_qty": 1.0,
                "uom_id": self.product_fish.uom_id.id,
                "location_id": self.loc_zone_produce.id,
                "location_dest_id": self.loc_compatible.id,
                "company_id": self.env.company.id,
            }
        )
        return {
            "confirmed_by_id": self.user_coordinateur.id,
            "confirmed_datetime": fields.Datetime.now(),
            "corrective_move_id": move.id,
            "corrective_picking_id": picking.id,
        }

    def test_03_born_without_confirmation_nor_corrective_transfer_by_values(self):
        """I1: the creator does not set the confirmation or the corrective
        transfer through the create values."""
        Derogation = self.env["wms.zone.derogation"].with_user(self.user_authorize)
        for field_name, value in self._create_guard_targets().items():
            with self.subTest(field=field_name), self.assertRaises(ValidationError):
                Derogation.create(
                    {
                        "product_id": self.product_fish.id,
                        "location_id": self.loc_zone_produce.id,
                        "justification": "Chambre compatible pleine.",
                        field_name: value,
                    }
                )

    def test_04_born_without_confirmation_nor_corrective_transfer_by_context(self):
        """I1: the ``default_<field>`` keys of the caller's context are ignored."""
        targets = self._create_guard_targets()
        derog = (
            self.env["wms.zone.derogation"]
            .with_user(self.user_authorize)
            .with_context(**{"default_" + name: value for name, value in targets.items()})
            .create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "Chambre compatible pleine.",
                }
            )
        )
        self.assertEqual(derog.state, "active")
        for field_name in targets:
            with self.subTest(field=field_name):
                self.assertFalse(derog[field_name])

    def test_06_born_without_confirmation_nor_corrective_transfer_by_user_default(self):
        """I1: a personal default (``ir.default``), which any internal user may
        set for himself, does not fill these fields either."""
        targets = self._create_guard_targets()
        Default = self.env["ir.default"].with_user(self.user_authorize)
        for field_name, value in targets.items():
            Default.set("wms.zone.derogation", field_name, value, user_id=True)
        derog = (
            self.env["wms.zone.derogation"]
            .with_user(self.user_authorize)
            .create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "Chambre compatible pleine.",
                }
            )
        )
        for field_name in targets:
            with self.subTest(field=field_name):
                self.assertFalse(derog[field_name])

    def test_05_two_hands_read_on_the_derogation_company(self):
        """I2: the two-signature regime is the one of the company the derogation
        is created for, not the user's current company."""
        company_a = self.env.company
        company_a.wms_derogation_two_hands = False
        company_b = self.env["res.company"].create(
            {"name": "Société B (dérogation)", "wms_derogation_two_hands": True}
        )
        loc_b = self.env["stock.location"].create(
            {
                "name": "Zone Produce B (derogation)",
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": self.cat_produce.id,
                "company_id": company_b.id,
            }
        )
        user = new_test_user(
            self.env,
            login="wms_derog_authorize_a_b",
            groups="stock.group_stock_user,wms_security.group_derogation_authorize",
            company_id=company_a.id,
            company_ids=[Command.set((company_a | company_b).ids)],
        )
        Derogation = (
            self.env["wms.zone.derogation"]
            .with_user(user)
            .with_context(allowed_company_ids=[company_a.id, company_b.id])
        )
        self.assertEqual(Derogation.env.company, company_a)
        derog_b = Derogation.create(
            {
                "product_id": self.product_fish.id,
                "location_id": loc_b.id,
                "company_id": company_b.id,
                "justification": "Chambre compatible pleine en B.",
            }
        )
        self.assertEqual(derog_b.company_id, company_b)
        self.assertEqual(derog_b.state, "draft")
        # The current company keeps its own regime.
        derog_a = Derogation.create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Chambre compatible pleine en A.",
            }
        )
        self.assertEqual(derog_a.state, "active")
