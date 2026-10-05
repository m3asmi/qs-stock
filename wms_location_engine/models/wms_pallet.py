# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import api, fields, models


class WmsPallet(models.Model):
    """Greffe la suggestion du moteur sur la palette, sans l'imposer.

    ``wms.pallet`` vit dans ``wms_pallet`` (TASK-051), hors périmètre de ce
    module : le champ est ajouté ici, par héritage, plutôt que dans le module
    propriétaire du modèle.
    """

    _inherit = "wms.pallet"

    wms_suggested_location_id = fields.Many2one(
        comodel_name="stock.location",
        string="Emplacement suggéré",
        compute="_compute_wms_suggested_location",
        help="Calculé à la demande par le moteur de proposition d'emplacement "
        "— jamais stocké, pour ne pas devenir périmé entre la proposition "
        "et le rangement. Purement indicatif : ne contraint jamais le "
        "rangement réel, l'opérateur reste libre de ranger ailleurs.",
    )
    wms_suggested_location_explanation = fields.Char(
        string="Explication de la suggestion",
        compute="_compute_wms_suggested_location",
        help="Raison de la suggestion, ou critère bloquant nommé quand aucun "
        "emplacement ne convient — jamais un champ vide et silencieux.",
    )

    @api.depends()
    def _compute_wms_suggested_location(self):
        """Sans dépendance déclarée : recalculé à chaque lecture, jamais mis
        en cache au-delà de la transaction courante — le moteur suggère sur
        l'état du stock au moment de l'appel, pas sur un instantané périmé.
        """
        engine = self.env["wms.location.engine"]
        for pallet in self:
            candidates = engine.suggest_locations(pallet, limit=1)
            if candidates:
                location = candidates[0]
                pallet.wms_suggested_location_id = location
                pallet.wms_suggested_location_explanation = engine.explain(
                    pallet, location
                )
            else:
                pallet.wms_suggested_location_id = False
                pallet.wms_suggested_location_explanation = engine.explain(
                    pallet, False
                )
