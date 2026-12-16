# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models
from odoo.exceptions import UserError

# Un listing qui n'a pas encore créé sa réception : ses lignes valides
# serviront l'article qualifié à la confirmation.
OPEN_LISTING_STATES = ("draft", "analyzed")


class ProductTemplate(models.Model):
    _inherit = "product.template"

    def _wms_check_owner_change(self, owner, products=None):
        """Une ligne valide d'un listing ouvert d'un autre client ne sert pas
        un article donné à ``owner`` (CDC v3 §12.1)."""
        result = super()._wms_check_owner_change(owner, products=products)
        # sudo : le listing d'un autre client bloque même si l'utilisateur ne
        # le lit pas ; seul son numéro est nommé.
        line = (
            self.env["wms.reception.listing.line"]
            .sudo()
            .search(
                self._wms_owner_change_domain(products)
                + [
                    ("state", "=", "valid"),
                    ("listing_id.state", "in", OPEN_LISTING_STATES),
                    ("owner_id", "!=", owner.id),
                ],
                limit=1,
            )
        )
        if line:
            raise UserError(
                self.env._(
                    "Article %(product)s is used by listing %(document)s of another "
                    "client: it cannot be given to %(owner)s while that listing is open.",
                    product=line.product_id.display_name,
                    document=line.listing_id.name,
                    owner=owner.display_name,
                )
            )
        return result
