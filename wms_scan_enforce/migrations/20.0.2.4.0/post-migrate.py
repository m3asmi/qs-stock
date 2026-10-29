# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les options de scan des transferts prennent leur nom français.

Les options de ``stock_barcodes`` sont en ``noupdate`` : la mise à jour du
module ne porte pas ``data/stock_barcodes_option_names.xml`` sur une base
installée, dont l'écran de scan dirait encore « Scanner Package ». Le script
renomme une option tant qu'elle porte son nom anglais d'OCA : un nom changé à
la main est gardé.
"""
import logging

_logger = logging.getLogger(__name__)

# Option de stock_barcodes : (nom anglais d'OCA, nom français).
_FRENCH_NAMES = {
    "stock_barcodes_option_package_picking_out": ("Package", "Palette"),
    "stock_barcodes_option_product_picking_out": ("Product", "Article"),
    "stock_barcodes_option_location_picking_out": ("Source", "Emplacement"),
    "stock_barcodes_option_product_qty_picking_out": ("Qty.", "Quantité"),
    "stock_barcodes_option_location_dest_picking_in": ("Dest.", "Emplacement"),
    "stock_barcodes_option_product_picking_in": ("Product", "Article"),
    "stock_barcodes_option_product_qty_picking_in": ("Product Qty", "Quantité"),
    "stock_barcodes_option_location_picking_internal": ("Source", "Origine"),
    "stock_barcodes_option_product_picking_internal": ("Prod.", "Article"),
    "stock_barcodes_option_package_picking_internal": ("Package", "Palette"),
    "stock_barcodes_option_location_dest_picking_internal": ("Dest.", "Destination"),
    "stock_barcodes_option_product_qty_picking_internal": ("Qty", "Quantité"),
}


def migrate(cr, version):
    if not version:
        return
    renamed = 0
    for xmlid, (english, french) in _FRENCH_NAMES.items():
        cr.execute(
            """
            UPDATE stock_barcodes_option opt
               SET name = %s
              FROM ir_model_data imd
             WHERE imd.module = 'stock_barcodes'
               AND imd.name = %s
               AND imd.model = 'stock.barcodes.option'
               AND imd.res_id = opt.id
               AND opt.name = %s
            """,
            (french, xmlid, english),
        )
        renamed += cr.rowcount
    _logger.info("wms_scan_enforce: %s scan option(s) renamed in French", renamed)
