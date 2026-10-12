# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
{
    "name": "Forfait Overrun Observation",
    "summary": "Historique d'Occupation horodaté par client, seuil forfaitaire figé au relevé",
    "version": "20.0.3.1.0",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    "category": "Warehouse",
    "depends": [
        "wms_pallet",
        "wms_3pl_billing",
    ],
    "data": [
        "data/wms_occupancy_cron.xml",
        "data/wms_overrun_deferral_mail.xml",
        "views/wms_occupancy_views.xml",
        "views/wms_overrun_episode_views.xml",
        "views/account_move_views.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
