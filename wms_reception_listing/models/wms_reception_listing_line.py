# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import math
import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import float_round

from .security import SERVER_GUARD, SERVER_GUARD_CONTEXT_KEY, has_server_guard


_BUSINESS_FIELDS = {
    "sequence",
    "client_ref",
    "product_ref",
    "product_id",
    "product_name",
    "quantity",
    "cartons_per_pallet",
    "pallet_ref",
    "lot_name",
    "lot_id",
    "expiry_date",
    "declared_value",
    "dimension_name",
    "weight",
    "unit_price_kg",
    "production_date",
    "missing_dlc",
    "missing_lot",
}

# Ce qu'une ligne rejetée d'un listing qui n'est plus analysé laisse écrire :
# son détail de motif, réservé au serveur (mise à jour 20.0.2.2.0), qui ne
# change pas le rapport d'import.
_CLOSED_REJECTED_WRITABLE = frozenset({"rejection_detail"})

# La catégorie de chaque clé de motif : le préfixe que lisent les compteurs.
_REJECTION_CODES = {
    "row_not_interpretable": "missing: ",
    "invalid_numeric": "missing: ",
    "negative_value": "missing: ",
    "client_ref_required": "missing: ",
    "product_ref_required": "missing: ",
    "quantity_not_positive": "missing: ",
    "unknown_product": "unknown_product: ",
    "duplicate_in_file": "duplicate: ",
    "duplicate_in_listing": "duplicate: ",
    "already_imported": "duplicate: ",
    "pallet_several_products": "inconsistent: ",
    "pallet_conflicting_totals": "inconsistent: ",
    "pallet_total_mismatch": "inconsistent: ",
    "pallet_several_lots": "inconsistent: ",
}


def rejection_categories(env):
    """Le libellé de chaque préfixe de motif, dans la langue de ``env`` : ce que
    l'écran montre à la place du préfixe enregistré, que les compteurs lisent.
    Partagé avec la reprise du stock initial, dont les motifs portent les mêmes
    préfixes."""
    return {
        "missing:": env._("Missing data: "),
        "duplicate:": env._("Duplicate: "),
        "unknown_product:": env._("Unknown product: "),
        "inconsistent:": env._("Inconsistency: "),
    }


def _template_pattern(template):
    """Le motif rendu par ``template``, ses arguments en groupes."""
    regex = ""
    for part in re.split(r"(%s|%\(\w+\)s)", template):
        if part == "%s":
            regex += "(.+)"
        elif part.startswith("%("):
            regex += "(?P<%s>.+)" % part[2:-2]
        else:
            regex += re.escape(part)
    return re.compile(regex, re.DOTALL)


def _match_rejection(reason, patterns):
    """La clé et les arguments d'un motif enregistré, ou rien."""
    for key, code, pattern in patterns:
        if not reason.startswith(code):
            continue
        match = pattern.fullmatch(reason[len(code):].lstrip())
        if match:
            return {"key": key, "args": match.groupdict() or list(match.groups())}
    return False


class WmsReceptionListingLine(models.Model):
    """Une ligne du Listing client — fichier qualifié, pas encore matière.

    Le couple ``state`` + ``rejection_reason`` porte le rapport d'import :

    * ``valid``     — la ligne a passé les contrôles, palette à créer.
    * ``rejected``  — la ligne a un motif de rejet (``rejection_reason``
                     préfixé par la catégorie : ``missing:``,
                     ``duplicate:``, ``unknown_product:``, ``inconsistent:``).
    * ``imported``  — la palette existe (``pallet_id`` non vide).
    """

    _name = "wms.reception.listing.line"
    _description = "Reception Listing Line"
    _order = "listing_id, sequence, id"
    _rec_name = "display_name"
    # Article, lot et palette d'une autre société que celle de la ligne sont
    # refusés à la création et à l'écriture ; un enregistrement partagé passe.
    _check_company_auto = True

    listing_id = fields.Many2one(
        comodel_name="wms.reception.listing",
        required=True,
        ondelete="cascade",
        index=True,
        check_company=True,
    )
    # La correction d'une ligne ouverte seule suit celle de l'onglet du
    # listing : une ligne rejetée, tant que le listing est analysé.
    listing_state = fields.Selection(related="listing_id.state", string="Listing Status")
    company_id = fields.Many2one(
        related="listing_id.company_id", store=True, readonly=True, index=True,
    )
    owner_id = fields.Many2one(
        related="listing_id.owner_id", store=True, readonly=True, index=True,
    )
    sequence = fields.Integer(string="#", default=10)

    # Champs fichier.
    client_ref = fields.Char(string="Client Reference")
    product_ref = fields.Char(string="Product Reference")
    product_id = fields.Many2one(
        comodel_name="product.product",
        string="Article",
        index=True,
        check_company=True,
    )
    product_name = fields.Char(string="Designation")
    quantity = fields.Integer(string="Quantity (cartons)")
    cartons_per_pallet = fields.Integer(
        string="Cartons per Pallet",
        help="Cartons déclarés sur la palette entière. Si plusieurs lignes "
        "portent le même ``pallet_ref``, la somme de leurs ``quantity`` "
        "doit égaler cette valeur.",
    )
    pallet_ref = fields.Char(string="Pallet Reference", index=True)
    lot_name = fields.Char(string="Lot")
    duplicate_lot_key = fields.Char(
        compute="_compute_duplicate_keys",
        store=True,
        readonly=True,
        index=True,
    )
    duplicate_client_ref_key = fields.Char(
        compute="_compute_duplicate_keys",
        store=True,
        readonly=True,
        index=True,
    )
    duplicate_pallet_ref_key = fields.Char(
        compute="_compute_duplicate_keys",
        store=True,
        readonly=True,
        index=True,
    )
    lot_id = fields.Many2one(
        comodel_name="stock.lot", string="Stock Lot", check_company=True,
    )
    expiry_date = fields.Date(string="DLC")
    declared_value = fields.Float(string="Declared Value")
    dimension_name = fields.Char(string="Dimensions")
    weight = fields.Float(string="Weight (kg)")
    # Poids et prix renseignés, la valeur déclarée en découle (tâche client 69) :
    # voir _wms_apply_unit_price.
    # La précision du prix au kilo de la palette (wms_3pl_billing) ; sans
    # lui, Odoo retombe sur deux décimales (precision_get).
    unit_price_kg = fields.Float(string="Unit Price (kg)", digits="WMS Price per kg")
    # La valeur déclarée du fichier, ou saisie : celle que la ligne reprend
    # quand le poids ou le prix part (tâche client 69). Écrite par le serveur.
    declared_value_entered = fields.Float(
        string="Declared Value (file or typed)", readonly=True
    )
    production_date = fields.Date(string="Production Date")

    # Résultat de la qualification.
    state = fields.Selection(
        selection=[
            ("valid", "Valid"),
            ("rejected", "Rejected"),
            ("imported", "Imported"),
            # Sa réception est annulée : la ligne quitte « importée », donc
            # la clé de doublon (INV-053), et le client peut réannoncer.
            ("cancelled", "Cancelled"),
        ],
        required=True,
        default="valid",
        index=True,
    )
    rejection_reason = fields.Text(string="Rejection Code and Reason")
    # Le motif sans langue : sa clé et ses arguments, relus dans la langue du
    # lecteur. Une ligne rejetée avant ce champ n'en a pas, sans migration :
    # elle affiche son texte enregistré, dans la langue de son import.
    rejection_detail = fields.Json(string="Rejection Detail")
    # Le motif affiché : la catégorie en clair à la place du code, que le
    # motif enregistré garde pour les compteurs du listing.
    rejection_message = fields.Text(
        string="Rejection Reason", compute="_compute_rejection_message"
    )
    # Une ligne valide acceptée avec réserve : son lot existant garde sa DLC.
    wms_warning = fields.Char(string="Warning", readonly=True)
    missing_dlc = fields.Boolean(
        string="DLC à compléter",
        help="Indique que la ligne est importée même sans DLC.",
    )
    missing_lot = fields.Boolean(
        string="Lot à compléter",
        help="Indique que la ligne est importée même sans lot.",
    )
    pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        string="Pallet",
        readonly=True,
        index=True,
        check_company=True,
    )
    display_name = fields.Char(
        compute="_compute_display_name", store=False,
    )

    _qty_non_negative = models.Constraint(
        "CHECK(quantity >= 0)",
        "A line cannot declare a negative quantity.",
    )
    # Database backstop for races on the INV-053 duplicate key. The ORM names
    # it "<table>_imported_duplicate_uniq". A reference is required only
    # for this index: unreferenced lines can be distinct pallets in one listing.
    _imported_duplicate_uniq = models.UniqueIndex(
        "(company_id, owner_id, product_id, duplicate_lot_key, "
        "duplicate_client_ref_key, duplicate_pallet_ref_key) "
        "WHERE state = 'imported' AND duplicate_pallet_ref_key <> ''"
    )

    @api.constrains("declared_value", "weight", "unit_price_kg", "cartons_per_pallet", "state")
    def _check_non_negative_values(self):
        """The declared value insures the pallet, the weight values it and the
        cartons count it: none of them can be negative. Zero stays allowed.

        A rejected line is the quarantine: the import creates it with the value
        of the file, as the import report shows it, and it cannot leave the
        quarantine with it (_get_requalification_missing_reason). Any other
        line, created or moved out of quarantine, is refused here, and a write
        of a negative is refused on every line (write). A Python check rather
        than a column CHECK: rows already stored are left as they are.
        """
        for line in self.filtered(lambda line: line.state != "rejected"):
            for field in self._negative_value_labels():
                if line[field] < 0:
                    line._raise_negative_value(field)

    def _negative_value_labels(self):
        return {
            "declared_value": _("declared value"),
            "weight": _("weight"),
            "unit_price_kg": _("unit price per kg"),
            "cartons_per_pallet": _("cartons per pallet"),
        }

    @api.model
    def _wms_declared_value_from_price(self, weight, unit_price_kg, currency):
        """La valeur déclarée que donnent le poids et le prix au kilo, ou
        ``None`` quand l'un manque : la valeur du fichier, ou saisie, reste.

        Calculée comme celle de la palette (wms_3pl_billing) : le prix à la
        précision qu'il garde une fois enregistré, la valeur arrondie à la
        devise de la société. Un produit hors des nombres finis est refusé."""
        digits = self._fields["unit_price_kg"].get_digits(self.env)
        price = unit_price_kg or 0.0
        if (weight or 0) <= 0 or price <= 0:
            return None
        try:
            # Un nombre fini peut déborder dès son arrondi : le prix à sa
            # précision (1e307), la valeur à la devise (1e308).
            if digits:
                price = float_round(price, precision_digits=digits[1])
            value = weight * price
            value = currency.round(value) if currency else value
        except (OverflowError, ValueError):
            value = math.inf
        if price <= 0:
            # Un prix plus petit que sa précision s'enregistre à zéro.
            return None
        if not math.isfinite(value):
            raise ValidationError(
                _("The weight times the unit price per kg is too large to be a declared value.")
            )
        return value

    @api.model
    def _wms_is_roundable(self, amount, digits=None, currency=None):
        """Un montant fini peut déborder dès son arrondi, à une précision ou à
        une devise (1e308) : Odoo l'arrondit en l'enregistrant ou en le
        comparant, et lève alors une OverflowError au lieu d'un refus."""
        try:
            if amount and currency:
                currency.round(amount)
            elif amount and digits is not None:
                float_round(amount, precision_digits=digits)
        except (OverflowError, ValueError):
            return False
        return True

    @api.model
    def _wms_check_unit_price_roundable(self, price):
        """Odoo arrondit le prix à sa précision en l'écrivant : un prix fini
        qui déborde à cet arrondi (1e307) est refusé avant, en clair."""
        digits = self._fields["unit_price_kg"].get_digits(self.env)
        if digits and not self._wms_is_roundable(price, digits=digits[1]):
            raise ValidationError(_("The unit price per kg is too large."))

    @api.model
    def _wms_check_declared_value_roundable(self, vals, currencies):
        """La valeur déclarée, saisie ou gardée, s'arrondit à la devise : en
        la comparant à celle du prix, puis sur la palette (Monetary). Une
        valeur qui y déborde (1e308) est refusée avant, en clair."""
        for field in ("declared_value", "declared_value_entered"):
            for currency in currencies:
                if not self._wms_is_roundable(vals.get(field), currency=currency):
                    raise ValidationError(_("The declared value is too large."))

    def _wms_line_currency(self):
        self.ensure_one()
        return self.company_id.currency_id or self.env.company.currency_id

    def _wms_line_declared_value_from_price(self):
        self.ensure_one()
        return self._wms_declared_value_from_price(
            self.weight, self.unit_price_kg, self._wms_line_currency()
        )

    def _wms_price_state(self):
        """Avant une écriture : par ligne, si sa valeur déclarée découlait du
        poids et du prix, et cette valeur."""
        return {
            line.id: (
                line._wms_line_declared_value_from_price() is not None,
                line.declared_value,
            )
            for line in self
        }

    def _wms_apply_unit_price(self, vals, before):
        """Poids et prix renseignés, la valeur déclarée est leur produit ; sinon
        c'est la valeur du fichier, ou saisie, qui revient. Sur tout chemin
        d'écriture (saisie, correction, requalification) ; ``before`` vient de
        _wms_price_state, lu avant l'écriture."""
        typed = vals.get("declared_value")
        for line in self:
            value = line._wms_line_declared_value_from_price()
            was_computed, old_value = before[line.id]
            updates = {}
            if "declared_value" in vals and (
                value is None
                or line._wms_line_currency().compare_amounts(typed or 0.0, value)
            ):
                # Une valeur saisie, autre que celle qui découle du prix.
                updates["declared_value_entered"] = typed or 0.0
            elif value is not None and not was_computed:
                # Le prix remplace la valeur de la ligne : elle est gardée.
                updates["declared_value_entered"] = old_value
            if value is not None:
                updates["declared_value"] = value
            elif was_computed and "declared_value" not in vals:
                updates["declared_value"] = updates.get(
                    "declared_value_entered", line.declared_value_entered
                )
            updates = {
                field: amount for field, amount in updates.items() if line[field] != amount
            }
            if updates:
                # Les gardes de write sont passées par l'écriture qui l'a
                # demandé : seules les valeurs qui en découlent s'écrivent ici.
                super(WmsReceptionListingLine, line).write(updates)
        return True

    def _wms_form_value_is_priced(self):
        """Dans le formulaire, avant l'onchange : la valeur affichée découle-t-
        elle d'un prix ? Hors prix, l'onchange de la valeur garde valeur et
        valeur saisie égales ; elles diffèrent donc quand un prix l'a remplacée.
        Seule exception, une ligne d'avant la mise à jour, sans valeur saisie
        gardée (NULL), tant que le formulaire n'y a pas encore appliqué de prix."""
        self.ensure_one()
        if self.declared_value == self.declared_value_entered:
            return False
        origin = self._origin
        legacy = (
            origin
            and origin._wms_line_declared_value_from_price() is None
            and origin.declared_value != origin.declared_value_entered
            and self.declared_value_entered == origin.declared_value_entered
        )
        return not legacy

    @api.onchange("weight", "unit_price_kg")
    def _onchange_unit_price(self):
        for line in self:
            value = line._wms_line_declared_value_from_price()
            priced = line._wms_form_value_is_priced()
            if value is not None:
                if not priced:
                    # Le prix remplace la valeur : gardée pour revenir s'il part,
                    # enregistrée ou non.
                    line.declared_value_entered = line.declared_value
                line.declared_value = value
            elif priced:
                # Le prix ou le poids part : la valeur du fichier, ou saisie.
                line.declared_value = line.declared_value_entered

    @api.onchange("declared_value")
    def _onchange_declared_value(self):
        for line in self:
            if line._wms_line_declared_value_from_price() is None:
                # Une valeur saisie sans prix : celle qui reviendra.
                line.declared_value_entered = line.declared_value

    def _raise_negative_value(self, field):
        raise ValidationError(
            _(
                "Listing line %(line)s: the %(field)s cannot be negative.",
                line=self[:1].display_name or "",
                field=self._negative_value_labels()[field],
            )
        )

    @api.model_create_multi
    def create(self, vals_list):
        if not has_server_guard(self):
            raise AccessError(_("Listing lines can only be created by the import wizard."))
        for vals in vals_list:
            self._wms_check_unit_price_roundable(vals.get("unit_price_kg"))
            vals.setdefault("declared_value_entered", vals.get("declared_value") or 0.0)
            listing = self.env["wms.reception.listing"].browse(vals.get("listing_id"))
            currency = listing.company_id.currency_id or self.env.company.currency_id
            self._wms_check_declared_value_roundable(vals, currency)
            value = self._wms_declared_value_from_price(
                vals.get("weight"), vals.get("unit_price_kg"), currency
            )
            if value is not None:
                vals["declared_value"] = value
        lines = super().create(vals_list)
        lines._wms_check_listing_company(lines.listing_id)
        lines._wms_check_company_follows_listing()
        return lines

    def write(self, vals):
        if "listing_id" in vals:
            self._wms_check_listing_company(
                self.env["wms.reception.listing"].browse(vals["listing_id"])
            )
        if {
            "state", "pallet_id", "rejection_reason", "rejection_detail", "wms_warning",
            "duplicate_lot_key", "duplicate_client_ref_key", "duplicate_pallet_ref_key",
            "declared_value_entered",
        }.intersection(vals) and not has_server_guard(self):
            raise AccessError(_("Listing line qualification and import state are server-managed."))
        # Une ligne importée ne change plus, sauf son annulation par le serveur
        # quand sa réception est annulée ; une ligne annulée ne change plus.
        cancelling = vals == {"state": "cancelled"} and has_server_guard(self)
        if (
            self.filtered(lambda line: line.state in ("imported", "cancelled"))
            and vals
            and not cancelling
        ):
            raise AccessError(_("An imported listing line cannot be altered."))
        valid = self.filtered(lambda line: line.state == "valid")
        business = _BUSINESS_FIELDS.intersection(vals)
        if valid and business:
            # Seule sa valeur déclarée s'écrit sur une ligne valide, tant que
            # son listing est analysé : un fichier sans valeur se complète
            # avant « Confirmer » (recette client du 29 octobre 2026, REC-00008).
            # Le verrou du listing, celui de la confirmation, rend l'état lu sûr.
            typing_value = business == {"declared_value"} and "listing_id" not in vals
            if typing_value:
                valid.listing_id._wms_lock_for_edit()
                typing_value = not valid.listing_id.filtered(
                    lambda listing: listing.state != "analyzed"
                )
            if not typing_value:
                raise AccessError(
                    _(
                        "An analyzed valid listing line cannot be altered, except its "
                        "declared value. Only rejected lines may be corrected and "
                        "requalified."
                    )
                )
        # La règle de la fiche, pour toute écriture : une ligne rejetée ne se
        # corrige que dans un listing analysé (guide client, fiche A.2). Hors de
        # là, seule la liste blanche s'écrit, tout autre champ, futur ou lié
        # stocké (owner_id), est refusé. Déplacée, la ligne doit quitter un
        # listing analysé et entrer dans un autre. Le verrou du listing, celui
        # de la confirmation, rend l'état lu sûr.
        rejected = self.filtered(lambda line: line.state == "rejected")
        if rejected and set(vals) - _CLOSED_REJECTED_WRITABLE:
            listings = rejected.listing_id
            if "listing_id" in vals:
                listings |= self.env["wms.reception.listing"].browse(vals["listing_id"])
            listings._wms_lock_for_edit()
            if listings.filtered(lambda listing: listing.state != "analyzed"):
                raise AccessError(_(
                    "A rejected listing line can only be corrected while its listing is analyzed."
                ))
        # Corriger une ligne en quarantaine ne peut pas y écrire un négatif.
        for field in self._negative_value_labels():
            if (vals.get(field) or 0) < 0:
                self._raise_negative_value(field)
        if "unit_price_kg" in vals:
            self._wms_check_unit_price_roundable(vals["unit_price_kg"])
        if {"declared_value", "declared_value_entered"}.intersection(vals):
            currencies = self.mapped(lambda line: line._wms_line_currency())
            if "listing_id" in vals:
                currencies |= self.env["wms.reception.listing"].browse(
                    vals["listing_id"]
                ).company_id.currency_id
            self._wms_check_declared_value_roundable(vals, currencies)
        # Le listing, donc la société, change la devise où la valeur s'arrondit
        # (la société d'une ligne suit son listing : elle ne s'écrit pas seule).
        pricing = {
            "weight", "unit_price_kg", "declared_value", "listing_id",
        }.intersection(vals)
        before = self._wms_price_state() if pricing else {}
        res = super().write(vals)
        if "company_id" in vals:
            self._wms_check_company_follows_listing()
        if {"listing_id", "company_id"}.intersection(vals):
            # Odoo ne contrôle que les champs écrits : déplacée, la ligne prend
            # la société de son nouveau listing, et son article, son lot et sa
            # palette, non écrits, doivent y être contrôlés de nouveau.
            self._check_company()
        # Après les contrôles de société : la valeur ne se recalcule que sur
        # une ligne restée dans la société de son listing.
        if pricing:
            self._wms_apply_unit_price(vals, before)
        return res

    def _wms_check_company_follows_listing(self):
        """La société d'une ligne est celle de son listing. Le champ lié, en
        lecture seule, n'a pas d'inverse : une valeur écrite directement serait
        gardée telle quelle, d'où ce contrôle sur les lignes écrites."""
        if not self.env.su and self.sudo().filtered(
            lambda line: line.company_id != line.listing_id.company_id
        ):
            raise AccessError(_("The company of a listing line always follows its listing."))

    def _wms_check_listing_company(self, listings):
        """Une ligne ne passe qu'au listing d'une société où l'utilisateur
        travaille. La règle des sociétés ne filtre qu'avant l'écriture, et
        ``check_company`` sur ``listing_id`` n'y peut rien : la société de la
        ligne suit celle de son listing, les deux restent toujours d'accord."""
        if self.env.su:
            return
        # sudo : le listing visé peut être hors de portée de l'utilisateur ;
        # seule sa société est lue.
        if listings.sudo().company_id - self.env.companies:
            raise AccessError(
                _("This listing belongs to a company you are not allowed to work in.")
            )

    def unlink(self):
        if not has_server_guard(self):
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise AccessError(_("Listing lines cannot be deleted outside the import workflow."))
        return super().unlink()

    @api.depends("sequence", "product_ref", "client_ref")
    def _compute_display_name(self):
        for line in self:
            line.display_name = "#%d — %s / %s" % (
                line.sequence or 0,
                line.product_ref or "?",
                line.client_ref or "?",
            )

    @api.depends("rejection_reason", "rejection_detail")
    @api.depends_context("lang")
    def _compute_rejection_message(self):
        categories = rejection_categories(self.env)
        templates = self._rejection_templates()
        for line in self:
            reason = line.rejection_reason or ""
            code = next((c for c in categories if reason.startswith(c)), None)
            if not code:
                line.rejection_message = reason or False
                continue
            detail = line.rejection_detail or {}
            template = templates.get(detail.get("key"))
            if template:
                args = detail.get("args") or ()
                text = template % (args if isinstance(args, dict) else tuple(args))
            else:
                text = reason[len(code):].lstrip()
            line.rejection_message = categories[code] + text

    def _rejection_templates(self):
        """Le texte de chaque clé de motif, dans la langue de l'environnement."""
        return {
            "row_not_interpretable": _(
                "row is not interpretable (no value in any recognised column)."
            ),
            "invalid_numeric": _("numeric value is invalid for: %s."),
            "negative_value": _("value cannot be negative for: %s."),
            "client_ref_required": _("client reference is required."),
            "product_ref_required": _("product reference is required."),
            "quantity_not_positive": _("quantity must be positive."),
            "unknown_product": _(
                "article '%s' is not in the catalogue "
                "(ONSSA category is required and cannot be inferred)."
            ),
            # Vrai pour un fichier importé comme pour une saisie à la main.
            "duplicate_in_file": _("duplicate of an earlier line in the same listing."),
            "duplicate_in_listing": _("duplicate of another line in this listing."),
            "already_imported": _("already imported in another listing."),
            "pallet_several_products": _(
                "pallet '%s' contains multiple products; a pallet "
                "can contain only one article."
            ),
            "pallet_conflicting_totals": _(
                "pallet '%s' has conflicting declared carton totals."
            ),
            "pallet_total_mismatch": _(
                "lines for pallet '%(ref)s' sum %(total)s cartons "
                "but declared total is %(declared)s (INV-064)."
            ),
            "pallet_several_lots": _(
                "pallet '%s' announces several lots; this company does not "
                "accept multi-lot pallets."
            ),
        }

    @api.model
    def _rejection_vals(self, key, *args, **kwargs):
        """Le motif enregistré (code et texte) et son détail sans langue."""
        detail = {"key": key, "args": kwargs or list(args)}
        template = self._rejection_templates()[key]
        text = template % (kwargs or args)
        return {
            "rejection_reason": _REJECTION_CODES[key] + text,
            "rejection_detail": detail,
        }

    @api.model
    def _wms_rebuild_rejection_details(self):
        """Donne son détail à un motif enregistré avant lui (mise à jour 20.0.2.2.0).

        Le texte est comparé aux modèles rendus en anglais, la langue des
        imports d'avant ; un motif qu'aucun modèle ne décrit garde son texte.
        """
        patterns = [
            (key, _REJECTION_CODES[key].strip(), _template_pattern(template))
            for key, template in self.with_context(lang="en_US")._rejection_templates().items()
        ]
        lines = self.search([
            ("state", "=", "rejected"),
            ("rejection_reason", "!=", False),
            ("rejection_detail", "=", False),
        ])
        rebuilt = self.browse()
        for line in lines:
            detail = _match_rejection(line.rejection_reason, patterns)
            if detail:
                line.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
                    {"rejection_detail": detail}
                )
                rebuilt |= line
        return rebuilt

    @api.depends("lot_name", "client_ref", "pallet_ref")
    def _compute_duplicate_keys(self):
        """Store canonical duplicate keys without changing displayed values."""
        for line in self:
            line.duplicate_lot_key = self._normalize_duplicate_key(line.lot_name)
            line.duplicate_client_ref_key = self._normalize_duplicate_key(
                line.client_ref
            )
            line.duplicate_pallet_ref_key = self._normalize_duplicate_key(
                line.pallet_ref
            )

    @api.model
    def _normalize_duplicate_key(self, value):
        """Normalize case and outer whitespace at the duplicate-key boundary."""
        return (value or "").strip().casefold()

    @api.model
    def _check_db_duplicates(self, owner_id, lines=None):
        """Détecte les doublons du fichier contre la base (INV-053).

        La référence palette, même vide, distingue les arrivages déjà importés.
        Une ligne sans référence ne se compare qu'aux autres lignes sans
        référence des autres listings, jamais aux lignes du listing courant.
        """
        if lines is None:
            lines = self.filtered(lambda row: row.state == "valid")
        Line = self.env["wms.reception.listing.line"]
        conflicts = []
        for line in lines:
            if not line.product_id:
                continue
            key_domain = [
                ("company_id", "=", line.company_id.id),
                ("owner_id", "=", owner_id.id),
                ("product_id", "=", line.product_id.id),
                ("state", "=", "imported"),
                ("listing_id", "!=", line.listing_id.id),
                ("duplicate_lot_key", "=", line.duplicate_lot_key),
                ("duplicate_client_ref_key", "=", line.duplicate_client_ref_key),
                ("duplicate_pallet_ref_key", "=", line.duplicate_pallet_ref_key),
            ]
            existing = Line.search(key_domain, limit=1)
            if existing:
                conflicts.append((line, self._rejection_vals("already_imported")))
        return conflicts

    def _lock_duplicate_keys(self):
        """Serialize confirmations sharing an INV-053 duplicate key."""
        keys = sorted({
            "%s|%s|%s|%s|%s|%s" % (
                line.company_id.id, line.owner_id.id, line.product_id.id,
                line.duplicate_lot_key, line.duplicate_client_ref_key,
                line.duplicate_pallet_ref_key,
            )
            for line in self
        })
        for key in keys:
            self.env.cr.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [key])
        # An advisory lock does not refresh an existing REPEATABLE READ snapshot.
        # Version the common owner row for referenced and unreferenced pallets:
        # a competing stale transaction fails and Odoo retries its duplicate
        # check, which can then report already_imported instead of an index
        # error or a stale acceptance. No business value is changed.
        owner_ids = sorted({line.owner_id.id for line in self})
        if owner_ids:
            self._fence_duplicate_owners(owner_ids)

    @api.model
    def _fence_duplicate_owners(self, owner_ids):
        """Version owners before checking arrivals in this transaction."""
        self.env.cr.execute(
            """
            UPDATE res_partner SET write_date = write_date
             WHERE id IN (
                SELECT id FROM res_partner WHERE id IN %s ORDER BY id FOR UPDATE
             )
            """,
            (tuple(owner_ids),),
        )

    def _requalify(self):
        """Turn corrected quarantined lines back into valid candidates safely."""
        for line in self.sorted("sequence"):
            self._requalify_one(line)

    def _requalify_one(self, line):
        """Requalify one line after preserving its rejection when still invalid."""
        line.ensure_one()
        self._check_requalifiable(line)
        rejection = self._get_requalification_missing_reason(line)
        if rejection:
            line._set_rejected_reason(rejection)
            return
        product = self._find_requalification_product(line)
        if not product:
            line._set_rejected_reason(
                self._rejection_vals("unknown_product", line.product_ref)
            )
            return
        if self._has_requalification_duplicate(line, product):
            line._set_rejected_reason(self._rejection_vals("duplicate_in_listing"))
            return
        if line._check_db_duplicates(line.listing_id.owner_id, lines=line):
            line._set_rejected_reason(self._rejection_vals("already_imported"))
            return
        line.write(self._get_requalified_vals(line, product))

    def _check_requalifiable(self, line):
        """Reject unsupported source states before checking corrected values."""
        line.ensure_one()
        if line.state != "rejected":
            raise UserError(_("Only rejected listing lines can be requalified."))
        if line.listing_id.state != "analyzed":
            raise UserError(_("Only lines of an analyzed listing can be requalified."))

    def _get_requalification_missing_reason(self, line):
        """Return the first mandatory-field rejection values, if any."""
        line.ensure_one()
        # Mêmes clés que le chemin d'import : la requalification et le rejet
        # initial se relisent dans la même langue.
        if not line.client_ref:
            return self._rejection_vals("client_ref_required")
        if not line.product_ref:
            return self._rejection_vals("product_ref_required")
        if line.quantity <= 0:
            return self._rejection_vals("quantity_not_positive")
        # Une ligne en quarantaine garde le négatif du fichier (ou d'une
        # saisie) : elle n'en sort qu'une fois corrigée, même refus que l'import.
        negative = [
            field
            for field in ("cartons_per_pallet", "declared_value", "weight", "unit_price_kg")
            if line[field] < 0
        ]
        # Le prix calcule la valeur déclarée, mais celle du fichier, gardée à
        # part, reviendrait sans lui : négative, elle se corrige d'abord.
        if line.declared_value_entered < 0 and "declared_value" not in negative:
            negative.insert(1 if "cartons_per_pallet" in negative else 0, "declared_value")
        if negative:
            return self._rejection_vals("negative_value", ", ".join(negative))
        return False

    def _find_requalification_product(self, line):
        """Find the catalogue product without creating it from import data.

        Only the products of the line's company and the shared ones: a product
        of another company the user also works in stays unknown, as at import,
        instead of failing the company check of the requalification. The
        listing client's article first, then a shared one, never another
        client's (CDC v3 §12.1).
        """
        line.ensure_one()
        return self.env["product.product"]._wms_find_by_reference(
            line.product_ref, line.company_id, line.listing_id.owner_id
        )

    def _has_requalification_duplicate(self, line, product):
        """Check for an already valid line with the corrected duplicate key."""
        line.ensure_one()
        if not line.duplicate_pallet_ref_key:
            return False
        duplicate_domain = [
            ("listing_id", "=", line.listing_id.id),
            ("id", "!=", line.id),
            ("state", "in", ["valid", "imported"]),
            ("product_id", "=", product.id),
            ("duplicate_lot_key", "=", line.duplicate_lot_key),
            ("duplicate_client_ref_key", "=", line.duplicate_client_ref_key),
            ("duplicate_pallet_ref_key", "=", line.duplicate_pallet_ref_key),
        ]
        return bool(self.search_count(duplicate_domain))

    def _get_requalified_vals(self, line, product):
        """Build the server-managed state update for a qualified line."""
        line.ensure_one()
        listing = line.listing_id
        warning = False
        if line.lot_name and line.expiry_date:
            # Acceptée : le lot existant garde sa DLC, la palette aussi.
            warning = listing._wms_lot_expiry_warning(
                listing._wms_find_lot(line.lot_name, product), line.expiry_date
            )
        return {
            "product_id": product.id,
            "product_name": line.product_name or product.name,
            # Import and manual entry strip cells; corrected lines do the same
            # before pallet grouping treats whitespace as a real reference.
            "pallet_ref": (line.pallet_ref or "").strip(),
            "state": "valid",
            "rejection_reason": False,
            "rejection_detail": False,
            "wms_warning": warning,
            "missing_dlc": not bool(line.expiry_date),
            "missing_lot": not bool((line.lot_name or "").strip()),
        }

    def _set_rejected_reason(self, rejection):
        self.ensure_one()
        self.write({"state": "rejected", **rejection})
