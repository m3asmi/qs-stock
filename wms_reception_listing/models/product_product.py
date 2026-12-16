# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, models

from odoo.addons.wms_security.models.product_product import _wms_code, _wms_code_domain


class ProductProduct(models.Model):
    _inherit = "product.product"

    @api.model
    def _wms_find_by_reference(self, reference, company=None, owner=None):
        """The catalogue article whose internal reference or barcode is ``reference``.

        Never by name: two articles can carry close names, and serving the
        wrong one is the defect this lookup prevents. Never creates an article
        from imported data.

        ``company``: the document's company. Only its articles and the shared
        ones (no company) are found: an article of another company the user
        also works in stays unknown, so the line is rejected as an unknown
        article instead of failing the company check. ``None``: no company
        filter, the caller's environment decides.

        ``owner``: the document's client (CDC v3 §12.1, two clients may use
        the same reference). Its own article first, then a shared one (no
        client owner); an article of another client is never returned.
        ``None``: no client filter.

        An article without internal reference, such as a variant Odoo
        generated, is never returned, even by its barcode: it serves nothing
        until its form gets its reference (decision of 17/11). Under a 3PL
        company (``company``, else the current one) this holds for every
        article, a shared one included (wms_security
        `_wms_missing_reference_for_use`). A reference made of spaces counts
        as none.

        The internal reference is compared without its surrounding spaces, as
        its uniqueness is (wms_security `_wms_code`): an existing ' REF ' is
        the article REF. Case still counts; the barcode is compared exactly.
        """
        code = _wms_code(reference)
        # Candidats exacts seulement (wms_security `_wms_code_domain`) : une
        # référence `%` ou `_` ne charge pas le catalogue (relecture, tour 17).
        domain = [("barcode", "=", reference)]
        if code:
            domain = ["|", *_wms_code_domain(self, [code])] + domain
        if company is not None:
            domain.append(("company_id", "in", [False, company.id]))

        def matches(product):
            return (code and _wms_code(product.default_code) == code) or (
                product.barcode == reference
            )

        if owner is None:
            return self._wms_first_usable(domain, matches, company)
        own = self.browse()
        if owner:
            own = self._wms_first_usable(
                domain + [("wms_owner_id", "=", owner.id)], matches, company
            )
        return own or self._wms_first_usable(
            domain + [("wms_owner_id", "=", False)], matches, company
        )

    @api.model
    def _wms_first_usable(self, domain, matches, company=None):
        found = self.search(domain).filtered(matches)
        return (found - found._wms_missing_reference_for_use(company))[:1]
