# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import json

from odoo import http
from odoo.http import request


class WmsWarehouseMapController(http.Controller):
    """HTTP controller for warehouse map data endpoint.

    Exposes GET /wms/warehouse/map_data — returns JSON with location
    fill-state, product summary, and owner breakdown.
    Only stock.quant records visible to the authenticated user are returned.
    """

    @http.route(
        "/wms/warehouse/map_data",
        type="http",
        auth="user",
        methods=["GET"],
        csrf=False,
    )
    def map_data(self, warehouse_id=None, owner_id=None, **kwargs):
        """Return warehouse map data as JSON.

        Query params:
            warehouse_id (int, optional): filter to a single warehouse
            owner_id (int, optional): filter visible quants by owner partner id
        """
        warehouse_id_int = None
        if warehouse_id:
            try:
                warehouse_id_int = int(warehouse_id)
            except (ValueError, TypeError):
                warehouse_id_int = None

        owner_id_int = None
        if owner_id:
            try:
                owner_id_int = int(owner_id)
            except (ValueError, TypeError):
                owner_id_int = None

        data = request.env["wms.warehouse.map"].get_map_data(
            warehouse_id=warehouse_id_int,
            owner_id=owner_id_int,
        )

        return request.make_response(
            json.dumps(data),
            headers=[("Content-Type", "application/json")],
        )
