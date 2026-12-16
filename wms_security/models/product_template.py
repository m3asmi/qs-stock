# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from collections import Counter
from contextlib import contextmanager

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .product_product import CREATING_VARIANT_KEY, GENERATING_KEY, _wms_code

# L'écriture ou la création d'un article en cours, qui juge sa référence à sa
# fin : les lignes d'attribut qu'elle supprime ou archive ne la jugent pas
# (product_template_attribute_line.py).
TEMPLATE_CHECK_KEY = "wms_security_template_check_pending"


@contextmanager
def wms_cursor_mark(env, key):
    """Compte sur le curseur un appel en cours, hors de portée d'un appel RPC."""
    cache = env.cr.cache
    cache[key] = cache.get(key, 0) + 1
    try:
        yield
    finally:
        cache[key] -= 1


# Une écriture de l'un de ces champs juge à nouveau la référence interne de
# l'article (`_wms_check_template_references`) ; les attributs, parce qu'un
# article qui les perd tous redevient simple. Les autres écritures (nom, prix,
# coût écrit par le stock) ne jugent rien : un article existant sans référence
# ou en doublon reste utilisable jusqu'à ce qu'on touche à sa référence.
REFERENCE_TEMPLATE_FIELDS = frozenset(
    {"default_code", "wms_owner_id", "company_id", "active", "attribute_line_ids"}
)


class ProductTemplate(models.Model):
    _inherit = "product.template"

    # CDC v3 §12.1, décision du client du 17/11 : la référence interne est
    # unique pour un même client, deux clients pouvant employer la même.
    wms_owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client Owner",
        index="btree_not_null",
        check_company=True,
        ondelete="restrict",
        help="The 3PL client this article belongs to. Its internal reference is "
        "unique among the client's active articles of the company. Empty: an "
        "article shared by every client.",
    )
    # Décision du 17/11 : la fiche exige la référence interne d'un article d'une
    # société 3PL, ou d'un article sans société sous une société courante 3PL.
    # Pour ce dernier, l'exigence n'est que celle de l'écran : l'ORM ne le
    # refuse pas (product_product.py, `_wms_reference_required`).
    wms_reference_required_ui = fields.Boolean(
        compute="_compute_wms_reference_required_ui",
    )

    @api.depends("company_id.wms_3pl")
    @api.depends_context("company")
    def _compute_wms_reference_required_ui(self):
        current_3pl = self.env.company.wms_3pl
        for template in self:
            company = template.company_id
            template.wms_reference_required_ui = company.wms_3pl if company else current_3pl

    @api.model_create_multi
    def create(self, vals_list):
        with wms_cursor_mark(self.env, TEMPLATE_CHECK_KEY):
            templates = super().create(vals_list)
        # `super` écrit la référence de l'article sur sa variante unique en fin
        # de création (product/models/product_template.py:822-829) : juger
        # ensuite.
        templates._wms_check_template_references()
        return templates

    def _wms_check_line_templates(self):
        """Jugés après un changement de leurs lignes d'attribut, sauf sous
        l'écriture ou la création de l'article, qui juge à sa fin."""
        if not self.env.cr.cache.get(TEMPLATE_CHECK_KEY):
            self.exists()._wms_check_template_references()

    def _wms_check_template_references(self):
        """La règle de la référence interne d'un article (CDC v3 §12.1), jugée
        après toute création et toute écriture de REFERENCE_TEMPLATE_FIELDS.

        Avec des attributs : ses variantes, générées par Odoo, peuvent naître
        sans référence (décision (b) du 17/11) ; l'unicité seule est jugée.
        Sans attribut : si sa référence est obligatoire (product_product.py,
        `_wms_reference_required`), chaque variante en porte une ; sans
        variante (`create_product_product=False`), l'article lui-même. Sauf
        sous la création d'une variante, qui juge la sienne (product_product.py).
        La référence de l'article sans variante est unique comme celle d'une
        variante (relecture, tour 16, I3).
        """
        plain = self.filtered(lambda template: not template.attribute_line_ids)
        plain.product_variant_ids._wms_check_internal_reference()
        (self - plain).product_variant_ids._wms_check_internal_reference(required=False)
        if self.env.cr.cache.get(CREATING_VARIANT_KEY):
            return
        required = plain.filtered(
            lambda template: not template.product_variant_ids
            and template.active
            and (template.company_id.wms_3pl or template.wms_owner_id)
        )
        missing = required.filtered(lambda template: not _wms_code(template.default_code))
        if missing:
            raise ValidationError(
                self.env._(
                    "An internal reference is required on every article of a 3PL "
                    "company or of a client. Articles without one: %(products)s",
                    products=", ".join(missing.mapped("display_name")),
                )
            )
        self.env["product.product"]._wms_check_unique_references(required)

    def _set_default_code(self):
        # À la création d'un article à une seule valeur d'attribut, la ligne
        # d'attribut génère la variante avant cet inverse, qui lui écrirait une
        # référence vide (product/models/product_template.py:651-654) : une
        # écriture de l'utilisateur, refusée. Écrire « aucune référence » sur une
        # variante qui n'en a pas ne change rien : elle est sautée.
        unchanged = self.filtered(
            lambda template: len(template.product_variant_ids) == 1
            and not template.default_code
            and not template.product_variant_ids.default_code
        )
        return super(ProductTemplate, self - unchanged)._set_default_code()

    def write(self, vals):
        # Un lot prend la société de son article par un calcul, sans passer par
        # `stock.lot.write` : la garde du lot (stock_lot.py) est donc tenue ici
        # aussi. sudo : un lot d'une société que l'utilisateur ne voit pas compte.
        guarded = self.env["stock.lot"]
        if "company_id" in vals:
            guarded = (
                self.env["stock.lot"]
                .sudo()
                .search([("product_id.product_tmpl_id", "in", self.ids)])
                ._wms_guarded_lots()
            )
        if vals.get("wms_owner_id"):
            self._wms_check_owner_change(self.env["res.partner"].browse(vals["wms_owner_id"]))
        with wms_cursor_mark(self.env, TEMPLATE_CHECK_KEY):
            result = super().write(vals)
        if (
            guarded - guarded._wms_guarded_lots()
            and not self.env["stock.lot"]._wms_may_delete()
        ):
            raise UserError(
                self.env._("Only a stock manager can move a lot out of a 3PL company.")
            )
        if not REFERENCE_TEMPLATE_FIELDS.isdisjoint(vals):
            self._wms_check_template_references()
        return result

    def _wms_check_owner_change(self, owner, products=None):
        """Point d'entrée : refuser de donner ces articles au client ``owner``.

        Chaque module dont un document ouvert sert un article à son client
        (listing de réception, demande de sortie) refuse ici le changement
        quand ce document est celui d'un autre client (CDC v3 §12.1). Rendre
        l'article partagé n'appelle pas ce contrôle. ``products`` : les seules
        variantes concernées (une variante déplacée vers l'article d'un autre
        client, product_product.py) ; sinon toutes celles de ces articles.
        """
        return None

    def _wms_owner_change_domain(self, products=None):
        """Les lignes de document visées par `_wms_check_owner_change`."""
        if products is not None:
            return [("product_id", "in", products.ids)]
        return [("product_id.product_tmpl_id", "in", self.ids)]

    def _create_variant_ids(self):
        with self._wms_generating_variants():
            return super()._create_variant_ids()

    def _create_product_variant(self, combination, log_warning=False):
        with self._wms_generating_variants():
            return super()._create_product_variant(combination, log_warning=log_warning)

    @contextmanager
    def _wms_generating_variants(self):
        """Marque ces articles pendant qu'Odoo génère leurs variantes.

        Décision du 17/11 : une variante générée par Odoo (attributs de
        l'article, variante dynamique) peut naître sans référence
        (product_product.py, `_wms_not_generated`). La marque vit sur le
        curseur et non dans le contexte, qu'un appel RPC peut fournir.
        """
        generating = self.env.cr.cache.setdefault(GENERATING_KEY, Counter())
        generating.update(self.ids)
        try:
            yield
        finally:
            generating.subtract(self.ids)
            for template_id in self.ids:
                if generating[template_id] <= 0:
                    del generating[template_id]
