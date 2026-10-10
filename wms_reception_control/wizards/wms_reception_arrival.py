# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import _, fields, models
from odoo.exceptions import UserError


class WmsReceptionArrival(models.TransientModel):
    """Enregistrer l'arrivée d'un camion (spec R2, invariant 7).

    Le gardien ou le réceptionniste saisit l'immatriculation, le transporteur,
    le chauffeur s'il le connaît, et l'heure ; la fiche de contrôle naît
    alors, rattachée à la réception et pré-remplie des palettes annoncées par
    le listing. Il n'en naît jamais deux.

    Décision du 9 octobre 2026 : le transporteur, choisi parmi les contacts,
    est exigé à l'arrivée ; le nom du chauffeur reste facultatif.
    """

    _name = "wms.reception.arrival"
    _description = "Reception Arrival"

    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Reception Picking",
        required=True,
        readonly=True,
    )
    truck_plate = fields.Char(string="Truck Plate", required=True)
    carrier_id = fields.Many2one(
        comodel_name="res.partner",
        string="Carrier",
        required=True,
    )
    driver_name = fields.Char()
    arrival_datetime = fields.Datetime(
        string="Arrival",
        required=True,
        default=fields.Datetime.now,
    )

    def action_register(self):
        self.ensure_one()
        picking = self.picking_id
        picking.lock_for_update()
        picking.invalidate_recordset(["wms_reception_control_ids"])
        if picking.picking_type_code != "incoming":
            raise UserError(_("Only an incoming reception has an arrival."))
        if not picking.wms_reception_control_ids:
            self.env["wms.reception.control"].create(self._control_vals())
        return picking.action_wms_control_reception()

    def _control_vals(self):
        picking = self.picking_id
        owner = picking.owner_id if "owner_id" in picking._fields else False
        listing = picking.wms_reception_listing_id
        vals = {
            "picking_id": picking.id,
            "owner_id": (owner or picking.partner_id).id,
            "listing_id": listing.id,
            "truck_plate": self.truck_plate,
            "carrier_id": self.carrier_id.id,
            "driver_name": self.driver_name,
            "arrival_datetime": self.arrival_datetime,
        }
        if listing:
            # La même reprise que la fiche ouverte à la main (onchange) :
            # la fiche en mémoire sait quelles palettes la réception attend.
            draft = self.env["wms.reception.control"].new(
                {"picking_id": picking.id, "listing_id": listing.id}
            )
            vals["line_ids"] = draft._wms_prefill_line_commands(listing)
        return vals
