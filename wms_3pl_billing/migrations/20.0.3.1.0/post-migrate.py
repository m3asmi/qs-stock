# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Versions de tarif : les tarifs validés avant elles valent depuis toujours.

La colonne ``effective_month`` vient d'être créée, vide. Vide se lit « depuis
toujours » (``wms.tariff.config._wms_in_force``) : chaque tarif validé avant
la mise à jour reste celui de chaque période, et aucun montant ne change. Les
brouillons restent des brouillons. Rien à écrire : le script le constate,
sans modifier une ligne, et se rejoue sans effet.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        SELECT count(*) FILTER (WHERE effective_month IS NULL),
               count(*) FILTER (WHERE effective_month IS NOT NULL)
          FROM wms_tariff_config
         WHERE validation_state = 'validated'
        """
    )
    since_always, dated = cr.fetchone()
    _logger.info(
        "wms_3pl_billing: %s validated tariff(s) apply since always, %s dated",
        since_always,
        dated,
    )
