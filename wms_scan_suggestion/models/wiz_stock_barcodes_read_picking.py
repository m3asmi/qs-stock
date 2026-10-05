# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import _, api, fields, models


class WizStockBarcodesReadPicking(models.TransientModel):
    """La proposition d'emplacement dans l'écran de scan (écart 3.3-1).

    La proposition vivait dans la fiche de contrôle de réception ; l'opérateur
    range pourtant l'écran de scan en main. Elle est donc portée ici, avec son
    motif — un refus devient un choix informé.

    Non stockée : elle se calcule au moment du geste, sur l'état du stock à
    cet instant, jamais sur un instantané pris plus tôt. Elle n'impose rien :
    l'opérateur peut toujours scanner un autre emplacement.
    """

    _inherit = "wiz.stock.barcodes.read.picking"

    wms_suggested_location_id = fields.Many2one(
        comodel_name="stock.location",
        string="Emplacement proposé",
        compute="_compute_wms_suggestion",
    )
    wms_suggestion_reason = fields.Char(
        string="Motif de la proposition",
        compute="_compute_wms_suggestion",
    )

    def _wms_scanned_pallet(self):
        """La palette dont le colis vient d'être scanné, s'il y en a une."""
        self.ensure_one()
        package = self.result_package_id or self.package_id
        return package.wms_pallet_id[:1]

    @api.depends("picking_type_code", "package_id", "result_package_id")
    def _compute_wms_suggestion(self):
        engine = self.env["wms.location.engine"]
        for wizard in self:
            wizard.wms_suggested_location_id = False
            wizard.wms_suggestion_reason = False
            if wizard.picking_type_code != "incoming":
                continue
            pallet = wizard._wms_scanned_pallet()
            if not pallet:
                wizard.wms_suggestion_reason = _(
                    "Aucune proposition : le colis scanné ne correspond à "
                    "aucune palette."
                )
                continue
            location = engine.suggest_locations(pallet, limit=1)[:1]
            wizard.wms_suggested_location_id = location
            wizard.wms_suggestion_reason = engine.explain(pallet, location)

    def action_wms_use_suggestion(self):
        """Reporter la proposition dans l'emplacement de destination."""
        for wizard in self:
            if wizard.wms_suggested_location_id:
                wizard.location_dest_id = wizard.wms_suggested_location_id
