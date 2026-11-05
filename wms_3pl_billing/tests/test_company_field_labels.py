# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestCompanyFieldLabels(TransactionCase):
    """Odoo avertit au chargement quand deux champs d'un modèle portent le
    même libellé : l'alias du taux d'assurance que lisent les contrats a le
    sien, distinct du champ qu'il reprend."""

    def test_insurance_rate_alias_has_its_own_label(self):
        fields_map = self.env["res.company"]._fields
        label = fields_map["wms_insurance_rate"].string
        others = [
            name
            for name, field in fields_map.items()
            if name != "wms_insurance_rate" and field.string == label
        ]
        self.assertFalse(others, label)
