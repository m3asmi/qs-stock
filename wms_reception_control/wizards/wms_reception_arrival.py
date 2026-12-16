# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..models.wms_reception_control import CONDITION_SELECTION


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
        domain=lambda self: self.env["res.partner"]._wms_carrier_domain(),
    )
    driver_name = fields.Char()
    # Bon d'entrée (12 octobre 2026) : ce que le gardien relève au portail.
    driver_identity_number = fields.Char(
        string="Driver ID Card Number",
        groups="stock.group_stock_user",
    )
    seal_number = fields.Char(string="Seal Number")
    vehicle_temperature = fields.Float(
        string="Vehicle Temperature (°C)",
        digits=(16, 1),
    )
    vehicle_condition = fields.Selection(
        selection=CONDITION_SELECTION, string="Vehicle Condition"
    )
    arrival_datetime = fields.Datetime(
        string="Arrival",
        required=True,
        default=fields.Datetime.now,
    )

    @api.model
    def default_get(self, fields_list):
        """Pré-remplir chauffeur et température de ce que la réception porte.

        Un champ laissé tel quel garde la valeur déjà notée ; un 0 °C saisi
        reste 0 °C (un Float ne distingue pas « vide » de zéro).
        """
        values = super().default_get(fields_list)
        picking = self.env["stock.picking"].browse(values.get("picking_id"))
        for wizard_field, picking_field in (
            ("driver_name", "wms_driver_name"),
            ("vehicle_temperature", "wms_temperature"),
        ):
            if (
                picking
                and wizard_field in fields_list
                and picking_field in picking._fields
                and picking[picking_field]
            ):
                values[wizard_field] = picking[picking_field]
        return values

    def action_register(self):
        self.ensure_one()
        picking = self.picking_id
        picking.lock_for_update()
        picking.invalidate_recordset(["wms_reception_control_ids"])
        if picking.picking_type_code != "incoming":
            raise UserError(_("Only an incoming reception has an arrival."))
        if not picking.wms_reception_control_ids:
            self.env["wms.reception.control"].create(self._control_vals())
        refusal = picking._wms_confirm_at_arrival()
        action = picking.action_wms_control_reception()
        if not refusal:
            return action
        # L'arrivée reste enregistrée ; l'opérateur lit ce qu'il doit
        # compléter avant que la réception ne s'ouvre au scan.
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Arrival recorded"),
                "message": _(
                    "The reception is not ready to scan yet: %(reason)s "
                    'Complete it, then click "Mark as To Do".',
                    reason=refusal,
                ),
                "type": "warning",
                "sticky": True,
                # Le serveur ne complète que l'action qu'il rend (web
                # clean_action) : le client exécute ``next`` tel quel et
                # lit ``views``, absent d'une action construite en Python.
                "next": dict(action, views=[(False, "form")]),
            },
        }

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
            "driver_identity_number": self.driver_identity_number,
            "seal_number": self.seal_number,
            "vehicle_temperature": self.vehicle_temperature,
            "vehicle_condition": self.vehicle_condition,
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
