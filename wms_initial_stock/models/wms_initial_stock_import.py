# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import csv
import zipfile
from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import LockError, UserError
from odoo.tools import clean_context

from odoo.addons.wms_3pl_billing.models._evidence_capability import (
    with_prior_risk_coverage_capability,
)
from odoo.addons.wms_reception_listing.models.limits import check_file_size
from odoo.addons.wms_reception_listing.wizards.wms_reception_listing_import import (
    _HEADER_ALIASES as _LISTING_HEADER_ALIASES,
)
from odoo.addons.wms_reception_listing.wizards.wms_reception_listing_import import (
    _INVALID_NUMERIC,
    _REASON_MISSING,
    normalize_header,
)

from .initial_stock_qualifier import InitialStockQualifier, entry_datetime
from .security import has_server_step, with_server_step, without_defaults

# Les colonnes du fichier et les en-têtes reconnus. Même règle que le listing
# (``normalize_header``) : casse, accents, séparateurs (« _ », « - », espace)
# et apostrophe droite ou courbe indifférents, colonnes dans n'importe quel
# ordre. Une colonne qui veut dire la même chose que dans un listing en
# reprend les en-têtes.
_HEADER_ALIASES = {
    "owner_ref": {
        "client", "code client", "client code", "nom client", "client name",
        "owner", "proprietaire", "propriétaire", "deposant", "déposant",
    },
    "product_ref": _LISTING_HEADER_ALIASES["product_ref"],
    "lot_name": _LISTING_HEADER_ALIASES["lot_name"],
    "expiry_date": _LISTING_HEADER_ALIASES["expiry_date"],
    "location_ref": {
        "emplacement", "location", "adresse", "position", "code emplacement",
        "emplacement de stockage", "storage location",
    },
    "carton_qty": {
        "cartons", "nb cartons", "nombre de cartons", "carton count", "colis",
        "nb colis", "nombre de colis",
    },
    "quantity": {"quantite", "quantité", "qty", "quantity", "qte", "qté"},
    "entry_date": {
        "date d'entree", "date d'entrée", "date entree", "date entrée",
        "date de reception", "date de réception", "date reception",
        "date réception", "entry date", "reception date",
    },
    "declared_value": _LISTING_HEADER_ALIASES["declared_value"],
    "client_pallet_ref": _LISTING_HEADER_ALIASES["pallet_ref"]
    | {
        "ref palette client", "référence palette client", "client pallet ref",
        "client pallet reference", "référence palette du client",
    },
    # Facultative : sans elle, ou cellule vide, la palette est Euro.
    "pallet_format": {
        "format palette", "format de palette", "pallet format",
        "type palette", "type de palette", "pallet type", "dimension palette",
        "dimensions palette", "pallet dimension",
    },
}
_REQUIRED_COLUMNS = (
    "owner_ref", "product_ref", "location_ref", "carton_qty", "quantity", "entry_date",
)
_TEXT_COLUMNS = (
    "owner_ref", "product_ref", "lot_name", "location_ref", "client_pallet_ref",
    "pallet_format",
)
_NUMBER_COLUMNS = ("carton_qty", "quantity", "declared_value")
_DATE_COLUMNS = ("expiry_date", "entry_date")
# Plafond d'une colonne entière PostgreSQL : au-delà, la ligne ne s'écrirait pas.
_MAX_CARTONS = 2**31 - 1
# Posés par les étapes de l'import seules (security.py) : son état, sa
# confirmation et sa trace.
_SERVER_FIELDS = {
    "state",
    "import_datetime",
    "user_id",
    "confirmed_by_id",
    "confirmed_datetime",
}


class WmsInitialStockImport(models.Model):
    """The pallets already in the warehouse at go-live, loaded from one file.

    Analysis reads and qualifies the file like a reception listing; nothing is
    created until every line is valid. Confirmation then creates, per line, a
    stored pallet at its location with its real entry date, its package, and
    its stock through a done inventory move labelled with the import name.
    """

    _name = "wms.initial.stock.import"
    _inherit = ["mail.thread"]
    _description = "Initial Stock Import"
    _order = "id desc"

    name = fields.Char(
        required=True, readonly=True, copy=False, default=lambda self: _("New")
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        required=True,
        readonly=True,
        index=True,
        default=lambda self: self.env.company,
    )
    file = fields.Binary(attachment=True, copy=False)
    filename = fields.Char()
    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("analyzed", "Analyzed"),
            ("confirmed", "Confirmed"),
        ],
        default="draft",
        required=True,
        readonly=True,
        index=True,
        tracking=True,
    )
    import_datetime = fields.Datetime(
        string="Import Date", required=True, readonly=True, default=fields.Datetime.now
    )
    user_id = fields.Many2one(
        comodel_name="res.users",
        string="Imported By",
        required=True,
        readonly=True,
        default=lambda self: self.env.user,
    )
    confirmed_datetime = fields.Datetime(string="Confirmed On", readonly=True, copy=False)
    confirmed_by_id = fields.Many2one(
        comodel_name="res.users", string="Confirmed By", readonly=True, copy=False
    )
    line_ids = fields.One2many(
        comodel_name="wms.initial.stock.import.line",
        inverse_name="import_id",
        string="Lines",
    )
    rejected_line_ids = fields.One2many(
        comodel_name="wms.initial.stock.import.line",
        inverse_name="import_id",
        string="Lines to Correct",
        domain=[("state", "=", "rejected")],
    )
    line_count = fields.Integer(compute="_compute_counts")
    valid_count = fields.Integer(compute="_compute_counts")
    rejected_count = fields.Integer(compute="_compute_counts")
    pallet_ids = fields.Many2many(
        comodel_name="wms.pallet", string="Pallets", compute="_compute_pallets"
    )
    pallet_count = fields.Integer(compute="_compute_pallets")

    @api.depends("line_ids.state")
    def _compute_counts(self):
        for record in self:
            states = record.line_ids.mapped("state")
            record.line_count = len(states)
            record.valid_count = states.count("valid")
            record.rejected_count = states.count("rejected")

    @api.depends("line_ids.pallet_id")
    def _compute_pallets(self):
        for record in self:
            record.pallet_ids = record.line_ids.pallet_id
            record.pallet_count = len(record.pallet_ids)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            # La trace (qui, quand) borne les dates d'entrée : posée par défaut,
            # jamais fournie par l'appelant.
            if vals.get("state", "draft") != "draft" or (
                (_SERVER_FIELDS - {"state"}) & vals.keys()
            ):
                self._wms_check_server_step()
            # Même borne de taille que le listing, appel RPC direct compris.
            if vals.get("file"):
                check_file_size(self.env, vals["file"])
            if not vals.get("name") or vals["name"] == _("New"):
                vals["name"] = self.env["ir.sequence"].next_by_code(
                    "wms.initial.stock.import"
                ) or _("New")
        # Les champs réservés absents des valeurs prennent leur défaut de
        # champ (brouillon, maintenant, l'utilisateur), jamais celui du contexte.
        return super(
            WmsInitialStockImport, without_defaults(self, _SERVER_FIELDS)
        ).create(vals_list)

    def write(self, vals):
        if _SERVER_FIELDS & vals.keys():
            self._wms_check_server_step()
        if {"file", "filename", "company_id"} & vals.keys() and self.filtered(
            lambda record: record.state != "draft"
        ):
            raise UserError(
                _("The file of an analyzed import cannot change: start a new import.")
            )
        if vals.get("file"):
            check_file_size(self.env, vals["file"])
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_confirmed(self):
        if self.filtered(lambda record: record.state == "confirmed"):
            raise UserError(
                _("A confirmed import is the trace of the opening stock: it cannot be deleted.")
            )

    def _wms_check_server_step(self):
        if not has_server_step(self):
            raise UserError(_("The state and the trace of an import are set by its own steps."))

    def _wms_step(self):
        return with_server_step(self)

    def _wms_lock(self):
        """One step at a time on an import, or say why not."""
        try:
            self.lock_for_update()
        except LockError as error:
            raise UserError(
                _(
                    "Import %s is being processed by another user. Try again in a moment.",
                    self.name,
                )
            ) from error

    def _wms_rejected_lines(self):
        return self.line_ids.filtered(lambda line: line.state == "rejected")

    def _wms_pallet_dimension(self):
        """The pallet format of a line without one, as for a listing."""
        dimension = self.env.ref(
            "wms_pallet.pallet_dimension_euro", raise_if_not_found=False
        ) or self.env["wms.pallet.dimension"].search([], limit=1)
        if not dimension:
            raise UserError(_("No pallet dimension is configured."))
        return dimension

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------
    def action_analyze(self):
        """Read the file and qualify every line; nothing else is created."""
        self.ensure_one()
        self.check_access("write")
        self._wms_lock()
        if self.state != "draft":
            raise UserError(_("Import %s has already been analyzed.", self.name))
        if not self.file:
            raise UserError(_("Load the file to analyze."))
        content = check_file_size(self.env, self.file)
        if not content:
            raise UserError(_("The uploaded file is empty."))
        extension = (self.filename or "").rsplit(".", 1)[-1].lower()
        if extension not in ("xlsx", "csv"):
            raise UserError(
                _("Unsupported file type '%s'. Expected .xlsx or .csv.", extension)
            )
        vals_list = self._wms_read_file(content, extension)
        lines = with_server_step(self.env["wms.initial.stock.import.line"]).create(
            [dict(vals, import_id=self.id) for vals in vals_list]
        )
        # Une ligne qu'aucune colonne reconnue n'interprète garde ce motif-là.
        InitialStockQualifier(self).qualify(
            lines, keep_rejected=lines.filtered(lambda line: line.state == "rejected")
        )
        self._wms_step().write({"state": "analyzed"})
        return True

    def action_requalify(self):
        """Qualify every line again, corrected ones included, in file order."""
        self.ensure_one()
        self.check_access("write")
        self._wms_lock()
        if self.state != "analyzed":
            raise UserError(_("Only an analyzed import can be requalified."))
        InitialStockQualifier(self).qualify(self.line_ids)
        return True

    def action_confirm(self):
        """Create the stored pallets and their stock, all or nothing."""
        self.ensure_one()
        self.check_access("write")
        self._wms_lock()
        if self.state != "analyzed":
            raise UserError(
                _(
                    "Import %s cannot be confirmed: it must be analyzed and not yet confirmed.",
                    self.name,
                )
            )
        if self._wms_rejected_lines():
            raise UserError(
                _(
                    "Import %s still has rejected lines: correct them and requalify "
                    "before confirming. Nothing has been created.",
                    self.name,
                )
            )
        if not self.line_ids:
            raise UserError(_("Import %s has no line to import.", self.name))
        # The stock may have changed since the analysis: qualify again. A line
        # rejected now keeps its reason, and nothing is created.
        InitialStockQualifier(self).qualify(self.line_ids)
        if self._wms_rejected_lines():
            return False
        # A failure anywhere below rolls back every pallet, package, lot and
        # move of this import, even for a caller that catches the error. No
        # default of the caller's context reaches what is created: a
        # default_picking_id, for one, would give a pallet a reception.
        with self.env.cr.savepoint():
            # clean_context takes the default_ keys out: kwargs would keep them.
            # pylint: disable-next=context-overridden
            self.with_context(clean_context(self.env.context))._wms_create_stock()
        return True

    def action_print_labels(self):
        """The labels of the imported pallets, in storage order (deepest first)."""
        self.ensure_one()
        self.check_access("read")
        return self.pallet_ids._wms_action_print_labels()

    def action_open_pallets(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Pallets"),
            "res_model": "wms.pallet",
            "view_mode": "list,form",
            "domain": [("id", "in", self.pallet_ids.ids)],
        }

    # ------------------------------------------------------------------
    # Reading the file (the listing's reader: formats, limits, conversions)
    # ------------------------------------------------------------------
    def _wms_read_file(self, content, extension):
        """One vals dict per non-empty row; a row that cannot be read is rejected."""
        reader = self.env["wms.reception.listing.import"]
        vals_list = []
        try:
            rows = (
                reader._read_xlsx(content, reader._get_max_bytes())
                if extension == "xlsx"
                else reader._read_csv(content)
            )
            header = next(rows, None)
            if header is None:
                raise UserError(_("The file contains no row."))
            reader._check_row_limits(header)
            column_map = self._wms_column_map(header)
            missing = [name for name in _REQUIRED_COLUMNS if name not in column_map]
            if missing:
                raise UserError(
                    _(
                        "The file has no column for: %s.",
                        ", ".join(self._wms_column_labels(missing)),
                    )
                )
            max_lines = reader._get_max_lines()
            for sequence, row in enumerate(rows, start=1):
                if sequence > max_lines:
                    raise UserError(_("The file has more rows than permitted."))
                reader._check_row_limits(row)
                vals = self._wms_parse_row(reader, row, column_map)
                if vals is not None:
                    vals_list.append(dict(vals, sequence=sequence))
        except (csv.Error, OSError, StopIteration, UnicodeError, ValueError, zipfile.BadZipFile):
            raise UserError(_("The uploaded file could not be parsed.")) from None
        if not vals_list:
            raise UserError(_("The file contains no pallet line."))
        return vals_list

    @api.model
    def _wms_column_map(self, header):
        aliases = {
            name: {normalize_header(alias) for alias in names}
            for name, names in _HEADER_ALIASES.items()
        }
        column_map = {}
        for index, title in enumerate(header):
            label = normalize_header(title)
            for name, names in aliases.items():
                if label and name not in column_map and label in names:
                    column_map[name] = index
                    break
        return column_map

    @api.model
    def _wms_column_labels(self, names):
        descriptions = self.env["wms.initial.stock.import.line"].fields_get(
            names, ["string"]
        )
        return [descriptions[name]["string"] for name in names]

    @api.model
    def _wms_parse_row(self, reader, row, column_map):
        """The typed values of a row, or None for an empty row."""
        cells = {}
        for name in _HEADER_ALIASES:
            index = column_map.get(name)
            value = row[index] if index is not None and index < len(row) else None
            if isinstance(value, str) and not value.strip():
                value = None
            cells[name] = value
        if all(value is None for value in cells.values()):
            if not any(reader._normalize_text(value) for value in row):
                return None
            return {
                "state": "rejected",
                "rejection_reason": _REASON_MISSING
                + _("row is not interpretable (no value in any recognised column)."),
            }
        vals = {name: reader._normalize_text(cells[name]) for name in _TEXT_COLUMNS}
        invalid = []
        for name in _NUMBER_COLUMNS:
            # Conversion numérique du listing (nombre fini, sinon invalide).
            number = reader._coerce(cells[name], "declared_value", 0.0)
            if number is _INVALID_NUMERIC or number < 0 or (
                name == "carton_qty"
                and (not float(number).is_integer() or number > _MAX_CARTONS)
            ):
                invalid.append(name)
                number = 0
            vals[name] = int(number) if name == "carton_qty" else number
        for name in _DATE_COLUMNS:
            parsed = reader._coerce_date(cells[name]) if cells[name] is not None else False
            if cells[name] is not None and not parsed:
                invalid.append(name)
            vals[name] = parsed or False
        # La qualification rejette la ligne tant que ces colonnes n'ont pas été
        # récrites : un 0 ou un vide lu à la place d'une cellule illisible ne
        # doit jamais passer pour la valeur du fichier.
        vals["unreadable_fields"] = ",".join(invalid) or False
        return vals

    # ------------------------------------------------------------------
    # Confirmation
    # ------------------------------------------------------------------
    def _wms_create_stock(self):
        self.ensure_one()
        lines = self.line_ids.sorted("sequence")
        # Read before the import creates any lot.
        existing_lots = self._wms_existing_lots(lines)
        lots = self._wms_lots(lines)
        # The opening stock was insured under the previous system (Rachid,
        # 9 October 2026): each pallet is born with its insurance invoiced.
        pallets = (
            with_prior_risk_coverage_capability(
                self.env["wms.pallet"].with_company(self.company_id)
            )
            .create([self._wms_pallet_vals(line) for line in lines])
            .with_env(self.env)
        )
        # The package is named after its pallet, as for a listing: the label
        # barcode and the pallet barcode are the same value.
        packages = self.env["stock.package"].with_company(self.company_id).create(
            [{"name": pallet.name, "company_id": self.company_id.id} for pallet in pallets]
        )
        for pallet, package in zip(pallets, packages, strict=True):
            pallet.package_id = package
        self.env["wms.pallet.lot"].create(
            [
                {
                    "pallet_id": pallet.id,
                    "lot_id": lots[line.id].id,
                    "expiry_date": self._wms_pallet_expiry(line, lots[line.id], existing_lots),
                    "carton_qty": line.carton_qty,
                }
                for line, pallet in zip(lines, pallets, strict=True)
            ]
        )
        self._wms_apply_inventory(lines, pallets, lots)
        self._wms_store_pallets(pallets)
        for line, pallet in zip(lines, pallets, strict=True):
            with_server_step(line).write({"state": "imported", "pallet_id": pallet.id})
        self._wms_step().write(
            {
                "state": "confirmed",
                "confirmed_by_id": self.env.uid,
                "confirmed_datetime": fields.Datetime.now(),
            }
        )

    def _wms_lots(self, lines):
        """The lot of each line, found or created as for a listing (empty without a name).

        Comme pour un listing (``wms.reception.listing._get_or_create_lot``), un
        lot retrouvé n'est jamais modifié : il garde sa DLC, et la palette la
        porte (``_wms_pallet_expiry``). Un lot créé prend la DLC du fichier,
        sinon product_expiry le daterait du jour plus la durée de l'article, et
        le FEFO et les alertes natives liraient cette date.
        """
        lot_model = self.env["stock.lot"].with_company(self.company_id)
        lots = {}
        found = {}
        for line in lines:
            key = (line.product_id.id, line.lot_name)
            if line.lot_name and key not in found:
                found[key] = self._wms_find_lot(
                    line.lot_name, line.product_id
                ) or lot_model.create(self._wms_lot_vals(line))
            lots[line.id] = found.get(key, lot_model)
        return lots

    def _wms_find_lot(self, lot_name, product):
        """The existing lot of this name for this article, empty without one."""
        self.ensure_one()
        return self.env["stock.lot"].with_company(self.company_id).search(
            [
                ("name", "=", lot_name),
                ("product_id", "=", product.id),
                ("company_id", "in", [False, self.company_id.id]),
            ],
            limit=1,
        )

    def _wms_existing_lots(self, lines):
        """The lots the lines name that already exist (a superset, in one search)."""
        self.ensure_one()
        named = lines.filtered("lot_name")
        if not named:
            return self.env["stock.lot"]
        return self.env["stock.lot"].with_company(self.company_id).search(
            [
                ("name", "in", named.mapped("lot_name")),
                ("product_id", "in", named.product_id.ids),
                ("company_id", "in", [False, self.company_id.id]),
            ]
        )

    @api.model
    def _wms_pallet_expiry(self, line, lot, existing_lots):
        """The DLC of a line's pallet: an existing lot's own, else the file's.

        Un lot qui existait garde sa DLC, et la palette la porte : la sortie
        FEFO lit celle du lot (décision de Rachid du 22/10/2026). La ligne en
        porte l'avertissement depuis sa qualification. Un lot sans DLC, ou une
        ligne sans DLC, laisse la palette à la date du fichier.
        """
        if line.expiry_date and lot in existing_lots:
            listing = self.env["wms.reception.listing"]
            return listing._wms_lot_expiry_day(lot) or line.expiry_date
        return line.expiry_date

    @api.model
    def _wms_lot_vals(self, line):
        vals = {"name": line.lot_name, "product_id": line.product_id.id}
        # Odoo déduit de la DLC les dates d'usage, de retrait et d'alerte.
        if line.expiry_date and line.product_id.use_expiration_date:
            vals["expiration_date"] = fields.Datetime.to_datetime(line.expiry_date)
        return vals

    def _wms_pallet_vals(self, line):
        product = line.product_id
        return {
            "owner_id": line.owner_id.id,
            "product_id": product.id,
            "sanitary_category_id": product.wms_zone_category_id.id,
            # Stripped as the duplicate check compares it.
            "client_ref": (line.client_pallet_ref or "").strip() or False,
            "client_product_code": line.product_ref,
            "carton_qty": line.carton_qty,
            # The format the qualification found for the line, Euro without one;
            # the confirmation has just qualified every line again.
            "dimension_id": line.dimension_id.id,
            "declared_value": line.declared_value,
            "reception_datetime": entry_datetime(line.entry_date),
            "company_id": self.company_id.id,
            "risk_coverage_invoiced": True,
        }

    def _wms_apply_inventory(self, lines, pallets, lots):
        """The stock of each pallet in its package, by a done inventory move.

        Inventory mode is Odoo's own adjustment path: one move per quant, done,
        with the owner, the lot and the package on its line, and its reference
        set to the import name. The lot goes on the stock only for a tracked
        article, as on the moves of a listing; the pallet keeps it anyway.
        """
        # The inventory-mode create returns its quants under sudo: they go back
        # to the importer's own environment before anything else happens.
        quants = (
            self.env["stock.quant"]
            .with_context(inventory_mode=True)
            .create(
                [
                    {
                        "product_id": line.product_id.id,
                        "location_id": line.location_id.id,
                        "lot_id": lots[line.id].id if line.product_id.tracking else False,
                        "package_id": pallet.package_id.id,
                        "owner_id": line.owner_id.id,
                        "inventory_quantity": line.quantity,
                    }
                    for line, pallet in zip(lines, pallets, strict=True)
                ]
            )
            .with_env(self.env)
        )
        quants.with_context(inventory_name=self.name)._apply_inventory()
        # The stock entered on its real date: FIFO and the warehouse plan read
        # the quant's incoming date.
        by_date = defaultdict(quants.browse)
        for quant, line in zip(quants, lines, strict=True):
            by_date[entry_datetime(line.entry_date)] |= quant
        for in_date, dated in by_date.items():
            dated.write({"in_date": in_date})

    def _wms_store_pallets(self, pallets):
        pallets._wms_store_received()
