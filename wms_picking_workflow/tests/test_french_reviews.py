# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les demandes d'approbation se lisent en français (recette client du 24 octobre
2026, A.8) : le nom des paliers livrés et la date d'approbation, au format de
la langue du lecteur et non au format ISO.

Les noms anglais vus en recette venaient des copies de paliers qu'une
couche client faisait pour sa société, sans traduction ; les paliers livrés ici
sont traduits.
"""
from datetime import datetime

from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestFrenchReviews(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["base_tier_validation", "wms_picking_workflow"], ["fr_FR"]
        )

    def test_shipped_tiers_named_in_french(self):
        names = {
            "tier_def_incoming_n2": "Validation de la réception",
            "tier_def_incoming_n3": "Validation finale de la réception",
            "tier_def_outgoing_n2": "Validation de l'expédition",
        }
        for xmlid, french in names.items():
            tier = self.env.ref("wms_picking_workflow.%s" % xmlid)
            self.assertEqual(tier.with_context(lang="fr_FR").name, french)

    def test_review_date_in_reader_language(self):
        tier = self.env.ref("wms_picking_workflow.tier_def_incoming_n2")
        review = self.env["tier.review"].new(
            {"definition_id": tier.id, "reviewed_date": datetime(2026, 10, 24, 14, 32, 5)}
        )
        # Fuseau sans heure d'été : l'heure locale du lecteur, UTC+9.
        french = review.with_context(lang="fr_FR", tz="Asia/Tokyo")
        self.assertEqual(french.reviewed_formated_date, "24/10/2026 23:32")
        self.assertEqual(french.name, "Validation de la réception")
        english = review.with_context(lang="en_US", tz="UTC")
        self.assertEqual(english.reviewed_formated_date, "10/24/2026 02:32 PM")
        self.assertFalse(
            self.env["tier.review"].new({"definition_id": tier.id}).reviewed_formated_date
        )

    def test_todo_by_in_reader_language(self):
        # Recette client du 25 octobre 2026, A.8 : « À faire par » restait
        # « Groupe Reception validation », figé à la demande dans la langue
        # de celui qui l'avait faite.
        tier = self.env.ref("wms_picking_workflow.tier_def_incoming_n2")
        group = tier.reviewer_group_id
        review = self.env["tier.review"].create(
            {"definition_id": tier.id, "model": "stock.picking", "res_id": 1}
        )
        english = review.with_context(lang="en_US")
        self.assertEqual(english.todo_by, "Group %s" % group.with_context(lang="en_US").name)
        french = review.with_context(lang="fr_FR")
        self.assertEqual(
            french.todo_by, "Groupe %s" % group.with_context(lang="fr_FR").name
        )
        self.assertNotEqual(french.todo_by, english.todo_by)
