# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Forfait Overrun Observation",
    "summary": "Historique d'Occupation horodaté par client, seuil forfaitaire figé au relevé",
    "version": "20.0.3.2.0",
    "author": "Qamar Soft",
    "license": "AGPL-3",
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
