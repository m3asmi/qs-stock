# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Une dérogation se crée par l'assistant seul (fiche B.5 du guide client).

Recette client du 05/11/2026 : « Nouveau » sur la liste des dérogations ouvrait
une fiche qui ne s'enregistrait jamais (demandeur et horodatage en lecture
seule, vides), avec déjà l'état « Active » et le bouton « Planifier le
transfert correctif ». Le cariste, qui ne fait que demander, se voit refuser
« Confirmer (deux mains) » par un message qui nomme le groupe par son libellé.
"""
from odoo.exceptions import AccessError
from odoo.tests.common import new_test_user, tagged

from .test_zone_derogation import TestZoneDerogationBase

VIEWS = (
    "wms_zone_constraint.view_wms_zone_derogation_list",
    "wms_zone_constraint.view_wms_zone_derogation_form",
)


@tagged("at_install", "-post_install")
class TestZoneDerogationCreateByWizard(TestZoneDerogationBase):
    def test_derogation_views_offer_no_new(self):
        for xmlid in VIEWS:
            arch = self.env.ref(xmlid)._get_combined_arch()
            self.assertEqual(arch.get("create"), "0", xmlid)

    def test_cariste_request_goes_through_wizard_and_cannot_confirm(self):
        wizard = (
            self.env["wms.zone.derogation.wizard"]
            .with_user(self.user_cariste)
            .create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "Chambre froide pleine, arbitrage du jour.",
                }
            )
        )
        action = wizard.action_confirm()
        derogation = self.env["wms.zone.derogation"].browse(action["res_id"])
        self.assertEqual(derogation.user_id, self.user_cariste)
        self.assertEqual(derogation.state, "draft")

        other_cariste = new_test_user(
            self.env, login="wms_derog_autre_cariste", groups="wms_security.group_cariste"
        )
        label = self.env.ref("wms_security.group_derogation_authorize").name
        with self.assertRaises(AccessError) as refusal:
            derogation.with_user(other_cariste).action_confirm()
        self.assertEqual(
            refusal.exception.args[0],
            f"Seul un porteur du groupe « {label} » peut confirmer une dérogation.",
        )
        self.assertEqual(derogation.state, "draft")
