# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Donner le groupe de saisie à ceux qui pouvaient ajouter une ligne.

Les données du module viennent d'être chargées : le groupe existe, et les deux
anciens droits de l'assistant — que les données ne livrent plus, mais qu'Odoo ne
supprime qu'à la fin de la mise à jour — sont encore en base. C'est le dernier
moment où l'on sait qui pouvait ajouter une ligne (line_entry_migration.py).
"""
from odoo import SUPERUSER_ID, api

from odoo.addons.wms_outbound_request.line_entry_migration import (
    migrate_line_entry_group,
)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    migrate_line_entry_group(env)
