# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Saisie à la main d'une ligne de listing de réception.

Un client n'envoie pas toujours de fichier : la ligne se saisit alors à la
main, une à une. Elle n'échappe pas pour autant aux règles de l'import — la
qualification est celle de l'assistant d'import, appelée pour une seule
ligne, les lignes déjà saisies tenant lieu des lignes précédentes du
fichier. Le contrôle des palettes partagées (INV-064) attend la fin de la
saisie, comme il attend la fin du fichier.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .wms_reception_listing_import import _REASON_DUPLICATE

# Les colonnes du fichier que la saisie reprend : la ligne passe par la même
# lecture de cellules que le fichier (`_parse_row`).
_MANUAL_COLUMNS = (
    "client_ref",
    "product_ref",
    "product_name",
    "quantity",
    "pallet_ref",
    "cartons_per_pallet",
    "lot_name",
    "expiry_date",
    "declared_value",
    "dimension_name",
    "weight",
    "unit_price_kg",
    "production_date",
)
_COLUMN_MAP = {field: index for index, field in enumerate(_MANUAL_COLUMNS)}


class WmsReceptionListingLineAdd(models.TransientModel):
    _name = "wms.reception.listing.line.add"
    _description = "Reception Listing — Add a Line"

    listing_id = fields.Many2one(
        comodel_name="wms.reception.listing",
        string="Listing",
        required=True,
        readonly=True,
    )
    client_ref = fields.Char(string="Client Reference")
    product_ref = fields.Char(
        string="Product Reference",
        help="Code article ou code-barres, comme dans la colonne du fichier.",
    )
    product_name = fields.Char(string="Designation")
    quantity = fields.Integer(string="Quantity (cartons)")
    pallet_ref = fields.Char(string="Pallet Reference")
    cartons_per_pallet = fields.Integer(string="Cartons per Pallet")
    lot_name = fields.Char(string="Lot")
    expiry_date = fields.Date(string="DLC")
    declared_value = fields.Float(string="Declared Value")
    dimension_name = fields.Char(string="Dimensions")
    weight = fields.Float(string="Weight (kg)")
    # La précision du prix au kilo de la palette (wms_3pl_billing) ; sans
    # lui, Odoo retombe sur deux décimales (precision_get).
    unit_price_kg = fields.Float(string="Unit Price (kg)", digits="WMS Price per kg")
    production_date = fields.Date(string="Production Date")

    # Odoo arrondit le prix à sa précision en l'enregistrant : un prix qui y
    # déborde (1e307) est refusé avant, comme sur la ligne et à l'import.
    @api.model_create_multi
    def create(self, vals_list):
        Line = self.env["wms.reception.listing.line"]
        for vals in vals_list:
            Line._wms_check_unit_price_roundable(vals.get("unit_price_kg"))
        return super().create(vals_list)

    def write(self, vals):
        if "unit_price_kg" in vals:
            self.env["wms.reception.listing.line"]._wms_check_unit_price_roundable(
                vals["unit_price_kg"]
            )
        return super().write(vals)

    def action_add(self):
        """Qualifier la ligne par la règle de l'import, puis la créer."""
        self.ensure_one()
        listing = self.listing_id
        # Deux saisies simultanées liraient les mêmes lignes précédentes : le
        # listing est verrouillé, la seconde est refusée avec un message
        # lisible (_wms_lock_for_edit).
        listing._wms_lock_for_edit()
        if listing.state != "draft":
            raise UserError(
                _(
                    "Listing %s is no longer a draft: lines can no longer be entered by hand.",
                    listing.name,
                )
            )
        importer = self.env["wms.reception.listing.import"]
        # Les bornes d'une ligne du fichier (INV-055) : le nombre de lignes,
        # comme `seq > max_lines` à l'import, puis la longueur des cellules.
        sequence = max(listing.line_ids.mapped("sequence"), default=0) + 1
        max_lines = importer._get_max_lines()
        if sequence > max_lines:
            raise UserError(
                _(
                    "Listing %(listing)s already has the maximum number of lines (%(max)s).",
                    listing=listing.name,
                    max=max_lines,
                )
            )
        row = self._get_row()
        importer._check_row_limits(row)
        parsed = importer._parse_row(row, _COLUMN_MAP)
        if not parsed:
            raise UserError(
                _("The line is empty: enter its client reference, product reference and quantity.")
            )
        vals = importer._qualify_one(
            listing,
            sequence,
            parsed,
            self._get_seen_keys(importer),
            self.env["product.product"],
        )
        importer._create_line_batch([vals])
        return True

    def _get_row(self):
        """La ligne comme un fichier la donnerait : une case vide vaut ``None``."""
        self.ensure_one()
        return [self[field] or None for field in _MANUAL_COLUMNS]

    def _get_seen_keys(self, importer):
        """Les clés de doublon que l'import aurait retenues avant cette ligne.

        L'import retient la clé d'une ligne dès que son article est connu,
        avant de la comparer aux listings déjà importés : une ligne rejetée
        comme déjà importée fait de la ligne identique suivante un doublon du
        fichier. Une ligne rejetée pour donnée manquante ou article inconnu
        n'en laisse aucune.
        """
        self.ensure_one()
        listing = self.listing_id
        Product = self.env["product.product"]
        seen_keys = set()
        for line in listing.line_ids:
            if line.state == "valid":
                product = line.product_id
            elif (line.rejection_reason or "").startswith(_REASON_DUPLICATE):
                product = importer._find_product_from_reference(
                    Product, line.product_ref, listing.company_id, listing.owner_id
                )
            else:
                continue
            key = importer._get_file_duplicate_key(
                listing,
                product,
                {
                    "lot_name": line.lot_name,
                    "client_ref": line.client_ref,
                    "pallet_ref": line.pallet_ref,
                },
            )
            if key:
                seen_keys.add(key)
        return seen_keys
