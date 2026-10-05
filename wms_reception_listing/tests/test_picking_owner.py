# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

"""La réception matérialisée porte le propriétaire du listing.

`partner_id` ne suffit pas. Le cœur d'Odoo n'écrit `owner_id` sur les lignes
de mouvement — et de là sur les quants — que si le transfert lui-même le
porte (`addons/stock/models/stock_picking.py:1269-1271`). Sans lui, le stock
reçu par le parcours normal n'est rattaché à aucun client, et la ségrégation
multi-client par propriétaire — le premier pilier métier du projet — ne
s'applique pas.

Constaté sur la base de recette le 2026-09-20 : WH/IN/00002 et WH/IN/00003, toutes
deux nées d'un listing, avaient `owner_id` vide. Seule WH/IN/00001 le portait,
et uniquement parce que la fiche de contrôle le lui avait propagé après coup.
"""

from datetime import date

from odoo.tests.common import tagged

from .common import ReceptionListingCase, make_xlsx as _make_xlsx


@tagged("post_install", "-at_install")
class TestPickingOwner(ReceptionListingCase):
    """La ségrégation par propriétaire commence à la réception."""

    def _confirm_one_pallet_listing(self):
        # Les en-têtes canoniques des tests existants : le mapping ne
        # normalise pas les accents, « référence client » ne s'apparie pas.
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["CLI-OWN-1", "PA-001", "Produit A", 10, "PAL-OWN-1", 10,
             "LOT-OWN-1", date(2027, 1, 1)],
        ]
        listing = self._import(_make_xlsx(rows), "owner.xlsx")
        self.assertEqual(
            listing.rejected_count, 0, "le fichier de test doit être accepté"
        )
        listing.action_confirm()
        return listing

    def test_the_materialised_reception_carries_the_owner(self):
        listing = self._confirm_one_pallet_listing()
        picking = listing.picking_id
        self.assertTrue(picking, "la confirmation crée la réception")
        if "owner_id" not in picking._fields:
            self.skipTest("stock.picking ne porte pas owner_id ici")
        self.assertEqual(
            picking.owner_id,
            self.owner,
            "sans owner_id sur le transfert, Odoo n'écrit aucun propriétaire "
            "sur les lignes de mouvement, donc aucun sur les quants",
        )

    def test_the_partner_is_still_set(self):
        """`partner_id` reste posé : il porte l'adresse, pas la propriété."""
        listing = self._confirm_one_pallet_listing()
        self.assertEqual(listing.picking_id.partner_id, self.owner)
