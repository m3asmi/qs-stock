# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Remove the SSCC pallet rule this module used to install.

Its record is ``noupdate`` and its « Code 128 » encoding left the selection
with this version: the upgrade keeps it otherwise. The pre-migration has proved
that nothing points to a Code 128 rule. A rule an operator moved to another
encoding is no longer this module's SSCC rule: it stays, with its references.
"""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    rule = env.ref("wms_package_label.barcode_rule_sscc_pallet", raise_if_not_found=False)
    if not rule:
        return
    cr.execute("SELECT 1 FROM barcode_rule WHERE id = %s AND encoding = 'code128'", [rule.id])
    if cr.fetchone():
        rule.unlink()
