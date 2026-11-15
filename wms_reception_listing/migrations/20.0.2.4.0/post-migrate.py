# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Backfill the normalized pallet key of existing listing lines."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    Line = env["wms.reception.listing.line"].with_context(active_test=False)
    field = Line._fields["duplicate_pallet_ref_key"]
    last_id = 0
    while lines := Line.search([("id", ">", last_id)], order="id", limit=1000):
        last_id = lines[-1].id
        env.add_to_compute(field, lines)
        lines._recompute_recordset([field.name])
        Line.flush_model([field.name])
