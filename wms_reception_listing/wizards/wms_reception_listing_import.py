# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import codecs
import csv
import io
import math
import re
import unicodedata
import zipfile
from xml.etree.ElementTree import ParseError

from odoo import _, fields, models
from odoo.exceptions import UserError, ValidationError

from ..models.limits import check_file_size, get_max_bytes
from ..models.security import SERVER_GUARD, SERVER_GUARD_CONTEXT_KEY

# Bornes de parsing (INV-055). Les valeurs sont reprises par défaut
# depuis les paramètres système ; l'assistant les consulte avant chaque
# import. Un import hors bornes est refusé proprement, sans charger le
# fichier en mémoire. NB : les plafonds de **taille de fichier** (bytes)
# vivent désormais dans ``models/limits.py`` — le modèle de listing les
# applique aussi, pour qu'un appel ORM/RPC direct ne puisse pas les
# contourner.
_DEFAULT_MAX_LINES = 10_000
_MAX_FILE_LINES = 10_000
_DEFAULT_MAX_COLUMNS = 50
_DEFAULT_MAX_CELL_CHARS = 4_096
_MAX_COLUMNS = 50
_MAX_CELL_CHARS = 4_096
_DEFAULT_MAX_XLSX_MEMBERS = 200
_MAX_XLSX_EXPANSION_RATIO = 20
# These are non-configurable safety ceilings. The configured limits may
# tighten them but must never permit an XLSX archive to expand without bound.
_MAX_XLSX_MEMBERS = 200
_MAX_XLSX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024  # 64 MB
_MAX_XLSX_MEMBER_BYTES = 16 * 1024 * 1024  # 16 MB
_MAX_XLSX_XML_MEMBER_BYTES = 16 * 1024 * 1024  # 16 MB
_MAX_XLSX_SHARED_STRINGS_BYTES = 8 * 1024 * 1024  # 8 MB


def normalize_header(text):
    """The form under which a column header and an alias are compared.

    Case, accents and surrounding spaces do not matter, and the separators
    ``_``, ``-``, space and the straight or curly apostrophe are one and the
    same: « date d'entrée », « Date d’Entrée » and « date_d_entree » match.
    The initial stock import uses this function too: one rule for both files.
    """
    label = unicodedata.normalize("NFKD", str(text or "").lower())
    label = "".join(char for char in label if not unicodedata.combining(char))
    # U+2019 is the curly apostrophe Excel's autocorrect types.
    for separator in ("_", "-", "'", "\N{RIGHT SINGLE QUOTATION MARK}"):
        label = label.replace(separator, " ")
    return " ".join(label.split())


# En-têtes reconnus. La map est volontairement tolérante :
# pluriels, underscores et synonymes courants ; ``normalize_header`` rend
# le matching insensible à la casse, aux accents, aux séparateurs
# (``_`` ≡ espace ≡ ``-``) et à l'apostrophe droite ou courbe. L'ordre des
# colonnes est libre.
_HEADER_ALIASES = {
    "client_ref": {
        "client", "client_ref", "reference client", "ref client",
        "client ref", "n° client", "no client", "code client",
        "reference-client", "ref-client",
    },
    "product_ref": {
        "article", "ref article", "code article", "product",
        "product ref", "reference article", "sku", "ean",
        "product_ref", "ref-article", "code-article",
    },
    "product_name": {
        "designation", "libelle", "libellé", "description",
        "product name", "nom article", "designation article",
    },
    "quantity": {
        "quantite", "quantité", "qty", "quantity", "cartons",
        "nombre de cartons", "nb cartons",
    },
    "pallet_ref": {
        "palette", "pallet", "pallet ref", "ref palette",
        "reference palette", "n° palette", "no palette",
        "pallet_ref", "pal",
    },
    "cartons_per_pallet": {
        "cartons/palette", "cartons par palette", "cartons_palette",
        "cartons par pal", "pallet carton", "cartons_per_pallet",
        "pallet cartons",
    },
    "lot_name": {
        "lot", "lot number", "n° lot", "no lot", "numero de lot",
        "numéro de lot", "batch",
    },
    "expiry_date": {
        "dlc", "date de peremption", "date de péremption",
        "expiry", "expiry date", "best before", "peremption",
    },
    "declared_value": {
        "valeur declaree", "valeur déclarée", "valeur", "declared value",
        "montant", "value",
    },
    "dimension_name": {
        "dimensions", "dim", "format",
    },
    "weight": {
        "poids", "weight", "poids (kg)", "weight (kg)",
    },
    # Poids et prix renseignés, la valeur déclarée en découle (tâche client 69).
    "unit_price_kg": {
        "prix unitaire", "prix unitaire (kg)", "pu/kg", "p.u./kg",
        "unit price", "unit price (kg)", "price per kg",
    },
    "production_date": {
        "date de production", "production date", "production", "fab",
        "date de fabrication", "date fab",
    },
}

# Préfixes des motifs de rejet — lus par le compteur du rapport d'import.
_REASON_MISSING = "missing:"
_REASON_DUPLICATE = "duplicate:"
_REASON_UNKNOWN_PRODUCT = "unknown_product:"
_REASON_INCONSISTENT = "inconsistent:"
_INVALID_NUMERIC = object()
_NUMERIC_FIELDS = (
    "quantity", "cartons_per_pallet", "declared_value", "weight", "unit_price_kg",
)


class WmsReceptionListingImport(models.TransientModel):
    """Assistant d'import du Listing client (étape 1 du pipeline de réception).

    L'assistant ne crée **que** des lignes de listing qualifiées. La
    matérialisation (palettes, réception) est l'affaire de l'action
    ``action_confirm`` sur le header — le rapport d'import porte sur
    l'analyse, pas sur la confirmation.
    """

    _name = "wms.reception.listing.import"
    _description = "Reception Listing Import Wizard"

    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client (Owner)",
        required=True,
        check_company=True,
    )
    file = fields.Binary(string="File", required=True)
    filename = fields.Char(string="Filename", required=True)
    state = fields.Selection(
        selection=[("draft", "Draft"), ("done", "Done")],
        default="draft",
    )
    listing_id = fields.Many2one(
        comodel_name="wms.reception.listing",
        string="Created Listing",
        readonly=True,
        check_company=True,
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self.env.company,
        required=True,
        readonly=True,
    )
    target_listing_id = fields.Many2one(
        comodel_name="wms.reception.listing",
        string="Listing to Fill",
        check_company=True,
        help="Brouillon créé depuis son formulaire : le fichier le remplit "
        "au lieu d'ouvrir un second listing.",
    )

    # ------------------------------------------------------------------
    # Bornes de parsing (INV-055)
    # ------------------------------------------------------------------
    def _get_max_bytes(self):
        # Déléguée au module partagé : le modèle ``wms.reception.listing``
        # applique la même borne sur ``create``/``write`` de ``raw_file``.
        return get_max_bytes(self.env)

    def _get_max_lines(self):
        # System-wide import limits must be readable by stock users.
        param = self.env["ir.config_parameter"].sudo().get_str(
            "wms_reception_listing.max_lines"
        )
        try:
            configured_limit = int(param) if param else _DEFAULT_MAX_LINES
        except (TypeError, ValueError):
            return _DEFAULT_MAX_LINES
        return min(
            configured_limit if configured_limit > 0 else _DEFAULT_MAX_LINES,
            _MAX_FILE_LINES,
        )

    def _get_positive_param(self, key, default):
        # System-wide import limits must be readable by stock users.
        value = self.env["ir.config_parameter"].sudo().get_str(key)
        try:
            return int(value) if value and int(value) > 0 else default
        except (TypeError, ValueError):
            return default

    # ------------------------------------------------------------------
    # Action principale
    # ------------------------------------------------------------------
    def action_import(self):
        """Lit le fichier, qualifie chaque ligne, crée le listing analysé.

        Le flux d'erreur est explicite : un fichier trop gros, trop long,
        illisible ou sans en-tête reconnu est refusé avec un message
        parlant ; aucun import partiel silencieux.
        """
        self.ensure_one()
        max_bytes = self._get_max_bytes()
        # La borne stricte encodée/décodée est partagée avec le modèle de
        # listing (INV-055) : un fichier hors plafond est refusé ici, comme
        # le serait un ``raw_file`` posé par un appel ORM/RPC direct.
        content = check_file_size(self.env, self.file or b"")
        if not content:
            raise UserError(_("The uploaded file is empty."))
        ext = (self.filename or "").rsplit(".", 1)[-1].lower()
        if ext not in ("xlsx", "csv"):
            raise UserError(
                _("Unsupported file type '%s'. Expected .xlsx or .csv.", ext)
            )
        listing = self._create_analyzed_listing(content, ext, max_bytes)
        self.write({"state": "done", "listing_id": listing.id})
        return self._get_listing_action(listing)

    def _create_analyzed_listing(self, content, ext, max_bytes):
        """Parse a supported file and clean up its listing on any import error."""
        listing = False
        try:
            rows = (
                self._read_xlsx(content, max_bytes) if ext == "xlsx" else self._read_csv(content)
            )
            header = next(rows, None)
            if header is None:
                raise UserError(_("The file contains no row."))
            self._check_row_limits(header)
            column_map = self._build_column_map(header)
            if not column_map:
                raise UserError(_("No recognised column header in the file."))
            listing = self._get_or_create_listing()
            self._qualify_rows(listing, rows, column_map, header)
            listing.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD})._mark_analyzed()
        except UserError:
            self._unlink_failed_listing(listing)
            raise
        except (
            csv.Error,
            OSError,
            StopIteration,
            UnicodeError,
            ValueError,
            zipfile.BadZipFile,
        ):
            self._unlink_failed_listing(listing)
            raise UserError(_("The uploaded file could not be parsed.")) from None
        return listing

    def _get_or_create_listing(self):
        """Le brouillon visé reçoit le fichier ; sinon un listing naît ici."""
        target = self.target_listing_id
        if not target:
            return self.env["wms.reception.listing"].create({
                "owner_id": self.owner_id.id,
                "filename": self.filename,
                "raw_file": self.file,
                "company_id": self.company_id.id,
            })
        target._wms_lock_for_edit()
        if target.state != "draft" or target.line_ids:
            raise UserError(
                _(
                    "Listing %s has already been imported: import the file into a new listing.",
                    target.name,
                )
            )
        if target.owner_id != self.owner_id or target.company_id != self.company_id:
            raise UserError(
                _(
                    "The file must be imported for the client and company of listing %s.",
                    target.name,
                )
            )
        target.write({"filename": self.filename, "raw_file": self.file})
        return target

    def _unlink_failed_listing(self, listing):
        """Remove the incomplete listing while the import transaction is active."""
        # Un brouillon visé préexistait : l'erreur annule la transaction, le
        # brouillon reste tel quel.
        if listing and listing != self.target_listing_id:
            listing.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).unlink()

    def _get_listing_action(self, listing):
        """Return the form action for the successfully analyzed listing."""
        return {
            "type": "ir.actions.act_window",
            "res_model": "wms.reception.listing",
            "res_id": listing.id,
            "view_mode": "form",
            "target": "current",
        }

    # ------------------------------------------------------------------
    # Lecture bornée
    # ------------------------------------------------------------------
    def _read_xlsx(self, content, max_bytes):
        """Lit un XLSX en flux, sans charger le classeur entier (INV-055).

        ``read_only=True`` ouvre le classeur en streaming — Odoo n'a jamais
        l'intégralité des lignes en mémoire. ``data_only=True`` demande la
        dernière **valeur** calculée d'une cellule de formule ; une
        formule non encore calculée est lue comme ``None``. Aucune formule
        n'est exécutée (INV-056) : seul le cache d'Excel est lu.
        """
        try:
            from openpyxl import load_workbook
            from openpyxl.utils.exceptions import InvalidFileException
        except ImportError as exc:
            raise UserError(
                _("XLSX support requires the 'openpyxl' Python package.")
            ) from exc
        wb = None
        try:
            # ZIP member metadata is only available after ZipFile parses the
            # central directory. This validation deliberately happens before
            # openpyxl opens or extracts any workbook member.
            self._check_xlsx_archive(content, max_bytes)
            wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
            ws = wb.active
            for row in ws.iter_rows(values_only=True):
                yield list(row)
        except UserError:
            raise
        except (
            IndexError,
            InvalidFileException,
            KeyError,
            OSError,
            ParseError,
            TypeError,
            ValueError,
            zipfile.BadZipFile,
        ):
            raise UserError(_("The XLSX workbook could not be parsed.")) from None
        finally:
            if wb:
                wb.close()

    def _read_csv(self, content):
        """Lit un CSV (UTF-8 par défaut, repli latin-1).

        Le décodeur est posé en dehors de la boucle pour ne pas le
        reconstruire ligne par ligne ; en contrepartie, on accepte un coût
        unique d'inspection des 4 premiers octets (BOM UTF-8 et heuristique
        latin-1). Le séparateur, ``,`` ou ``;``, est choisi par
        ``_csv_delimiter``.
        """
        encoding = "utf-8-sig" if self._is_utf8(content) else "latin-1"
        delimiter = self._csv_delimiter(content)
        with io.TextIOWrapper(io.BytesIO(content), encoding=encoding, newline="") as text:
            yield from csv.reader(text, delimiter=delimiter, strict=True)

    def _csv_delimiter(self, content):
        """``;`` when the header line holds more of them than ``,``, else ``,``.

        A French Excel exports its CSV with ``;``. Both are ASCII bytes, the
        same in UTF-8 and latin-1, so the raw header line is counted before
        decoding. Tab stays unsupported.
        """
        # The header ends at the first line break, LF, CRLF or CR alone.
        header = re.split(rb"[\r\n]", content, maxsplit=1)[0]
        return ";" if header.count(b";") > header.count(b",") else ","

    def _is_utf8(self, content):
        decoder = codecs.getincrementaldecoder("utf-8")()
        try:
            for offset in range(0, len(content), 64 * 1024):
                decoder.decode(content[offset:offset + 64 * 1024])
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            return False
        return True

    def _check_xlsx_archive(self, content, max_bytes):
        """Reject unsafe central-directory metadata before openpyxl reads it."""
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = archive.infolist()
            configured_max_members = self._get_positive_param(
                "wms_reception_listing.max_xlsx_members",
                _DEFAULT_MAX_XLSX_MEMBERS,
            )
            max_members = min(configured_max_members, _MAX_XLSX_MEMBERS)
            if len(members) > max_members:
                raise UserError(_("The XLSX archive has too many entries."))
            configured_uncompressed_limit = max_bytes * _MAX_XLSX_EXPANSION_RATIO
            max_uncompressed_bytes = min(
                configured_uncompressed_limit, _MAX_XLSX_UNCOMPRESSED_BYTES
            )
            if sum(info.file_size for info in members) > max_uncompressed_bytes:
                raise UserError(_("The XLSX archive expands beyond the permitted limit."))
            for info in members:
                name = info.filename.lower()
                if info.file_size > _MAX_XLSX_MEMBER_BYTES:
                    raise UserError(_("The XLSX archive contains an oversized entry."))
                if (
                    name.endswith(".xml")
                    and info.file_size > _MAX_XLSX_XML_MEMBER_BYTES
                ):
                    raise UserError(_("The XLSX archive contains an oversized XML entry."))
                if (
                    name == "xl/sharedstrings.xml"
                    and info.file_size > _MAX_XLSX_SHARED_STRINGS_BYTES
                ):
                    raise UserError(_("The XLSX archive contains oversized shared strings."))
                if info.flag_bits & 0x1 or (
                    info.compress_size
                    and info.file_size > info.compress_size * _MAX_XLSX_EXPANSION_RATIO
                ):
                    raise UserError(_("The XLSX archive is not permitted."))

    def _check_row_limits(self, row):
        max_columns = min(
            self._get_positive_param(
                "wms_reception_listing.max_columns", _DEFAULT_MAX_COLUMNS
            ),
            _MAX_COLUMNS,
        )
        max_cell_chars = min(
            self._get_positive_param(
                "wms_reception_listing.max_cell_chars", _DEFAULT_MAX_CELL_CHARS
            ),
            _MAX_CELL_CHARS,
        )
        if len(row) > max_columns:
            raise UserError(_("The file has too many columns."))
        if any(len(str(value)) > max_cell_chars for value in row if value is not None):
            raise UserError(_("The file contains a cell exceeding the permitted length."))

    # ------------------------------------------------------------------
    # Reconnaissance d'en-têtes
    # ------------------------------------------------------------------
    def _build_column_map(self, header):
        """Mappe les en-têtes aux champs canoniques.

        L'ordre des colonnes est libre : seule la présence d'un alias
        reconnu compte. Le matching passe par ``normalize_header`` ; un
        en-tête vide est ignoré (utile pour les fichiers disposant d'une
        ligne de titre décorative avant la vraie première ligne de
        données).
        """
        mapping = {}
        for idx, raw in enumerate(header):
            label = normalize_header(raw)
            if not label:
                continue
            for field, aliases in _HEADER_ALIASES.items():
                if field in mapping:
                    continue
                normalized = {normalize_header(a) for a in aliases}
                if label in normalized:
                    mapping[field] = idx
        return mapping

    # ------------------------------------------------------------------
    # Qualification des lignes
    # ------------------------------------------------------------------
    def _qualify_rows(self, listing, rows, column_map, header=None):
        """Crée une ``wms.reception.listing.line`` par ligne qualifiée.

        Les motifs de rejet utilisent un préfixe stable
        (``missing:``, ``duplicate:``, ``unknown_product:``,
        ``inconsistent:``) : c'est ce préfixe que les compteurs du
        rapport lisent pour ventiler les rejets. ``header`` donne aux
        motifs le libellé de colonne que l'utilisateur lit dans son fichier.
        """
        column_labels = {
            field: self._normalize_text(header[idx])
            for field, idx in column_map.items()
            if header and idx < len(header)
        }
        Product = self.env["product.product"]
        Line = self.env["wms.reception.listing.line"]
        seen_keys = set()  # déduplication interne au fichier (INV-053)
        line_vals = []
        max_lines = self._get_max_lines()
        for seq, row in enumerate(rows, start=1):
            if seq > max_lines:
                raise UserError(_("The file has more rows than permitted."))
            self._check_row_limits(row)
            parsed = self._parse_row(row, column_map, column_labels)
            if not parsed:
                # Ligne entièrement vide (séparateur) — silencieuse.
                if not any(self._normalize_text(cell) for cell in row):
                    continue
                line_vals.append(
                    self._rejected_vals(
                        listing.id,
                        seq,
                        Line._rejection_vals("row_not_interpretable"),
                    )
                )
            else:
                line_vals.append(
                    self._qualify_one(listing, seq, parsed, seen_keys, Product)
                )
            if len(line_vals) >= 500:
                self._create_line_batch(line_vals)
                line_vals = []
        if line_vals:
            self._create_line_batch(line_vals)

        # Contrôle de cohérence multi-lignes (pallet_ref partagé, INV-064).
        listing.with_context(
            **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        )._check_valid_pallet_groups()

    def _create_line_batch(self, vals_list):
        return self.env["wms.reception.listing.line"].with_context(
            **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        ).create(vals_list)

    def _parse_row(self, row, column_map, column_labels=None):
        """Extrait les valeurs du dict interne ``parsed`` à partir du mapping.

        Renvoie ``None`` si la ligne n'a aucune valeur exploitable —
        l'appelant distingue alors « ligne vide » (à ignorer) d'une ligne
        avec données mais mal formées (à mettre en quarantaine).
        ``column_labels`` (champ → en-tête du fichier) nomme les colonnes
        d'une valeur numérique invalide ; sans lui, le libellé du champ.
        """
        def _cell(field, default=""):
            idx = column_map.get(field)
            if idx is None or idx >= len(row):
                return default
            value = row[idx]
            return self._coerce(value, field, default)

        if not any(
            row[idx] not in (None, "")
            for idx in column_map.values()
            if idx < len(row)
        ):
            return None
        parsed = {
            "client_ref": _cell("client_ref"),
            "product_ref": _cell("product_ref"),
            "product_name": _cell("product_name"),
            "quantity": _cell("quantity", 0),
            "pallet_ref": _cell("pallet_ref"),
            "cartons_per_pallet": _cell("cartons_per_pallet", 0),
            "lot_name": _cell("lot_name"),
            "expiry_date": _cell("expiry_date"),
            "declared_value": _cell("declared_value", 0.0),
            "dimension_name": _cell("dimension_name"),
            "weight": _cell("weight", 0.0),
            "unit_price_kg": _cell("unit_price_kg", 0.0),
            "production_date": _cell("production_date"),
        }
        numeric_defaults = {
            "quantity": 0,
            "cartons_per_pallet": 0,
            "declared_value": 0.0,
            "weight": 0.0,
            "unit_price_kg": 0.0,
        }
        invalid_numeric_fields = [
            field for field in numeric_defaults if parsed[field] is _INVALID_NUMERIC
        ]
        # Un prix qui ne s'arrondit pas à sa précision (1e307), quel que soit
        # le poids, ou deux nombres finis dont le produit, la valeur déclarée,
        # ne l'est plus, ou ne s'arrondit plus à la devise : le prix est
        # refusé comme une valeur non numérique.
        Line = self.env["wms.reception.listing.line"]
        currency = self.company_id.currency_id or self.env.company.currency_id
        if "unit_price_kg" not in invalid_numeric_fields:
            try:
                Line._wms_check_unit_price_roundable(parsed["unit_price_kg"])
                if "weight" not in invalid_numeric_fields:
                    Line._wms_declared_value_from_price(
                        parsed["weight"], parsed["unit_price_kg"], currency
                    )
            except ValidationError:
                invalid_numeric_fields.append("unit_price_kg")
        # De même, une valeur déclarée qui ne s'arrondit pas à la devise (1e308).
        if "declared_value" not in invalid_numeric_fields and not Line._wms_is_roundable(
            parsed["declared_value"], currency=currency
        ):
            invalid_numeric_fields.append("declared_value")
        for field in invalid_numeric_fields:
            parsed[field] = numeric_defaults[field]
        # Une valeur négative met la ligne en quarantaine. La ligne rejetée
        # garde la valeur du fichier, pour que la requalification la refuse
        # tant qu'elle n'est pas corrigée (remise à zéro, elle passerait sans
        # correction). Seule la quantité perd la sienne, son plancher étant en
        # base (_qty_non_negative) ; à zéro, la requalification la refuse aussi.
        negative_numeric_fields = [
            field for field in numeric_defaults if parsed[field] < 0
        ]
        if "quantity" in negative_numeric_fields:
            parsed["quantity"] = numeric_defaults["quantity"]
        parsed["invalid_numeric_fields"] = invalid_numeric_fields
        parsed["invalid_numeric_columns"] = [
            (column_labels or {}).get(field) or self._get_field_label(field)
            for field in invalid_numeric_fields
        ]
        parsed["negative_numeric_fields"] = negative_numeric_fields
        return parsed

    def _get_field_label(self, field):
        """The listing line's label of ``field``, for a row read without header."""
        Line = self.env["wms.reception.listing.line"]
        return Line.fields_get([field], ["string"])[field]["string"]

    def _coerce(self, value, field, default):
        """Convertit la cellule vers le type Python attendu.

        INV-056 : une cellule ``Formula`` est lue comme la valeur cachée
        par openpyxl (``data_only=True``) ; le type d'origine (``str``)
        indique que la valeur est le texte de la formule et la cellule
        doit être considérée comme non calculée — ici, on retombe sur la
        valeur par défaut du champ. Toute autre valeur est traitée
        normalement.

        Une cellule numérique vide ou faite d'espaces (``""`` d'un CSV ou
        d'un XLSX) vaut, comme ``None``, la valeur par défaut du champ :
        la même chose qu'une colonne absente.
        """
        if value is None:
            return default
        if field in _NUMERIC_FIELDS and isinstance(value, str) and not value.strip():
            return default
        if field in ("quantity", "cartons_per_pallet"):
            try:
                number = float(value)
                # Arrondi vers le bas, non vers zéro : -0,5 carton reste
                # négatif et passe en quarantaine (même entier pour un positif).
                return math.floor(number) if math.isfinite(number) else _INVALID_NUMERIC
            except (TypeError, ValueError, OverflowError):
                return _INVALID_NUMERIC
        if field in ("declared_value", "weight", "unit_price_kg"):
            try:
                number = float(value)
                return number if math.isfinite(number) else _INVALID_NUMERIC
            except (TypeError, ValueError, OverflowError):
                return _INVALID_NUMERIC
        if field in ("expiry_date", "production_date"):
            return self._coerce_date(value)
        if isinstance(value, str):
            return value.strip()
        return self._normalize_text(value)

    def _normalize_text(self, value):
        """Safely turn unsupported XLSX cell values into plain text."""
        if value is None:
            return ""
        try:
            return str(value).strip()
        except (AttributeError, TypeError, ValueError):
            return ""

    def _coerce_date(self, value):
        """Accepte ISO, dd/mm/yyyy, datetime natif Odoo."""
        from datetime import date, datetime
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if not value:
            return False
        text = str(value).strip()
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
        return False  # date non reconnue

    def _qualify_one(self, listing, seq, parsed, seen_keys, Product):
        """Qualifie une ligne, retourne les vals de création.

        Le motif de rejet est posé ici, pas dans ``create`` : un
        ``@api.constrains`` ne verrait qu'un état final et perdrait
        la sémantique du rapport d'import.
        """
        Line = self.env["wms.reception.listing.line"]
        rejection = self._get_required_rejection_reason(parsed)
        if rejection:
            return self._rejected_vals(listing.id, seq, rejection, parsed)
        product = self._find_product_from_reference(
            Product, parsed["product_ref"], listing.company_id, listing.owner_id
        )
        if not product:
            return self._rejected_vals(
                listing.id, seq,
                Line._rejection_vals("unknown_product", parsed["product_ref"]), parsed,
            )
        # Deux lignes sans référence palette décrivent deux palettes.
        dup_key = self._get_file_duplicate_key(listing, product, parsed)
        if dup_key and dup_key in seen_keys:
            return self._rejected_vals(
                listing.id, seq, Line._rejection_vals("duplicate_in_file"), parsed,
            )
        if dup_key:
            seen_keys.add(dup_key)
        # Doublon contre la base (INV-053) : on interroge les lignes déjà
        # importées (state=imported) appartenant au même owner.
        if self._has_imported_duplicate(listing, product, parsed):
            return self._rejected_vals(
                listing.id, seq, Line._rejection_vals("already_imported"), parsed,
            )

        vals = self._valid_vals(listing.id, seq, parsed, product)
        if parsed["lot_name"] and parsed["expiry_date"]:
            # Acceptée : le lot existant garde sa DLC, la palette aussi.
            vals["wms_warning"] = listing._wms_lot_expiry_warning(
                listing._wms_find_lot(parsed["lot_name"], product), parsed["expiry_date"]
            )
        return vals

    def _get_required_rejection_reason(self, parsed):
        """Return the first mandatory-field qualification failure, if any."""
        Line = self.env["wms.reception.listing.line"]
        if parsed["invalid_numeric_fields"]:
            return Line._rejection_vals(
                "invalid_numeric", ", ".join(parsed["invalid_numeric_columns"])
            )
        if parsed["negative_numeric_fields"]:
            return Line._rejection_vals(
                "negative_value", ", ".join(parsed["negative_numeric_fields"])
            )
        if not parsed["client_ref"]:
            return Line._rejection_vals("client_ref_required")
        if not parsed["product_ref"]:
            return Line._rejection_vals("product_ref_required")
        if not parsed["quantity"] or parsed["quantity"] <= 0:
            return Line._rejection_vals("quantity_not_positive")
        return False

    def _find_product_from_reference(self, Product, product_ref, company=None, owner=None):
        """Find the catalogue product without creating one from listing data.

        ``company``: the listing's company. Only its products and the shared
        ones (no company) are found: a product of another company the user
        also works in is unknown to the listing, so its line is rejected as an
        unknown product instead of failing the company check of the whole
        import. ``owner``: the listing's client; its own article first, then a
        shared one, never another client's (CDC v3 §12.1). The lookup itself
        is ``product.product._wms_find_by_reference``.
        """
        return Product._wms_find_by_reference(product_ref, company, owner)

    def _get_file_duplicate_key(self, listing, product, parsed):
        """Build the normalized internal-file duplicate key (INV-053)."""
        Line = self.env["wms.reception.listing.line"]
        pallet_key = Line._normalize_duplicate_key(parsed["pallet_ref"])
        if not pallet_key:
            return False
        return (
            listing.owner_id.id,
            product.id,
            Line._normalize_duplicate_key(parsed["lot_name"]),
            Line._normalize_duplicate_key(parsed["client_ref"]),
            pallet_key,
        )

    def _has_imported_duplicate(self, listing, product, parsed):
        """Check the normalized duplicate key against already imported lines."""
        Line = self.env["wms.reception.listing.line"]
        return bool(
            Line.search(
                [
                    ("company_id", "=", listing.company_id.id),
                    ("owner_id", "=", listing.owner_id.id),
                    ("product_id", "=", product.id),
                    ("state", "=", "imported"),
                    (
                        "duplicate_pallet_ref_key", "=",
                        Line._normalize_duplicate_key(parsed["pallet_ref"]),
                    ),
                    (
                        "duplicate_lot_key", "=",
                        Line._normalize_duplicate_key(parsed["lot_name"]),
                    ),
                    (
                        "duplicate_client_ref_key",
                        "=",
                        Line._normalize_duplicate_key(parsed["client_ref"]),
                    ),
                ],
                limit=1,
            )
        )

    def _valid_vals(self, listing_id, seq, parsed, product):
        missing_dlc = not bool(parsed["expiry_date"])
        missing_lot = not bool((parsed["lot_name"] or "").strip())
        return {
            "listing_id": listing_id,
            "sequence": seq,
            "client_ref": parsed["client_ref"],
            "product_ref": parsed["product_ref"],
            "product_id": product.id,
            "product_name": parsed["product_name"] or product.name,
            "quantity": parsed["quantity"],
            "cartons_per_pallet": parsed["cartons_per_pallet"],
            "pallet_ref": parsed["pallet_ref"],
            "lot_name": parsed["lot_name"] or "",
            "expiry_date": parsed["expiry_date"],
            "declared_value": parsed["declared_value"],
            "dimension_name": parsed["dimension_name"],
            "weight": parsed["weight"],
            "unit_price_kg": parsed["unit_price_kg"],
            "production_date": parsed["production_date"],
            "state": "valid",
            "missing_dlc": missing_dlc,
            "missing_lot": missing_lot,
        }

    def _rejected_vals(self, listing_id, seq, rejection, parsed=None):
        vals = {
            "listing_id": listing_id,
            "sequence": seq,
            "state": "rejected",
            **rejection,
        }
        if parsed:
            vals.update(
                {
                    "client_ref": parsed["client_ref"],
                    "product_ref": parsed["product_ref"],
                    "product_name": parsed["product_name"],
                    "quantity": parsed["quantity"],
                    "cartons_per_pallet": parsed["cartons_per_pallet"],
                    "pallet_ref": parsed["pallet_ref"],
                    "lot_name": parsed["lot_name"] or "",
                    "expiry_date": parsed["expiry_date"],
                    "declared_value": parsed["declared_value"],
                    "dimension_name": parsed["dimension_name"],
                    "weight": parsed["weight"],
                    "unit_price_kg": parsed["unit_price_kg"],
                    "production_date": parsed["production_date"],
                }
            )
        return vals
