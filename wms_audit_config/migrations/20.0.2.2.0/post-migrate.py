# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Société des traces d'audit : les traces existantes la reçoivent.

La colonne ``auditlog_log.company_id`` vient d'être créée, vide. Chaque trace
d'un enregistrement qui existe encore et porte une société reçoit cette
société ; les autres (enregistrement supprimé, ou sans société) restent sans
société, donc partagées comme avant. Le script se rejoue sans effet.
"""
from odoo import SUPERUSER_ID, api

from odoo.addons.wms_audit_config.hooks import fill_log_company


def migrate(cr, version):
    if not version:
        return
    fill_log_company(api.Environment(cr, SUPERUSER_ID, {}))
