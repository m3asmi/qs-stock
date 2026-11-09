# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Ajout manuel d'une ligne à une demande de sortie.

Une commande client passée par téléphone n'a pas de fichier : la ligne se
saisit à la main. Elle n'échappe pas pour autant aux règles de l'import
(INV-127, INV-128) — la qualification est celle de l'assistant d'import,
appelée pour une seule ligne, avec les lignes déjà acceptées de la demande
comptées comme engagements.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..models.security import with_server_guard


class WmsOutboundLineAdd(models.TransientModel):
    _name = "wms.outbound.line.add"
    _description = "Outbound Request — Add a Line"

    request_id = fields.Many2one(
        comodel_name="wms.outbound.request", required=True, readonly=True
    )
    product_id = fields.Many2one(
        comodel_name="product.product", string="Article", required=True
    )
    lot_id = fields.Many2one(
        comodel_name="stock.lot",
        string="Lot",
        domain="[('product_id', '=', product_id)]",
        help="Laisser vide : la stratégie de la demande choisit le lot.",
    )
    # Float, pas Integer : un Integer tronquerait 2,5 en 2 avant la règle de
    # l'import, qui refuse un demi-carton au lieu de l'arrondir.
    quantity = fields.Float(string="Quantity (cartons)", required=True, default=1)
    client_ref = fields.Char(string="Client Reference")

    @api.onchange("product_id")
    def _onchange_product_id(self):
        if self.lot_id and self.lot_id.product_id != self.product_id:
            self.lot_id = False

    def action_add(self):
        self.ensure_one()
        request = self.request_id
        # Deux saisies simultanées (ajout ou import) liraient les mêmes
        # engagements : la demande est verrouillée ; la seconde est refusée
        # avec un message qui dit quoi faire (_wms_lock_for_edit).
        request._wms_lock_for_edit()
        if request.state != "draft":
            raise UserError(
                _("Request %s is no longer a draft: lines can no longer be added.", request.name)
            )
        importer = self.env["wms.outbound.request.import"]
        seen_keys, committed_product, committed_lot = self._engagements(importer)
        quantity_ok, quantity = importer._coerce_quantity(self.quantity)
        parsed = {
            "client_ref": (self.client_ref or "").strip(),
            "product_ref": self.product_id.default_code or "",
            "product_name": self.product_id.name,
            "quantity_ok": quantity_ok,
            "quantity": quantity,
            "unit": "",
            "pallet_ref": "",
            "lot_name": self.lot_id.name or "",
            "expiry_date": False,
        }
        sequence = max(request.line_ids.mapped("sequence"), default=0) + 1
        vals = importer._qualify_one(
            request,
            sequence,
            parsed,
            seen_keys,
            {},
            committed_product,
            committed_lot,
            {},
            product=self.product_id,
            manual=True,
        )
        with_server_guard(self.env["wms.outbound.request.line"]).create(vals)
        return {
            "type": "ir.actions.act_window",
            "res_model": "wms.outbound.request",
            "res_id": request.id,
            "view_mode": "form",
            "target": "current",
        }

    def _engagements(self, importer):
        """Ce que les lignes acceptées de la demande ont déjà promis."""
        seen_keys = set()
        committed_product = {}
        committed_lot = {}
        for line in self.request_id.line_ids.filtered(
            lambda line: line.state == "accepted"
        ):
            seen_keys.add(
                importer._duplicate_key(line.product_id, line.lot_name, line.pallet_id)
            )
            committed_product[line.product_id.id] = (
                committed_product.get(line.product_id.id, 0) + line.quantity
            )
            if line.lot_id:
                key = (line.product_id.id, line.lot_id.id)
                committed_lot[key] = committed_lot.get(key, 0) + line.quantity
        return seen_keys, committed_product, committed_lot
