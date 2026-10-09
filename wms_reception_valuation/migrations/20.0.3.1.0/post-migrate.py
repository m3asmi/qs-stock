# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Poser la valeur saisie des réceptions ni faites ni annulées.

La colonne vient d'être créée, vide : sans elle, le reliquat d'une réception
déjà en cours partirait de sa valeur déclarée du moment (typed_value_migration.py).
"""
from odoo import SUPERUSER_ID, api

from odoo.addons.wms_reception_valuation.typed_value_migration import (
    migrate_typed_values,
)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    migrate_typed_values(env)
