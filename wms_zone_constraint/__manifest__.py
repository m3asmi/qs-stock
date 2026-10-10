# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
{
    "name": "Zone Constraint",
    "version": "20.0.2.1.0",
    "author": "Qamar Soft",
    "summary": "Block stock moves into zones incompatible with the product storage category.",
    "category": "Warehouse",
    # wms_security : consomme group_derogation_request / group_derogation_authorize
    # (TASK-064), n'en déclare aucun (voir Scope/Inclus de TASK-054).
    # auditlog : déjà présent dans le dépôt, seule l'exigence d'historique
    # est ajoutée en données (dependency_freshness: not_required).
    #
    # PAS de dépendance à wms_pallet ici, bien que le module_map de TASK-054
    # en prévoie une : wms_pallet dépend déjà de wms_zone_constraint (TASK-051,
    # pour sanitary_category_id), et la déclarer dans l'autre sens crée un
    # cycle de manifestes — vérifié empiriquement pendant l'exécution :
    # `UserError: Recursion error in modules dependencies!` au chargement.
    # Voir dp-reviews/TASK-054-exec.md et le docstring de
    # models/wms_zone_derogation.py pour la résolution retenue (Test
    # Requirement n°7 de TASK-054 : rester installable sans wms_pallet).
    # mail : le relevé des refus en zone interdite part en mail.mail.
    "depends": ["stock", "mail", "stock_location_zone", "wms_security", "auditlog"],
    "data": [
        "views/wms_zone_category.xml",
        "views/stock_location.xml",
        "views/product_template.xml",
        "views/wms_zone_derogation_views.xml",
        "views/wms_zone_refusal_views.xml",
        "views/res_config_settings_views.xml",
        "data/wms_zone_derogation_cron.xml",
        "data/wms_zone_refusal_cron.xml",
        "data/auditlog_data.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
    "license": "LGPL-3",
}
