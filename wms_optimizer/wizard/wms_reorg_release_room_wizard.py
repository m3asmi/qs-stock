# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Assistant « libérer une chambre ».

On désigne la chambre à vider ; le plan propose où reloger son contenu,
chaque destination provenant du ``Location proposal engine``
(``wms.location.engine.suggest_locations``), jamais de la chambre visée
elle-même.
"""
from odoo import _, api, fields, models
from odoo.exceptions import UserError


class WmsReorgReleaseRoomWizard(models.TransientModel):
    _name = "wms.reorg.release.room.wizard"
    _description = "Assistant de libération de chambre"

    chamber_id = fields.Many2one(
        comodel_name="stock.location",
        string="Chambre à libérer",
        required=True,
        domain=[
            ("wms_is_chamber", "=", True),
            ("wms_chamber_type", "=", "storage"),
        ],
    )

    def action_generate_plan(self):
        """Génère le plan de libération (FLOW-084, INV-122, INV-123)."""
        self.ensure_one()
        chamber = self.chamber_id
        Plan = self.env["wms.reorg.plan"]
        pallets = self.env["wms.pallet"].search(
            # La chambre est un emplacement : sa descendance se lit dans
            # l'arbre, à toute profondeur, plutôt que par une liste à jour.
            [("location_id", "child_of", chamber.id)],
            order="location_id, id",
        )
        if not pallets:
            raise UserError(
                _(
                    "La chambre %(chamber)s ne contient aucune palette à "
                    "reloger.",
                    chamber=chamber.display_name,
                )
            )
        movable = pallets.filtered(Plan._wms_pallet_is_movable)
        lines, truncated = Plan._wms_build_lines(
            movable,
            reason=_(
                "Libération de la chambre %(chamber)s.",
                chamber=chamber.display_name,
            ),
            exclude_chamber=chamber,
            report_unresolved=True,
        )
        plan = Plan._wms_create_plan(
            "release_room", lines, truncated, self.env.company, room=chamber
        )
        return {
            "type": "ir.actions.act_window",
            "name": _("Plan de réorganisation"),
            "res_model": "wms.reorg.plan",
            "view_mode": "form",
            "res_id": plan.id,
        }
