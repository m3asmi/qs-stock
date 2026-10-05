# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Suivi de la résidence d'une palette en zone relais.

La palette ``wms.pallet`` dérive sa localisation (``location_id``, related)
de son colis ``stock.package``. On y ajoute deux informations de pilotage des
zones relais :

* ``wms_relay_entered_at`` — horodatage d'entrée dans la zone relais courante,
  géré automatiquement à chaque changement de localisation, jamais saisi ;
* ``wms_relay_since``      — âge (jours entiers) de résidence en zone relais.
  Toujours >= 0 pour une palette en zone relais, 0 hors zone relais
  (INV-096 : l'âge n'est jamais inconnu pour une palette en zone relais).

INV-097 : une sortie de zone relais exige une destination explicite qui n'est
pas elle-même une zone relais. Sans destination, la sortie est refusée.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class WmsPallet(models.Model):
    _inherit = "wms.pallet"

    wms_relay_entered_at = fields.Datetime(
        string="Entré en zone relais le",
        readonly=True,
        copy=False,
        help="Horodatage d'entrée de la palette dans sa zone relais actuelle. "
        "Géré automatiquement à chaque changement de localisation; jamais "
        "saisi. Réinitialisé dès que la palette quitte toute zone relais.",
    )
    wms_relay_since = fields.Integer(
        string="Âge en zone relais (j)",
        compute="_compute_wms_relay_since",
        store=False,
        help="Nombre de jours entiers écoulés depuis l'entrée en zone relais. "
        "Toujours >= 0 pour une palette en zone relais, 0 hors zone "
        "relais (jamais inconnu).",
    )

    # ------------------------------------------------------------------ #
    # Computes
    # ------------------------------------------------------------------ #
    @api.depends("wms_relay_entered_at", "location_id")
    def _compute_wms_relay_since(self):
        today = fields.Date.context_today(self)
        for pallet in self:
            if pallet._wms_is_in_relay_zone() and pallet.wms_relay_entered_at:
                delta = (today - pallet.wms_relay_entered_at.date()).days
                pallet.wms_relay_since = max(int(delta), 0)
            else:
                pallet.wms_relay_since = 0

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _wms_is_in_relay_zone(self):
        """True si la palette est actuellement dans une zone relais."""
        self.ensure_one()
        return bool(self.location_id.wms_is_relay_zone)

    def _wms_sync_relay_entered(self):
        """Synchronise ``wms_relay_entered_at`` avec la localisation réelle.

        Entrée en zone relais → horodate l'entrée (INV-096). Sortie de toute
        zone relais → réinitialise l'âge.
        """
        for pallet in self:
            if pallet._wms_is_in_relay_zone():
                if not pallet.wms_relay_entered_at:
                    pallet.wms_relay_entered_at = fields.Datetime.now()
            elif pallet.wms_relay_entered_at:
                pallet.wms_relay_entered_at = False

    # ------------------------------------------------------------------ #
    # CRUD — garde du suivi de résidence
    # ------------------------------------------------------------------ #
    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._wms_sync_relay_entered()
        return records

    def write(self, vals):
        res = super().write(vals)
        self._wms_sync_relay_entered()
        return res

    # ------------------------------------------------------------------ #
    # Invariant INV-097 : sortie de zone relais avec destination explicite
    # ------------------------------------------------------------------ #
    def wms_action_exit_relay_zone(self, destination_id):
        """Sort une palette de sa zone relais vers une destination explicite.

        Refuse (ValidationError) si la destination est absente ou est
        elle-même une zone relais (INV-097).
        """
        self.ensure_one()
        if not destination_id:
            raise ValidationError(
                _(
                    "Sortie de zone relais impossible pour la palette "
                    "%(pallet)s sans destination. Fournissez un "
                    "emplacement de destination explicite.",
                    pallet=self.display_name,
                )
            )
        dest = self.env["stock.location"].browse(destination_id)
        if dest.wms_is_relay_zone:
            raise ValidationError(
                _(
                    "Impossible de sortir la palette %(pallet)s vers la "
                    "zone relais %(dest)s : la destination de sortie ne "
                    "peut pas être elle-même une zone relais.",
                    pallet=self.display_name,
                    dest=dest.display_name,
                )
            )
        if not self.package_id:
            raise ValidationError(
                _(
                    "La palette %(pallet)s n'a pas de colis attaché : "
                    "impossible de la relocaliser.",
                    pallet=self.display_name,
                )
            )
        old_location = self.location_id
        # Un write de location_id sur le colis relocalise les quants via
        # stock.package.write → quant.move_quants (déplacement colis complet).
        self.package_id.write({"location_id": dest.id})
        self._wms_sync_relay_entered()
        return (old_location, dest)


class StockPackage(models.Model):
    _inherit = "stock.package"

    def write(self, vals):
        res = super().write(vals)
        if "location_id" in vals:
            pallets = self.env["wms.pallet"].search(
                [("package_id", "in", self.ids)]
            )
            if pallets:
                pallets._wms_sync_relay_entered()
        return res
