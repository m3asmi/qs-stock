# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from collections import Counter

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import SQL

MANAGER_GROUP = "wms_security.group_responsable_logistique"
# Les articles dont Odoo génère les variantes, marqués sur le curseur
# (product_template.py, `_wms_generating_variants`).
GENERATING_KEY = "wms_security_generating_variants"
# Une variante en cours de création, dont l'article naît sans variante
# (product_template.py, `create`).
CREATING_VARIANT_KEY = "wms_security_creating_variant"

# Une écriture de l'un de ces champs de la variante juge à nouveau sa référence
# interne ; le client et la société s'écrivent sur l'article (product_template.py).
REFERENCE_VARIANT_FIELDS = frozenset({"default_code", "active", "product_tmpl_id"})

# The accounting side of the report, the only part that needs sudo. The journal
# items themselves (stock_fifo_real_time_aml_ids) stay out: the manager cannot
# read them, and writing them onto the user's records raises an AccessError.
ACCOUNT_FIELDS = ("account_value", "account_qty_at_date")
# What the OCA compute reads on the sudo records for the stock side.
STOCK_FIELDS = ("qty_available", "total_value", "stock_move_ids")


# Les seuls blancs qui entourent une référence interne sans en faire partie,
# ôtés en Python (`_wms_code`) comme en SQL (`_wms_code_domain`, `btrim`) : une
# seule définition, pour que l'unicité et la recherche jugent pareil. Une espace
# Unicode (insécable, cadratin) fait partie de la référence (relecture, tour 18).
SQL_BLANKS = " \t\n\r\x0b\x0c"


def _wms_code(code):
    """Une référence interne sans les blancs `SQL_BLANKS` autour ; vide : absente."""
    return (code or "").strip(SQL_BLANKS)


def _wms_code_domain(model, codes):
    """Le domaine des lignes de ``model`` (article ou variante) dont la référence
    interne, sans ses blancs autour, est exactement l'un des ``codes``.

    Comparaison exacte en SQL, paramétrée : `%` ou `_` ne désigne que lui-même
    et les candidats sont les seuls articles de cette référence, jamais le
    catalogue (relecture, tour 17). Ni droits, ni archivage, ni société ici :
    le `search` de l'appelant les applique sur ces ids.
    """
    codes = sorted({code for code in codes if code})
    if not codes:
        return [("id", "in", [])]
    rows = model.env.execute_query(
        SQL(
            "SELECT id FROM %s WHERE btrim(default_code, %s) = ANY(%s)",
            SQL.identifier(model._table),
            SQL_BLANKS,
            codes,
            to_flush=model._fields["default_code"],
        )
    )
    return [("id", "in", [row[0] for row in rows])]


class ProductProduct(models.Model):
    _inherit = "product.product"

    # Calculé sur la variante elle-même : une variante nouvelle de la fiche
    # n'a pas encore d'article où lire le champ de product_template.py.
    wms_reference_required_ui = fields.Boolean(
        compute="_compute_wms_reference_required_ui",
    )

    @api.depends("company_id.wms_3pl")
    @api.depends_context("company")
    def _compute_wms_reference_required_ui(self):
        current_3pl = self.env.company.wms_3pl
        for product in self:
            company = product.company_id
            product.wms_reference_required_ui = company.wms_3pl if company else current_3pl

    @api.model_create_multi
    def create(self, vals_list):
        # La variante crée son article (`_inherits`) sans variante : la
        # référence est jugée ici, sur la variante, et non par l'article
        # (product_template.py, `create`). Marque sur le curseur, hors de
        # portée d'un appel RPC.
        cache = self.env.cr.cache
        cache[CREATING_VARIANT_KEY] = cache.get(CREATING_VARIANT_KEY, 0) + 1
        try:
            products = super().create(vals_list)
        finally:
            cache[CREATING_VARIANT_KEY] -= 1
        products._wms_check_touched_references()
        return products

    def write(self, vals):
        if vals.get("product_tmpl_id"):
            self._wms_check_template_move(vals["product_tmpl_id"])
        result = super().write(vals)
        if not REFERENCE_VARIANT_FIELDS.isdisjoint(vals):
            # L'activation des variantes par leur génération n'est pas une
            # écriture de l'utilisateur ; une réactivation hors génération l'est.
            self._wms_check_touched_references()
        return result

    def _wms_check_template_move(self, template_id):
        """Déplacer une variante vers l'article d'un autre client la donne à ce
        client : le contrôle du changement de client de l'article
        (product_template.py, `_wms_check_owner_change`) vaut pour elle seule.
        Vers un article partagé, rien n'est contrôlé, comme rendre l'article
        partagé (CDC v3 §12.1)."""
        # sudo : le client de l'article cible seul est lu.
        owner_id = self.env["product.template"].browse(template_id).sudo().wms_owner_id.id
        if not owner_id:
            return
        owner = self.env["res.partner"].browse(owner_id)
        moved = self.filtered(lambda product: product.wms_owner_id != owner)
        for template, products in moved.grouped("product_tmpl_id").items():
            template._wms_check_owner_change(owner, products=products)

    def _wms_check_touched_references(self):
        """Une variante générée par Odoo peut naître sans référence ; si elle en
        porte une (variante archivée réactivée), son unicité est jugée."""
        others = self._wms_not_generated()
        others._wms_check_internal_reference()
        (self - others)._wms_check_internal_reference(required=False)

    def _wms_reference_required(self):
        """Les variantes dont la référence interne est obligatoire et unique.

        CDC v3 §12.1 : un article actif d'une société 3PL, ou d'un client. Un
        article sans société ni client n'est pas refusé ici, quelle que soit la
        société courante (décision du 17/11) : la fiche seule lui demande sa
        référence sous une société 3PL (`wms_reference_required_ui`). Une société
        hors 3PL garde Odoo seul.
        """
        return self.filtered(
            lambda product: product.active
            and (product.company_id.wms_3pl or product.wms_owner_id)
        )

    def _wms_missing_reference(self):
        """Les variantes dont la référence est obligatoire et absente ; une
        référence faite d'espaces est absente (CDC v3 §12.1)."""
        return self._wms_reference_required().filtered(
            lambda product: not _wms_code(product.default_code)
        )

    def _wms_missing_reference_for_use(self, company=None):
        """Les variantes qu'un document de ``company`` ne peut pas servir, faute
        de référence interne (relecture, tour 13).

        La création garde ses règles (`_wms_reference_required` : un article
        partagé sans société naît librement) ; l'usage dans un document d'une
        société 3PL (listing, demande de sortie, stock initial, génération du
        picking, recherche par référence ou code-barres) exige une référence
        de tout article actif, quels que soient sa société et son client. Hors
        3PL, la règle de création seule (I5). ``None`` : la société courante.
        """
        company = self.env.company if company is None else company
        if not company.wms_3pl:
            return self._wms_missing_reference()
        return self.filtered(
            lambda product: product.active and not _wms_code(product.default_code)
        )

    def _wms_not_generated(self):
        """Les variantes hors de la génération des variantes par Odoo.

        Décision du 17/11 : une variante qu'Odoo génère depuis les attributs de
        son article (`_create_variant_ids`, variantes dynamiques) naît sans
        référence ; la fiche de la variante la demande ensuite. Les articles en
        cours de génération sont marqués sur le curseur par product_template.py,
        hors de portée d'un appel RPC, qui ne transmet que le contexte.
        """
        generating = self.env.cr.cache.get(GENERATING_KEY)
        if not generating:
            return self
        return self.filtered(lambda product: product.product_tmpl_id.id not in generating)

    def _wms_check_internal_reference(self, required=True):
        """Référence obligatoire, unique par (client, société) parmi les articles actifs.

        Vérifiée sur les variantes touchées seulement : une base existante garde
        ses articles sans référence ou en doublon jusqu'à ce qu'on écrive leur
        référence, leur client, leur société ou leur activité. Pas de contrainte
        SQL : elle ferait échouer la mise à niveau sur ces données. Une
        référence faite d'espaces est absente ; les espaces autour ne la
        distinguent pas d'une autre. ``required=False`` : l'unicité seule.
        """
        products = self._wms_reference_required()
        missing = products._wms_missing_reference()
        if missing and required:
            raise ValidationError(
                self.env._(
                    "An internal reference is required on every article of a 3PL "
                    "company or of a client. Articles without one: %(products)s",
                    products=", ".join(missing.mapped("display_name")),
                )
            )
        self._wms_check_unique_references(products - missing)

    @api.model
    def _wms_check_unique_references(self, records):
        """Refuser une référence de ``records`` déjà portée par un autre article
        actif du même (client, société).

        ``records`` : des variantes, ou des articles sans variante
        (`create_product_product=False`, product_template.py), chacun portant
        une référence. Comptent les variantes actives et les articles actifs
        sans variante active : un article à variantes porte la référence de sa
        variante, déjà comptée (relecture, tour 16, I3).
        """
        # sudo : un doublon compte même dans un article que l'utilisateur ne lit
        # pas ; seule la référence en conflit et le client de l'article écrit
        # sont nommés dans le message.
        Product = self.sudo().with_context(active_test=True)
        Template = self.env["product.template"].sudo().with_context(active_test=True)
        groups = records.grouped(lambda record: (record.company_id, record.wms_owner_id))
        for (company, owner), group in groups.items():
            codes = {_wms_code(code) for code in group.mapped("default_code")}
            scope = [("company_id", "=", company.id), ("wms_owner_id", "=", owner.id)]
            variantless = Template.search(
                _wms_code_domain(Template, codes) + scope
            ).filtered(lambda template: not template.product_variant_ids)
            counts = Counter(
                code
                for code in map(
                    _wms_code,
                    Product.search(_wms_code_domain(Product, codes) + scope).mapped(
                        "default_code"
                    )
                    + variantless.mapped("default_code"),
                )
                if code in codes
            )
            duplicates = sorted(code for code, count in counts.items() if count > 1)
            if duplicates:
                raise ValidationError(
                    self.env._(
                        "Internal reference %(reference)s is already used by another "
                        "active article of %(client)s in %(company)s.",
                        reference=", ".join(duplicates),
                        client=owner.display_name or self.env._("the shared articles"),
                        company=company.display_name or self.env._("every company"),
                    )
                )

    def _compute_inventory_value(self):
        if self.env.su or not self.env.user.has_group(MANAGER_GROUP):
            return super()._compute_inventory_value()
        # The OCA report requires read access on journal items before it sums
        # them in SQL (stock_account_valuation_report, product_product.py:58).
        # The logistics manager gets the aggregated figures only, never the
        # journal items themselves: compute under sudo, read-only, then copy
        # the accounting results onto the user's records. Sudo does not check
        # the companies of the context, so they are read here as the user first.
        privileged = self.sudo().with_context(
            allowed_company_ids=self.env.companies.ids
        )
        super(ProductProduct, privileged)._compute_inventory_value()
        accounting = {
            source.id: (
                {fname: source[fname] for fname in ACCOUNT_FIELDS},
                source.valuation_move_ids.ids,
            )
            for source in privileged
        }
        # The stock side (quantities, values, valued moves) is read as the user,
        # so a location or warehouse in the context stays under the user's rules.
        # The cache does not tell sudo values apart: drop what the sudo compute read.
        self.invalidate_recordset(STOCK_FIELDS)
        to_date = self.env.context.get("at_date", False)
        valued = self.with_context(to_date=to_date) if to_date else self
        for product, own in zip(self, valued, strict=True):
            values, move_ids = accounting[product.id]
            for fname, value in values.items():
                product[fname] = value
            # Even an empty Many2many write checks read on journal items
            # (orm/fields_relational.py:1588-1594): set it through sudo.
            product.sudo().stock_fifo_real_time_aml_ids = self.env["account.move.line"]
            product.valuation_move_ids = (
                self.env["stock.move"].browse(move_ids)._filtered_access("read")
            )
            product.stock_value = own.total_value
            product.qty_at_date = own.qty_available
            if product.valuation == "real_time":
                product.valuation_discrepancy = (
                    product.stock_value - product.account_value
                )
                product.qty_discrepancy = (
                    product.qty_at_date - product.account_qty_at_date
                )
            else:
                product.valuation_discrepancy = 0.0
                product.qty_discrepancy = 0.0
        return None
