# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Une base où l'entrepôt tournait garde ses gardes : ses sociétés 3PL
    sont cochées avant que les modules au-dessus ne les lisent."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["res.company"]._wms_mark_3pl_companies()
