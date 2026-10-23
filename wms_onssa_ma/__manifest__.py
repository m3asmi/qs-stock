{
    "name": "ONSSA",
    "summary": "Référentiel ONSSA : 5 agréments, 26 sous-catégories, matrice de compatibilité",
    "version": "20.0.2.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "depends": ["wms_zone_constraint"],
    "data": [
        "data/wms_onssa_data.xml",
        "views/wms_zone_category_views.xml",
    ],
    "pre_init_hook": "pre_init_hook",
    "post_init_hook": "post_init_hook",
    "installable": True,
}
