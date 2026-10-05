# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
{
    "name": "3PL Dashboard",
    "summary": (
        "24 filtering dimensions as reusable search filters/groupings, "
        "and the client reports — pure view assembly, no new business field"
    ),
    "version": "19.0.2.0.0",
    "author": "Qamar Soft",
    "category": "Warehouse Management",
    "license": "AGPL-3",
    "depends": [
        "stock",
        "report_xlsx",
        # wms.pallet : Client, Article, Lot, DLC, Palette, Cartons, Chambre,
        # Rayon, Emplacement, Palettes entamées, DLC/Lots manquants — the
        # majority of the 24 dimensions live here, on already-existing
        # fields. No new field is added.
        "wms_pallet",
        # wms.zone.derogation : "Affectations exceptionnelles", reused
        # as-is through the "Dérogations du jour" example view — not touched.
        "wms_zone_constraint",
        # stock.location.row : "Rayon". Small, dependency-free OCA
        # module (only "stock") — a hard dependency rather than an optional
        # guard, since the dimension must actually filter (FLOW-097), not
        # merely degrade gracefully.
        "stock_location_position",
        # wms.occupancy.record : Contrat, Occupation, Dépassement forfait.
        "wms_forfait_overrun",
        # stock.picking.wms_outbound_request_id : "Bon de sortie".
        "wms_outbound_request",
        # stock.picking.wms_vehicle_plate / wms_driver_name : "Matriculation
        # véhicule entrée/sortie" (TASK-084).
        "wms_reports",
        # wms_security.group_client_portail : the "Client portail" profile
        # the cloisonnement record rule (INV-137) targets.
        "wms_security",
    ],
    "data": [
        "security/ir.model.access.csv",
        "security/wms_dashboard_security.xml",
        "views/wms_pallet_dashboard_views.xml",
        "views/stock_picking_dashboard_views.xml",
        "views/wms_occupancy_dashboard_views.xml",
        "views/wms_dashboard_menu.xml",
        "views/wms_example_views.xml",
        "wizards/wms_dashboard_report_wizard_views.xml",
        "report/wms_dashboard_pallet_report.xml",
        "report/wms_dashboard_movement_report.xml",
        "report/wms_dashboard_month_end_report.xml",
        "report/wms_dashboard_dlc_report.xml",
        "report/wms_dashboard_expiry_alert_report.xml",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
