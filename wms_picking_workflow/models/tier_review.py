# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import api, fields, models


class TierReview(models.Model):
    """Une demande d'approbation porte la société de son document.

    OCA la tient de son palier ; les paliers livrés ici n'ont pas de société
    (ils visent toute société 3PL), et une demande sans société échappe à la
    règle multisociété de ``base_tier_validation`` : toute société la lirait
    et l'approuverait. Un palier qui a une société la garde.
    """

    _inherit = "tier.review"

    company_id = fields.Many2one(
        comodel_name="res.company",
        related=False,
        compute="_compute_company_id",
        store=True,
        readonly=True,
    )

    @api.depends("definition_id.company_id", "model", "res_id")
    def _compute_company_id(self):
        for review in self:
            company = review.definition_id.company_id
            if not company and review.model in self.env and review.res_id:
                record = self.env[review.model].sudo().browse(review.res_id).exists()
                if record and hasattr(record, "_get_company"):
                    company = record._get_company()
            review.company_id = company
