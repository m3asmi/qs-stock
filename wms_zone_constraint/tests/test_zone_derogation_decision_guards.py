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
from odoo.exceptions import AccessError, UserError, ValidationError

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
