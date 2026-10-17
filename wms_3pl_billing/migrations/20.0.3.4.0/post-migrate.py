# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Régularisations existantes : soumises à l'approbation 3PL.

Une régularisation de dépassement attend désormais la même approbation que
la facture de fin de mois. Le drapeau ``x_wms_needs_approval`` est stocké et
n'est calculé qu'à la création : une régularisation créée avant la mise à
jour le garderait faux, et se comptabiliserait sans approbation, brouillon
aujourd'hui ou remise en brouillon plus tard. Toutes sont marquées. Une
régularisation déjà comptabilisée l'a été selon la règle d'alors : elle est
notée confirmée, et sa remise en brouillon efface cette confirmation comme
pour une facture de fin de mois.
Rejouable : seules les régularisations non marquées sont lues.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    moves = env["account.move"].search(
        [
            ("x_wms_needs_approval", "=", False),
            ("invoice_line_ids.wms_regularisation_origin_id", "!=", False),
        ]
    )
    posted = moves.filtered(lambda move: move.state == "posted")
    if posted:
        cr.execute(
            "UPDATE account_move SET x_wms_validation_state = 'invoiced' WHERE id IN %s",
            [tuple(posted.ids)],
        )
        moves.invalidate_recordset(["x_wms_validation_state"])
    moves._wms_mark_needs_approval()
    _logger.info(
        "wms_3pl_billing: %s regularisation(s) now under the 3PL approval, "
        "%s of them already posted",
        len(moves),
        len(posted),
    )
