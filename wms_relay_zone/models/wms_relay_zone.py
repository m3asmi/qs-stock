# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Zones relais du WMS 3PL.

Cinq zones de passage, à la frontière de l'entreposage physique :

* ``RELAIS-RÉCEPTION``     — palettes fraîchement réceptionnées, en attente de
                             mise en emplacement.
* ``RELAIS-TRANSFERT``     — palettes en cours de transfert entre zones.
* ``QUARANTAINE``          — palettes en attente de validation sanitaire
                             (ONSSA) avant entrée en stock.
* ``DLC-LOT-À-COMPLÉTER``  — palettes dont la DLC / le lot doit être complété
                             avant mise en emplacement.
* ``PALETTES-ENTAMÉES``    — palettes ouvertes / partiellement consommées.

INV-095: une zone relais n'est jamais un emplacement ``bin`` du moteur de
proposition d'emplacement (``wms.location.engine``). Elle n'appartient donc à
aucune zone de stockage structurée — elle est toujours un emplacement interne
autonome, rattaché uniquement au stock parent. Aucune palette relais ne peut
donc être proposée comme cible de rangement.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

RELAY_KINDS = [
    ("reception", "RELAIS-RÉCEPTION"),
    ("transfert", "RELAIS-TRANSFERT"),
    ("quarantaine", "QUARANTAINE"),
    ("dlc-complet", "DLC-LOT-À-COMPLÉTER"),
    ("entame", "PALETTES-ENTAMÉES"),
]


class WmsRelayZone(models.Model):
    """Emplacement « zone relais » (extension de ``stock.location``)."""

    _inherit = "stock.location"

    wms_is_relay_zone = fields.Boolean(
        string="Zone relais",
        default=False,
        help="Marque un emplacement comme zone relais : une zone de passage "
        "hors emplacement de stockage. Une zone relais n'est jamais un "
        "emplacement `bin` et ne peut appartenir à aucune zone de "
        "stockage structurée.",
    )
    wms_relay_kind = fields.Selection(
        RELAY_KINDS,
        string="Type de zone relais",
        help="Finalité de la zone relais parmi les cinq zones.",
    )

    @api.constrains("wms_is_relay_zone", "zone_location_id")
    def _check_relay_zone_not_storage(self):
        """INV-095 — une zone relais n'appartient à aucune zone de stockage."""
        for loc in self:
            if loc.wms_is_relay_zone and loc.zone_location_id:
                raise ValidationError(
                    _(
                        "La zone relais %(location)s ne peut pas "
                        "appartenir à la zone de stockage %(zone)s : une "
                        "zone relais doit rester un emplacement de "
                        "passage autonome, jamais un emplacement `bin` "
                        "proposé par le moteur.",
                        location=loc.display_name,
                        zone=loc.zone_location_id.display_name,
                    )
                )

    def _wms_is_quarantine_area(self):
        """La source d'une sortie est dans une zone relais de quarantaine."""
        if not self:
            return False
        self.ensure_one()
        return bool(
            self.search_count(
                [
                    ("id", "parent_of", self.id),
                    ("wms_is_relay_zone", "=", True),
                    ("wms_relay_kind", "=", "quarantaine"),
                ],
                limit=1,
            )
        )

    @api.model
    def _wms_quarantine_zone_for(self, location):
        """Zone de quarantaine de l'entrepôt d'un emplacement, ou rien.

        Décision du 11 octobre 2026 : une palette non conforme à la réception
        y entre. Plusieurs zones dans l'entrepôt : la première par nom complet.
        """
        warehouse = location.warehouse_id
        if not warehouse:
            return self.browse()
        return self.search(
            [
                ("warehouse_id", "=", warehouse.id),
                ("usage", "=", "internal"),
                ("wms_is_relay_zone", "=", True),
                ("wms_relay_kind", "=", "quarantaine"),
            ],
            order="complete_name, id",
            limit=1,
        )

    @api.constrains("wms_relay_kind")
    def _check_relay_kind_requires_flag(self):
        for loc in self:
            if loc.wms_relay_kind and not loc.wms_is_relay_zone:
                raise ValidationError(
                    _(
                        "L'emplacement %(location)s porte un type de zone "
                        "relais sans être marqué comme zone relais. "
                        "Activez d'abord le marqueur « Zone relais ».",
                        location=loc.display_name,
                    )
                )
