# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
import logging

_logger = logging.getLogger(__name__)

# Default barcode option group per picking-type code. Mirrors the OCA
# stock_barcodes option groups so the barcode scan menu is functional out of the
# box: the menu only lists picking types that have an option group assigned.
_CODE_TO_OPTION_GROUP = {
    "incoming": "stock_barcodes.stock_barcodes_option_group_picking_in",
    "outgoing": "stock_barcodes.stock_barcodes_option_group_picking_out",
    "internal": "stock_barcodes.stock_barcodes_option_group_picking_internal",
}


def post_init_hook(env):
    """Assign a default barcode option group to picking types that lack one.

    Idempotent: only fills picking types where ``barcode_option_group_id`` is unset,
    so any manual configuration is preserved. Matches by picking-type ``code`` so it
    works across every warehouse — picking types are created per-warehouse at runtime
    and have no stable XML IDs in a production database, which rules out a static
    ``noupdate`` data record.
    """
    picking_type_model = env["stock.picking.type"]
    for code, xmlid in _CODE_TO_OPTION_GROUP.items():
        group = env.ref(xmlid, raise_if_not_found=False)
        if not group:
            _logger.warning(
                "wms_scan_enforce: option group %s not found; "
                "skipping %s picking types",
                xmlid,
                code,
            )
            continue
        picking_types = picking_type_model.search(
            [
                ("code", "=", code),
                ("barcode_option_group_id", "=", False),
            ]
        )
        if picking_types:
            picking_types.write({"barcode_option_group_id": group.id})
            _logger.info(
                "wms_scan_enforce: assigned '%s' to %d %s picking type(s)",
                group.name,
                len(picking_types),
                code,
            )
    # Sortie non scannée interdite : sur une base où les types existent
    # déjà, l'installation est la porte qui les arme.
    # `_wms_arm_outgoing_scan()` est idempotente ; elle a aussi armé le parc
    # existant par une migration retirée au renommage des modules (TASK-104).
    picking_type_model._wms_arm_outgoing_scan()
