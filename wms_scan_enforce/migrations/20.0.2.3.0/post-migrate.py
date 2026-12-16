# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""« Réception rangée » : la quantité se tape sur une base déjà installée.

Le groupe d'options est en ``noupdate`` : la mise à jour du module ne porte pas
« Quantité manuelle » sur une base installée, où la quantité resterait en
lecture seule et une palette ne se rangerait pas en une confirmation. Le
script le pose une fois, sur le groupe livré par ce module.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        UPDATE stock_barcodes_option_group grp
           SET is_manual_qty = TRUE
          FROM ir_model_data imd
         WHERE imd.module = 'wms_scan_enforce'
           AND imd.name = 'stock_barcodes_option_group_reception_putaway'
           AND imd.model = 'stock.barcodes.option.group'
           AND imd.res_id = grp.id
           AND grp.is_manual_qty IS NOT TRUE
        """
    )
    _logger.info(
        "wms_scan_enforce: manual quantity set on %s putaway option group(s)",
        cr.rowcount,
    )
