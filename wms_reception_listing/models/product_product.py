# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, models


class ProductProduct(models.Model):
    _inherit = "product.product"

    @api.model
    def _wms_find_by_reference(self, reference, company=None):
        """The catalogue article whose internal reference or barcode is ``reference``.

        Never by name: two articles can carry close names, and serving the
        wrong one is the defect this lookup prevents. Never creates an article
        from imported data.

        ``company``: the document's company. Only its articles and the shared
        ones (no company) are found: an article of another company the user
        also works in stays unknown, so the line is rejected as an unknown
        article instead of failing the company check. ``None``: no company
        filter, the caller's environment decides.
        """
        domain = ["|", ("default_code", "=", reference), ("barcode", "=", reference)]
        if company is not None:
            domain.append(("company_id", "in", [False, company.id]))
        return self.search(domain, limit=1)
