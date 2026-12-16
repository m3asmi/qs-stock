{
    "name": "Maroc - Stock valorisé au CGNC",
    "version": "20.0.1.2.0",
    "category": "Accounting/Localizations",
    "summary": "Comptes de stock, de charge et de variation du CGNC par famille, coût moyen pondéré "
    "pour une société vierge, verrou de la méthode de coût avec changement daté et chiffré, "
    "écarts d'inventaire permanents en 658 / 758, inventaire détaillé de clôture (CGI art. 145-II) "
    "joint à l'écriture de clôture, candidats à dépréciation et TVA reversée sur les manquants "
    "non justifiés (CGI art. 101-1°).",
    "author": "Qamar Soft",
    "website": "http://www.qamarsoft.com",
    "license": "LGPL-3",
    "depends": [
        "stock_account",
        "purchase_stock",
        "l10n_ma_qs_base",
        "l10n_ma_qs_account_reports",
        "qs_lot_hold",
        "qs_stock_inventory_variance",
    ],
    "data": [
        "security/ir.access.csv",
        "security/security.xml",
        "wizard/stock_cost_method_wizard_views.xml",
        "wizard/stock_closing_wizard_views.xml",
        "wizard/stock_vat_shortage_wizard_views.xml",
        "report/stock_closing_reports.xml",
        "views/product_category_views.xml",
        "views/res_config_settings_views.xml",
        "views/stock_move_views.xml",
        "views/stock_vat_shortage_views.xml",
    ],
    "post_init_hook": "_l10n_ma_stock_post_init",
    "auto_install": False,
    "installable": True,
    "application": False,
}
