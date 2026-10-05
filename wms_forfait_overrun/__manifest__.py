# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
{
    "name": "Forfait Overrun Observation",
    "summary": "Historique d'Occupation horodaté par client, seuil forfaitaire figé au relevé",
    "version": "19.0.3.0.0",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "category": "Warehouse",
    "depends": [
        "wms_pallet",
        "wms_3pl_billing",
    ],
    "data": [
        "security/ir.model.access.csv",
        "security/wms_overrun_episode_security.xml",
        "data/wms_occupancy_cron.xml",
        "views/wms_occupancy_views.xml",
        "views/wms_overrun_episode_views.xml",
        "views/account_move_views.xml",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
