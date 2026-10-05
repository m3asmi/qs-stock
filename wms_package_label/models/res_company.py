# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Institutional QR Code URL per company (TASK-079, Decision 28).

The only new field this task adds to `res.company`. Logo, address, phone,
e-mail and website are read live off the existing `res.company` fields --
never duplicated here or on `wms.label.template` -- so a change of charter
propagates instantly to every label without a migration.
"""

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    wms_label_qr_url = fields.Char(
        string="Label QR Code URL",
        help="URL encoded by the QR Code printed on the institutional zone of "
        "the pallet label. Points to a URL only -- never a structured "
        "payload, and never builds a portal page. Left empty, no QR is "
        "printed rather than one pointing at a blank page.",
    )
