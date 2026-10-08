# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Passer des paliers conférés par les niveaux aux groupes de validation.

Les données du module viennent d'être chargées : les groupes de sortie existent,
et les implications de l'ancienne conception — que les fichiers ne posent plus,
mais qu'une mise à jour ne retire pas — sont encore en base. C'est le dernier
moment où l'on sait qui approuvait quoi (validation_migration.py).
"""
from odoo import SUPERUSER_ID, api

from odoo.addons.wms_picking_workflow.validation_migration import (
    migrate_validation_groups,
)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    migrate_validation_groups(env)
