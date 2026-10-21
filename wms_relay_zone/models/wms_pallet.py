# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Suivi de la résidence d'une palette en zone relais.

La palette ``wms.pallet`` dérive sa localisation (``location_id``, related)
de son colis ``stock.package``. On y ajoute deux informations de pilotage des
zones relais :

* ``wms_relay_entered_at`` — horodatage d'entrée dans la zone relais courante,
  géré automatiquement à chaque changement de localisation, jamais saisi ;
* ``wms_relay_since``      — âge (jours entiers) de résidence en zone relais.
  Toujours >= 0 pour une palette en zone relais, 0 hors zone relais
  (INV-096 : l'âge n'est jamais inconnu pour une palette en zone relais).

Une palette quitte une zone relais par un transfert ordinaire de son colis,
qui laisse sa trace de mouvement et passe les contrôles de zone et
d'emplacement ; la synchronisation ci-dessous remet alors son âge à zéro.
"""

from odoo import _, api, fields, models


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
                # Le jour d'entrée dans le même fuseau que le jour courant : son
                # jour UTC vieillissait d'un jour une palette entrée après minuit
                # local dans un fuseau en avance sur UTC.
                entered = fields.Date.context_today(self, pallet.wms_relay_entered_at)
                delta = (today - entered).days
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
        zone relais → réinitialise l'âge et clôt l'activité de stagnation
        ouverte.
        """
        leaving = self.browse()
        for pallet in self:
            if pallet._wms_is_in_relay_zone():
                if not pallet.wms_relay_entered_at:
                    pallet.wms_relay_entered_at = fields.Datetime.now()
            elif pallet.wms_relay_entered_at:
                leaving |= pallet
                pallet.wms_relay_entered_at = False
        if leaving:
            leaving._wms_close_stagnation_activities()

    def _wms_close_stagnation_activities(self):
        """Clôt (fait) les activités de stagnation ouvertes des palettes sorties.

        En superutilisateur : le magasinier qui valide le transfert n'a pas à
        pouvoir écrire l'activité du chef d'entrepôt pour qu'elle se ferme.
        """
        activity_type = self.env.ref(
            "wms_relay_zone.mail_activity_type_relay_stagnation",
            raise_if_not_found=False,
        )
        if not activity_type:
            return
        activities = (
            self.env["mail.activity"]
            .sudo()
            .search(
                [
                    ("res_model", "=", self._name),
                    ("res_id", "in", self.ids),
                    ("activity_type_id", "=", activity_type.id),
                ]
            )
        )
        for activity in activities:
            pallet = self.browse(activity.res_id)
            activity.action_feedback(
                feedback=_(
                    "The pallet left the relay zone for %(location)s.",
                    location=pallet.location_id.display_name or _("no location"),
                )
            )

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
