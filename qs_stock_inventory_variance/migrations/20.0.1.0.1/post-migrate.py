# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

QUERY = """
    UPDATE res_groups t SET name = t.name - 'fr_FR'
      FROM ir_model_data d
     WHERE d.module = %s AND d.model = 'res.groups' AND d.name = ANY(%s)
       AND d.res_id = t.id AND t.name ? 'fr_FR'
 RETURNING d.name
"""
RENAMED = ["group_inventory_variance_validator"]


def migrate(cr, version):
    """From 20.0.1.0.1 the group names its level only (Validation). Updating a record writes
    its English name only and keeps the French one made for the old name, which the
    translation load of -u does not replace. The post-migration runs before that load
    (odoo/modules/loading.py: migrate_module 'post', then _update_translations): dropping the
    French name of exactly this group lets the module's fr.po give the new one.
    Idempotent; nothing on a fresh install."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    env.flush_all()
    cr.execute(QUERY, ("qs_stock_inventory_variance", RENAMED))
    done = [row[0] for row in cr.fetchall()]
    if done:
        _logger.info("French name dropped, reloaded from fr.po: %s", ", ".join(done))
    env.invalidate_all()
