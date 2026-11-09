# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# One query per table: a table name cannot be a query parameter.
QUERIES = {
    "res.groups": """
        UPDATE res_groups t SET name = t.name - 'fr_FR'
          FROM ir_model_data d
         WHERE d.module = %s AND d.model = 'res.groups' AND d.name = ANY(%s)
           AND d.res_id = t.id AND t.name ? 'fr_FR'
     RETURNING d.name
    """,
    "res.groups.privilege": """
        UPDATE res_groups_privilege t SET name = t.name - 'fr_FR'
          FROM ir_model_data d
         WHERE d.module = %s AND d.model = 'res.groups.privilege' AND d.name = ANY(%s)
           AND d.res_id = t.id AND t.name ? 'fr_FR'
     RETURNING d.name
    """,
}
RENAMED = {
    "res.groups": ["group_lot_hold", "group_lot_release"],
    "res.groups.privilege": ["res_groups_privilege_lot_hold"],
}


def migrate(cr, version):
    """From 20.0.1.2.2 the groups name their level only (Hold, Release) and the privilege
    reads « Blocage des lots » in French. Updating a record writes its English name only and
    keeps the French one made for the old name, which the translation load of -u does not
    replace. The post-migration runs before that load (odoo/modules/loading.py:
    migrate_module 'post', then _update_translations): dropping the French name of exactly
    these records lets the module's fr.po give the new one. Idempotent; nothing on a fresh
    install."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    env.flush_all()
    for model, names in RENAMED.items():
        cr.execute(QUERIES[model], ("qs_lot_hold", names))
        done = [row[0] for row in cr.fetchall()]
        if done:
            _logger.info("French name dropped, reloaded from fr.po: %s", ", ".join(done))
    env.invalidate_all()
