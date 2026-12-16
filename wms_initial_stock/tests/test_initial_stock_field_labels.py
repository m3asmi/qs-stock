# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestInitialStockFieldLabels(TransactionCase):
    """Odoo avertit au chargement quand deux champs d'un modèle portent le
    même libellé : le code de rejet enregistré a le sien, distinct du motif
    montré à l'écran."""

    def test_rejection_code_has_its_own_label(self):
        fields_map = self.env["wms.initial.stock.import.line"]._fields
        label = fields_map["rejection_reason"].string
        others = [
            name
            for name, field in fields_map.items()
            if name != "rejection_reason" and field.string == label
        ]
        self.assertFalse(others, label)
