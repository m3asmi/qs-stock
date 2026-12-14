# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""R2 — l'étape métier de la réception et l'arrivée du camion.

Spécification validée le 2026-09-23 (tasks/spec_circuit_reception.md,
invariants 6 et 7) : une réception entrante se lit Annoncée → À quai →
À approuver → Reçue (Annulée à part), et « Enregistrer l'arrivée » crée une
seule fiche de contrôle, rattachée et pré-remplie.
"""

from datetime import date, datetime

from lxml import etree

from odoo.tests import Form, tagged

from odoo.addons.wms_reception_listing.tests.common import (
    ReceptionListingCase,
    make_xlsx,
)

HEADER = [
    "client_ref", "product_ref", "designation", "quantity", "pallet_ref",
    "cartons/palette", "lot", "dlc", "valeur declaree",
]


@tagged("post_install", "-at_install")
class TestReceptionStage(ReceptionListingCase):
    def setUp(self):
        super().setUp()
        if not self.reviewers:
            self.skipTest("wms_picking_workflow is optional in reduced configuration")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.carrier = cls.env["res.partner"].create({"name": "R2 Transporteur"})
        cls.reviewers = []
        if not cls.env.ref(
            "wms_picking_workflow.group_n2_chef_entrepot", raise_if_not_found=False
        ):
            # Installation réduite à ce module et à ses dépendances : sans
            # `wms_picking_workflow`, aucune réception ne se valide.
            return
        (cls.product_a | cls.product_b).write({"tracking": "lot"})
        cls.reviewers = [
            cls._reviewer("N2", "group_n2_chef_entrepot", False),
            cls._reviewer("N3", "group_n3_resp_logistique", True),
        ]

    @classmethod
    def _reviewer(cls, name, group_name, manager):
        stock_group = cls.env.ref(
            "stock.group_stock_manager" if manager else "stock.group_stock_user"
        )
        tier_group = cls.env.ref("wms_picking_workflow.%s" % group_name)
        return cls.env["res.users"].create(
            {
                "name": "R2 %s" % name,
                "login": "r2_reviewer_%s" % name.lower(),
                "group_ids": [(6, 0, (stock_group | tier_group).ids)],
            }
        )

    def _announced(self):
        rows = [
            HEADER,
            ["R2-1", "PA-001", "Produit A", 60, "PAL-R2-1", 60, "L-A2", date(2027, 3, 31), 1000],
            ["R2-2", "PB-002", "Produit B", 48, "PAL-R2-2", 48, "L-B2", date(2027, 2, 28), 800],
        ]
        listing = self._import(make_xlsx(rows), "r2.xlsx")
        listing.action_confirm()
        return listing.picking_id

    def _register_arrival(self, picking, plate="12345-A-6"):
        action = picking.action_wms_register_arrival()
        self.assertEqual(action["res_model"], "wms.reception.arrival")
        form = Form(self.env["wms.reception.arrival"].with_context(**action["context"]))
        form.truck_plate = plate
        # Le transporteur est exigé à l'arrivée (décision du 9 octobre 2026).
        form.carrier_id = self.carrier
        form.arrival_datetime = datetime(2026, 9, 23, 8, 0)
        return form.save().action_register()

    def _stage(self, picking):
        # Sans invalidation : l'étape doit suivre par ses seules dépendances.
        return picking.wms_reception_stage

    def test_stage_follows_the_reception(self):
        picking = self._announced()
        self.assertEqual(self._stage(picking), "announced")
        self.assertEqual(picking.wms_reception_next_step, "control")

        self._register_arrival(picking)
        self.assertEqual(self._stage(picking), "at_dock")
        self.assertEqual(picking.wms_reception_next_step, "finish_control")

        picking.with_user(self.reviewers[0]).request_validation()
        self.assertEqual(self._stage(picking), "to_approve")
        # Le bandeau suit le circuit (recette client du 24 octobre 2026).
        self.assertEqual(picking.wms_reception_next_step, "await_approval")
        for reviewer in self.reviewers:
            picking.with_user(reviewer).validate_tier()
        self.assertEqual(self._stage(picking), "to_approve")
        # Comme l'écran, qui relit la réception à chaque ouverture.
        picking.invalidate_recordset(["validation_status", "wms_reception_next_step"])
        self.assertEqual(picking.wms_reception_next_step, "validate")

        picking.invalidate_recordset(["validation_status", "validated"])
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(self._stage(picking), "received")
        self.assertFalse(picking.wms_reception_next_step)

    def test_refused_approval_goes_back_to_dock(self):
        picking = self._announced()
        self._register_arrival(picking)
        picking.with_user(self.reviewers[0]).request_validation()
        action = picking.with_user(self.reviewers[0]).reject_tier()
        self.env["comment.wizard"].with_user(self.reviewers[0]).create(
            {
                "res_model": "stock.picking",
                "res_id": picking.id,
                "review_ids": [(6, 0, action["context"]["default_review_ids"])],
                "validate_reject": "reject",
                "comment": "Contrôle de réception à reprendre",
            }
        ).add_comment()
        picking.invalidate_recordset(["validation_status"])
        self.assertEqual(picking.validation_status, "rejected")
        self.assertEqual(self._stage(picking), "at_dock")

    def test_cancelled_reception(self):
        picking = self._announced()
        picking.action_cancel()
        self.assertEqual(self._stage(picking), "cancelled")
        self.assertFalse(picking.wms_reception_next_step)

    def test_arrival_creates_one_prefilled_sheet(self):
        picking = self._announced()
        action = self._register_arrival(picking, plate="99999-B-1")
        control = picking.wms_reception_control_ids
        self.assertEqual(len(control), 1)
        self.assertEqual(action["res_id"], control.id, "la fiche s'ouvre")
        self.assertEqual(control.truck_plate, "99999-B-1")
        self.assertEqual(control.carrier_id, self.carrier)
        self.assertEqual(control.arrival_datetime, datetime(2026, 9, 23, 8, 0))
        self.assertEqual(control.listing_id.picking_id, picking)
        self.assertEqual(len(control.line_ids), 2, "une ligne par palette annoncée")
        self.assertEqual(sorted(control.line_ids.mapped("carton_qty")), [48, 60])

        # Un second clic rouvre la fiche, sans en créer une seconde.
        again = picking.action_wms_register_arrival()
        self.assertEqual(again["res_model"], "wms.reception.control")
        self.assertEqual(again["res_id"], control.id)
        self.assertEqual(len(picking.wms_reception_control_ids), 1)

    def test_statusbar_shows_the_stage_on_receptions(self):
        arch = etree.fromstring(
            self.env["stock.picking"].get_view(view_type="form")["arch"]
        )
        header = arch.xpath("//header")[0]
        stage_bars = header.xpath("field[@name='wms_reception_stage'][@widget='statusbar']")
        self.assertTrue(stage_bars)
        # Le statut natif d'une réception entrante est masqué.
        self.assertTrue(header.xpath("field[@name='state'][@invisible='True']"))
        self.assertTrue(header.xpath("button[@name='action_wms_register_arrival']"))

    def test_listing_leads_to_its_control_sheet(self):
        """Du listing, on rejoint la fiche de contrôle comme la réception."""
        picking = self._announced()
        listing = self.env["wms.reception.listing"].search(
            [("picking_id", "=", picking.id)]
        )
        self.assertEqual(listing.wms_control_count, 0)
        self._register_arrival(picking)
        listing.invalidate_recordset(["wms_control_count"])
        self.assertEqual(listing.wms_control_count, 1)
        action = listing.action_wms_open_controls()
        controls = self.env[action["res_model"]].search(action["domain"])
        self.assertEqual(controls, picking.wms_reception_control_ids)
        arch = etree.fromstring(
            self.env["wms.reception.listing"].get_view(view_type="form")["arch"]
        )
        self.assertTrue(arch.xpath("//button[@name='action_wms_open_controls']"))
