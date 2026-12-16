# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.wms_reception_listing.models.wms_reception_listing_line import (
    rejection_categories,
)

from .security import has_server_step, without_defaults

# Les valeurs lues dans le fichier : celles qu'un opérateur corrige sur une
# ligne rejetée.
FILE_FIELDS = (
    "owner_ref",
    "product_ref",
    "lot_name",
    "expiry_date",
    "location_ref",
    "carton_qty",
    "quantity",
    "entry_date",
    "declared_value",
    "client_pallet_ref",
    "pallet_format",
)
# Le reste est posé par l'analyse, la qualification et la confirmation de
# l'import, jamais à la main : l'import auquel la ligne appartient, son rang
# dans le fichier, son verdict, ce qu'elle a trouvé et la palette créée.
SERVER_FIELDS = {
    "import_id",
    "sequence",
    "state",
    "rejection_reason",
    "wms_warning",
    "unreadable_fields",
    "owner_id",
    "product_id",
    "location_id",
    "dimension_id",
    "pallet_id",
}


class WmsInitialStockImportLine(models.Model):
    """One line of the initial stock file: one pallet already in the warehouse.

    The line keeps what the file says; the qualification resolves the client,
    the article and the location, and says why a line is rejected. Lines are
    never deleted (no unlink right): the import keeps its whole file.
    """

    _name = "wms.initial.stock.import.line"
    _description = "Initial Stock Import Line"
    _order = "import_id, sequence, id"

    import_id = fields.Many2one(
        comodel_name="wms.initial.stock.import",
        string="Import",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(
        related="import_id.company_id", store=True, index=True
    )
    sequence = fields.Integer(string="Row", readonly=True)
    owner_ref = fields.Char(string="Client")
    product_ref = fields.Char(string="Article")
    lot_name = fields.Char(string="Lot")
    expiry_date = fields.Date(string="Expiry Date")
    location_ref = fields.Char(string="Location")
    carton_qty = fields.Integer(string="Cartons")
    quantity = fields.Float(string="Quantity", digits="Product Unit")
    entry_date = fields.Date(string="Entry Date")
    declared_value = fields.Float(string="Declared Value")
    client_pallet_ref = fields.Char(string="Client Pallet Reference")
    # Vide : palette Euro (wms.initial.stock.import._wms_pallet_dimension).
    pallet_format = fields.Char(string="Pallet Format")
    owner_id = fields.Many2one(
        comodel_name="res.partner", string="Owner", readonly=True
    )
    product_id = fields.Many2one(
        comodel_name="product.product", string="Product", readonly=True
    )
    location_id = fields.Many2one(
        comodel_name="stock.location", string="Storage Location", readonly=True
    )
    dimension_id = fields.Many2one(
        comodel_name="wms.pallet.dimension", string="Pallet Dimension", readonly=True
    )
    state = fields.Selection(
        selection=[
            ("valid", "Valid"),
            ("rejected", "Rejected"),
            ("imported", "Imported"),
        ],
        default="valid",
        required=True,
        readonly=True,
        index=True,
    )
    rejection_reason = fields.Text(string="Rejection Code", readonly=True)
    # Le motif tel que l'écran le montre : le préfixe enregistré, que lisent
    # les compteurs, devient son libellé dans la langue du lecteur.
    rejection_message = fields.Text(
        string="Rejection Reason", compute="_compute_rejection_message"
    )
    # Une ligne valide acceptée avec réserve : son lot existant garde sa DLC.
    wms_warning = fields.Char(string="Warning", readonly=True)
    # Une cellule illisible devient 0 ou vide sur la ligne : son nom reste ici,
    # et la ligne reste rejetée tant que l'opérateur n'a pas écrit la valeur.
    unreadable_fields = fields.Char(string="Unreadable Columns", readonly=True)
    pallet_id = fields.Many2one(
        comodel_name="wms.pallet", string="Pallet", readonly=True, index=True
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not has_server_step(self):
            raise UserError(_("Import lines are created by the analysis of their file."))
        # Un champ réservé que l'analyse ne pose pas (l'état, la palette…)
        # prend son défaut de champ, jamais un défaut glissé dans le contexte.
        return super(
            WmsInitialStockImportLine, without_defaults(self, SERVER_FIELDS)
        ).create(vals_list)

    @api.depends("rejection_reason")
    @api.depends_context("lang")
    def _compute_rejection_message(self):
        categories = rejection_categories(self.env)
        for line in self:
            reason = line.rejection_reason or ""
            code = next((c for c in categories if reason.startswith(c)), None)
            line.rejection_message = (
                categories[code] + reason[len(code):].lstrip() if code else reason or False
            )

    def write(self, vals):
        if vals and self.filtered(lambda line: line.state == "imported"):
            raise UserError(_("An imported line cannot be changed."))
        if SERVER_FIELDS & vals.keys() and not has_server_step(self):
            raise UserError(
                _(
                    "The import, row, state, qualification and pallet of a line are "
                    "set by the import's own steps."
                )
            )
        # La référence palette se garde comme elle se compare, sans les espaces
        # qui l'entourent (une valeur lue dans le fichier l'est déjà).
        if "client_pallet_ref" in vals:
            vals = dict(
                vals, client_pallet_ref=(vals["client_pallet_ref"] or "").strip() or False
            )
        # Seule une ligne rejetée d'un import analysé se corrige : une ligne
        # valide l'a été pour les valeurs qu'elle porte.
        corrected = set(FILE_FIELDS) & vals.keys()
        if corrected and self.filtered(
            lambda line: line.state != "rejected" or line.import_id.state != "analyzed"
        ):
            raise UserError(
                _("Only the rejected lines of an analyzed import can be corrected.")
            )
        result = super().write(vals)
        # Une colonne corrigée n'est plus illisible : la valeur écrite est celle
        # que l'opérateur a choisie, zéro ou vide compris.
        for line in self.filtered("unreadable_fields") if corrected else self.browse():
            remaining = [
                name for name in line.unreadable_fields.split(",") if name not in corrected
            ]
            super(WmsInitialStockImportLine, line).write(
                {"unreadable_fields": ",".join(remaining) or False}
            )
        return result
