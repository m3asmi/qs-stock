# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Scan Enforce",
    "summary": "Scan bloquant à la sortie et contrôle au chargement : match "
    "sur six dimensions, BL non validable sur écart non traité",
    "version": "20.0.3.6.0",
    "category": "Warehouse Management",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "website": "",
    "depends": [
        "stock",
        "stock_barcodes",
        # La quantité prise au scan (qty_picked) est lue partout ici.
        "stock_move_line_qty_picked",
        "stock_picking_tier_validation",
        # TASK-083 : la demande de sortie est la *référence* de la
        # comparaison — se comparer au picking, qui est la préparation,
        # ne détecterait rien. Lue, jamais modifiée (TASK-082).
        "wms_outbound_request",
        # Le bon de livraison (TASK-084) : la mention des écarts
        # acceptés s'y greffe, et `_wms_lot_expiry` y est la lecture déjà
        # opposable de la DLC — une seconde lecture divergerait.
        "wms_reports",
        # Les profils de sécurité : le droit d'accepter un écart est conféré au
        # coordinateur logistique et au-dessus.
        "wms_security",
        # Le code QR de l'étiquette palette se lit au scan comme son code-barres
        # (décision du 8 octobre 2026) ; son format est défini par l'étiquette.
        "wms_package_label",
        # Le rangement d'une réception contrôlée : _wms_scanned_destination et
        # _wms_align_expected_moves_on_control sont étendues ici avec super() ;
        # sans cette dépendance, wms_reception_control installé après posait
        # ses définitions au-dessus des nôtres (scan de cohabitation, 03/11).
        "wms_reception_control",
        # L'écran d'un lot de transferts porte l'alerte et le motif d'échange
        # de palette comme celui d'un bon (tâche 534, décision de Rachid du
        # 13 novembre 2026) : sa vue s'hérite ici.
        "stock_barcodes_picking_batch",
    ],
    "data": [
        "security/wms_scan_enforce_groups.xml",
        "data/wms_unscanned_cron.xml",
        "data/stock_barcodes_option_reception_putaway.xml",
        "data/stock_barcodes_option_names.xml",
        "data/stock_barcodes_action_pallet_move.xml",
        "data/wms_scanner_unavailable_subtype.xml",
        "views/stock_barcodes_read_views.xml",
        "views/wms_pallet_issue_views.xml",
        "views/stock_picking_type_views.xml",
        "wizards/wms_loading_control_wizard.xml",
        "views/wms_loading_discrepancy_views.xml",
        "views/stock_picking_views.xml",
        "views/wms_alternative_pallet_views.xml",
        "views/wms_alternative_return_proof_views.xml",
        "views/wms_scanner_unavailable_views.xml",
        "views/res_config_settings_views.xml",
        "report/wms_delivery_note_discrepancy.xml",
        'security/ir.access.csv',
    ],
    # La mise en page de l'écran de scan au téléphone (recette du 29 octobre
    # 2026), accrochée aux classes wms_scan_* de la vue de scan des transferts.
    "assets": {
        "web.assets_backend": [
            "wms_scan_enforce/static/src/scss/scan_screen.scss",
            "wms_scan_enforce/static/src/js/resume_kanban.js",
            "wms_scan_enforce/static/src/js/scan_band_message_tap.js",
            "wms_scan_enforce/static/src/js/scan_count_receipt.js",
        ],
    },
    # Le bouton caméra n'est pas un widget de champ : il est monté par programme
    # dans stock_barcodes/static/src/views/form/form_controller.esm.js, ancré sur
    # l'icône .barcode-info [data-icon='barcode'] de la vue de base. L'approche par widget de
    # champ a été abandonnée (crash OWL 2 sur t-component dynamique) — voir TASK-047.
    "post_init_hook": "post_init_hook",
    "installable": True,
    "application": False,
    "auto_install": False,
}
