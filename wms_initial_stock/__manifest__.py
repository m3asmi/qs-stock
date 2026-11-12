# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Initial Stock Import",
    "summary": "Reprise du stock à la mise en service : une ligne par palette, "
    "rangée à son emplacement avec sa date d'entrée réelle",
    "version": "20.0.1.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    # Décision de Rachid du 9 octobre 2026 : il reste installé après la mise en
    # service, car le désinstaller supprimerait les imports confirmés, trace du
    # stock d'ouverture. Aucun module de ce dépôt n'en dépend ; les modules
    # d'une couche client peuvent en dépendre, par exemple son module de base
    # et son module de recette.
    "depends": [
        # La lecture du fichier (formats, bornes, en-têtes, conversions, motifs
        # de rejet) et l'impression des étiquettes de palettes.
        "wms_reception_listing",
        # Les règles de capacité des emplacements, celles du moteur de
        # proposition.
        "wms_location_engine",
        # La date d'entrée de la palette fonde l'entreposage facturé, et la
        # couverture du risque est déjà réglée par l'ancien système.
        "wms_3pl_billing",
        # La DLC est exigée là où l'article la suit (use_expiration_date).
        "product_expiry",
    ],
    "data": [
        "security/ir.access.csv",
        "data/wms_initial_stock_sequence.xml",
        "views/wms_initial_stock_import_views.xml",
    ],
    "installable": True,
}
