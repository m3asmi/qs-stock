# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

"""La proposition d'emplacement se fait au rangement, pas à l'import.

Calculée à la confirmation du listing, elle serait un instantané périmé à
l'arrivée du camion ; et le seul champ où l'écrire,
`wms_suggested_location_id`, est calculé : le moteur tournait une fois par
palette et son résultat était jeté. Le bouton « Suggérer » de la ligne de
contrôle reste le seul déclencheur.

Le test vit ici et non dans `wms_reception_listing` : c'est
`wms_reception_control` qui appelle le moteur, quand `wms_location_engine` est
installé ; sans lui, le test est sauté.
"""

from datetime import date
from unittest.mock import patch

from odoo.tests.common import tagged

from odoo.addons.wms_reception_listing.tests.common import (
    ReceptionListingCase,
    make_xlsx,
)


@tagged("post_install", "-at_install")
class TestNoSuggestionAtImport(ReceptionListingCase):
    def test_confirmation_does_not_query_the_location_engine(self):
        if "wms.location.engine" not in self.env:
            self.skipTest("wms_location_engine absent de cette installation")
        rows = [
            ["client_ref", "product_ref", "designation", "quantity",
             "pallet_ref", "cartons/palette", "lot", "dlc"],
            ["CLI-SUG-1", "PA-001", "Produit A", 10, "PAL-SUG-1", 10,
             "LOT-SUG-1", date(2027, 1, 1)],
        ]
        listing = self._import(make_xlsx(rows), "suggestion.xlsx")
        self.assertEqual(listing.rejected_count, 0, "le fichier doit être accepté")
        engine_class = type(self.env["wms.location.engine"])
        with patch.object(engine_class, "suggest_locations") as suggest:
            listing.action_confirm()
        self.assertTrue(listing.picking_id, "la confirmation a bien eu lieu")
        suggest.assert_not_called()
