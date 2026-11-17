# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models
from odoo.exceptions import UserError

# Une demande dont le bon n'est pas encore généré : ses lignes acceptées
# serviront l'article qualifié à la génération. Une fois le bon généré, il
# réserve le stock du client de la demande (propriétaire du quant).
OPEN_REQUEST_STATES = ("draft", "proposed")


class ProductTemplate(models.Model):
    _inherit = "product.template"

    def _wms_check_owner_change(self, owner, products=None):
        """Une ligne acceptée d'une demande ouverte d'un autre client ne sert
        pas un article donné à ``owner`` (CDC v3 §12.1)."""
        result = super()._wms_check_owner_change(owner, products=products)
        # sudo : la demande d'un autre client bloque même si l'utilisateur ne
        # la lit pas ; seul son numéro est nommé.
        line = (
            self.env["wms.outbound.request.line"]
            .sudo()
            .search(
                self._wms_owner_change_domain(products)
                + [
                    ("state", "=", "accepted"),
                    ("request_id.state", "in", OPEN_REQUEST_STATES),
                    ("request_id.owner_id", "!=", owner.id),
                ],
                limit=1,
            )
        )
        if line:
            raise UserError(
                self.env._(
                    "Article %(product)s is used by outbound request %(document)s of "
                    "another client: it cannot be given to %(owner)s while that "
                    "request is open.",
                    product=line.product_id.display_name,
                    document=line.request_id.name,
                    owner=owner.display_name,
                )
            )
        return result
