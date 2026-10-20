# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""L'assistant d'ajout de ligne se lit en français.

Le parcours de démonstration du 20 octobre 2026 y montrait « Request »,
« Client Reference » et « Cancel » à un utilisateur francophone : leurs
traductions existaient, mais pour la ligne de demande et le formulaire de la
demande seulement, pas pour l'assistant.
"""
from odoo.tests.common import TransactionCase


class TestLineAddFrench(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["wms_outbound_request"], ["fr_FR"]
        )
        cls.wizard = cls.env["wms.outbound.line.add"].with_context(lang="fr_FR")

    def test_field_labels_are_french(self):
        labels = {
            name: field["string"]
            for name, field in self.wizard.fields_get(
                ["request_id", "client_ref", "quantity"], ["string"]
            ).items()
        }
        self.assertEqual(
            labels,
            {
                "request_id": "Demande",
                "client_ref": "Référence client",
                "quantity": "Quantité (cartons)",
            },
        )

    def test_form_buttons_are_french(self):
        arch = self.wizard.get_view(
            self.env.ref("wms_outbound_request.wms_outbound_line_add_view_form").id
        )["arch"]
        self.assertIn('string="Annuler"', arch)
        self.assertIn('string="Ajouter"', arch)
        self.assertNotIn('string="Cancel"', arch)
