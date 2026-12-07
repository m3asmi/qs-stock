# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Outbound Request",
    "summary": "Demande de sortie client : import Excel, cloisonnement par "
    "propriétaire, proposition de palettes et génération du picking",
    "version": "20.0.2.6.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "depends": [
        # Le picking de sortie et son lien vers la demande.
        "stock",
        # La palette est l'unité logistique proposée, et porte la DLC
        # opposable au client.
        "wms_pallet",
        # Le sélecteur « Stratégie de préparation » (TASK-081) : cette
        # tâche le *renseigne*, elle ne le redéfinit pas.
        "wms_picking_strategy",
        # La brique d'import durcie (TASK-061) : lecture bornée d'un
        # classeur client, gardes anti zip-bomb, grille de rejets. Réutilisée
        # telle quelle plutôt que dupliquée — deux lecteurs de fichier client
        # divergeraient sur la première correction de sécurité.
        "wms_reception_listing",
        # Les profils qui peuvent déroger à la règle « une sortie naît d'une
        # demande ».
        "wms_security",
        # Pas de livraison négative (décision du 9 octobre 2026) : installer
        # les sorties installe la règle, au lieu d'une installation à la main.
        "stock_no_negative",
    ],
    "data": [
        "security/wms_outbound_request_groups.xml",
        "data/wms_outbound_request_sequence.xml",
        "views/wms_outbound_line_add_views.xml",
        "views/wms_outbound_request_views.xml",
        "views/wms_outbound_import_views.xml",
        "views/stock_picking_views.xml",
        "views/res_config_settings_views.xml",
        "views/wms_outbound_change_views.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
}
