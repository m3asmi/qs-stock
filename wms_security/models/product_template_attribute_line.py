# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models

from .product_template import TEMPLATE_CHECK_KEY, wms_cursor_mark


class ProductTemplateAttributeLine(models.Model):
    _inherit = "product.template.attribute.line"

    # Un article qui perd toutes ses lignes d'attribut redevient simple : sa
    # référence est jugée comme après l'écriture de l'article
    # (product_template.py, `_wms_check_template_references`), une fois, après
    # la régénération de ses variantes. Sous l'écriture ou la création de
    # l'article, c'est elle qui juge, à sa fin.

    def write(self, vals):
        templates = self.product_tmpl_id
        with wms_cursor_mark(self.env, TEMPLATE_CHECK_KEY):
            result = super().write(vals)
        if "active" in vals:
            templates._wms_check_line_templates()
        return result

    def unlink(self):
        templates = self.product_tmpl_id
        # Odoo archive les lignes qu'il ne peut supprimer, par `write` : jugé
        # une seule fois, ici, après la régénération des variantes.
        with wms_cursor_mark(self.env, TEMPLATE_CHECK_KEY):
            result = super().unlink()
        templates._wms_check_line_templates()
        return result
