# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, models


class StockQuant(models.Model):
    _inherit = "stock.quant"

    @api.model
    def _read_group(self, domain, *args, **kwargs):
        # Le filtre « Produits disponibles » du rapport de stock cherche par
        # qty_available : stock_owner_restriction y force alors le stock sans
        # propriétaire, même sous skip_restricted_owner. Le rapport compte
        # tous les propriétaires, sa recherche aussi.
        if self.env.context.get("skip_restricted_owner"):
            self = self.with_context(force_restricted_owner_id=None)
        return super()._read_group(domain, *args, **kwargs)
