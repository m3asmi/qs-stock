# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La société n'a plus qu'un taux d'assurance : celui des paramètres.

``res.company.wms_insurance_rate`` devient un champ lié, non stocké, à
``wms_taux_assurance``. Une société qui n'avait réglé que l'ancien taux le
garde : sa valeur est reportée dans le taux des paramètres, quand celui-ci est
nul. Un taux des paramètres déjà réglé l'emporte, puisque c'est lui qui
s'affiche et que la réception le facture. La colonne n'est pas supprimée.
Rejouable : une seconde passe ne trouve plus de taux des paramètres nul à
côté d'un ancien taux non nul.
"""
import logging

from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    if not (
        column_exists(cr, "res_company", "wms_insurance_rate")
        and column_exists(cr, "res_company", "wms_taux_assurance")
    ):
        return
    cr.execute(
        """
        UPDATE res_company
           SET wms_taux_assurance = wms_insurance_rate
         WHERE COALESCE(wms_taux_assurance, 0) = 0
           AND COALESCE(wms_insurance_rate, 0) != 0
        """
    )
    _logger.info(
        "wms_3pl_billing: insurance rate carried into the settings rate "
        "for %s company(ies)",
        cr.rowcount,
    )
