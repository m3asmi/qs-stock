# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import api, fields, models
from odoo.tools import format_datetime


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
    # OCA le stocke : « À faire par » restait dans la langue de celui qui avait
    # demandé l'approbation (« Groupe Reception validation », recette MKZ du
    # 25 octobre 2026) ; il suit ici la langue du lecteur. Calculé en
    # superutilisateur comme le champ stocké d'OCA : le lecteur n'a pas
    # forcément accès à chaque approbateur.
    todo_by = fields.Char(store=False, compute_sudo=True)

    @api.depends("reviewer_ids")
    @api.depends_context("lang")
    def _compute_todo_by(self):
        return super()._compute_todo_by()

    @api.depends("definition_id.company_id", "model", "res_id")
    def _compute_company_id(self):
        for review in self:
            company = review.definition_id.company_id
            if not company and review.model in self.env and review.res_id:
                record = self.env[review.model].sudo().browse(review.res_id).exists()
                if record and hasattr(record, "_get_company"):
                    company = record._get_company()
            review.company_id = company

    @api.depends_context("tz", "lang")
    def _compute_reviewed_formated_date(self):
        # OCA affiche la date au format ISO (« 2026-10-24 14:32:00 », recette
        # MKZ du 24 octobre 2026) : elle suit ici la langue du lecteur.
        tz = self.env.context.get("tz") or self.env.user.partner_id.tz or "UTC"
        for review in self:
            review.reviewed_formated_date = (
                format_datetime(self.env, review.reviewed_date, tz=tz, dt_format="short")
                if review.reviewed_date
                else False
            )
