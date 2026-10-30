# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les options de relocation, d'inventaire et d'opération prennent leur nom
français.

La migration 20.0.2.4.0 n'a nommé que les options des transferts. Même
mécanisme : les options de ``stock_barcodes`` sont en ``noupdate``, la mise à
jour du module ne porte pas ``data/stock_barcodes_option_names.xml`` sur une
base installée. Le script renomme une option tant qu'elle porte son nom
anglais d'OCA : un nom changé à la main est gardé.
"""
import logging

_logger = logging.getLogger(__name__)

# Option de stock_barcodes : (nom anglais d'OCA, nom français).
_FRENCH_NAMES = {
    "stock_barcodes_option_location_picking_relocation": ("Source", "Origine"),
    "stock_barcodes_option_product_picking_relocation": ("Product", "Article"),
    "stock_barcodes_option_package_picking_relocation": ("Package", "Palette"),
    "stock_barcodes_option_result_package_picking_relocation": (
        "Package Dest.",
        "Palette de destination",
    ),
    "stock_barcodes_option_location_dest_picking_relocation": ("Dest.", "Destination"),
    "stock_barcodes_option_product_qty_picking_relocation": ("Product Qty", "Quantité"),
    "stock_barcodes_option_location_id_inventory": ("Location", "Emplacement"),
    "stock_barcodes_option_product_id_inventory": ("Product", "Article"),
    "stock_barcodes_option_product_qty_inventory": ("Product Qty", "Quantité"),
    "stock_barcodes_option_location_id_operation": ("Location", "Emplacement"),
    "stock_barcodes_option_product_id_operation": ("Product", "Article"),
    "stock_barcodes_option_product_qty_operation": ("Product Qty", "Quantité"),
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
