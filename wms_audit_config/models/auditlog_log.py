# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Société des traces d'audit.

`auditlog.log` ne porte aucune société : sans elle, les droits de lecture du
journal, accordés par modèle, laissaient un profil d'une société lire
l'historique (prix compris) des enregistrements d'une autre. Chaque trace
reçoit donc à sa création la société de l'enregistrement audité, que les
restrictions de `security/ir.access.csv` comparent aux sociétés actives.
"""
from odoo import api, fields, models


class AuditlogLog(models.Model):
    _inherit = "auditlog.log"

    company_id = fields.Many2one(
        "res.company",
        string="Company",
        index=True,
        readonly=True,
        help="Company of the audited record; empty when the record has none, "
        "in which case the trace is shared.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        # Toujours explicite : sinon une clé `default_company_id` du contexte
        # donnerait une société à une trace sans enregistrement (export).
        for vals in vals_list:
            if "company_id" not in vals:
                vals["company_id"] = (
                    vals.get("model_id")
                    and vals.get("res_id")
                    and self._audited_company_id(vals["model_id"], vals["res_id"])
                ) or False
        return super().create(vals_list)

    @api.model
    def _audited_company_id(self, model_id, res_id):
        """Société de l'enregistrement audité, False s'il n'en a pas."""
        model_name = self.env["ir.model"].sudo().browse(model_id).model
        if not company_field_of(self.env, model_name):
            return False
        record = (
            self.env[model_name]
            .sudo()
            .with_context(active_test=False)
            .browse(res_id)
            .exists()
        )
        return record.company_id.id or False


def company_field_of(env, model_name):
    """Vrai si le modèle porte un `company_id` vers `res.company`."""
    if model_name not in env:
        return False
    field = env[model_name]._fields.get("company_id")
    return bool(
        field and field.type == "many2one" and field.comodel_name == "res.company"
    )


class AuditlogLogLineView(models.Model):
    _inherit = "auditlog.log.line.view"

    company_id = fields.Many2one("res.company", string="Company", readonly=True)

    def _select_query(self):
        return super()._select_query() + ", alog.company_id"
