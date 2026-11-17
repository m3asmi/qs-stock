# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Import du listing de sortie client (import Excel).

Ce fichier est une **frontière avec l'extérieur** : il transcrit un classeur
que l'entrepôt ne maîtrise pas en lignes qui feront sortir de la marchandise. Trois
règles y sont non négociables :

1. **Rien n'est deviné.** Article, propriétaire, quantité et unité doivent se
   résoudre sans ambiguïté ; une coercition silencieuse serait un défaut, pas
   une commodité.
2. **Rien n'est ignoré.** Chaque ligne du fichier produit une ligne de
   demande, acceptée ou rejetée avec son motif (INV-128).
3. **Rien n'est partiel.** La qualification s'exécute dans un point de
   sauvegarde : un fichier qui casse en cours de lecture ne laisse aucune
   ligne derrière lui.

La **lecture** du fichier (bornes de taille, gardes anti zip-bomb, flux
XLSX/CSV, reconnaissance d'en-têtes) est celle de TASK-061, réutilisée telle
quelle : deux lecteurs de fichier client divergeraient à la première
correction de sécurité. Seule la **qualification**, propre à la sortie, vit
ici.
"""

import logging
import unicodedata

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.wms_reception_listing.models.limits import check_file_size
from odoo.addons.wms_reception_listing.wizards.wms_reception_listing_import import (
    _HEADER_ALIASES,
)

from ..models.wms_outbound_request_line import (
    REASON_DUPLICATE,
    REASON_MISSING,
    REASON_OWNER_MISMATCH,
    REASON_UNAVAILABLE,
    REASON_UNIT,
    REASON_UNKNOWN_PRODUCT,
)
from ..models.security import with_server_guard

_logger = logging.getLogger(__name__)

# Unités acceptées pour une quantité en cartons. Tout le reste est
# rejeté : convertir « kg » ou « palette » en cartons serait une invention.
_CARTON_UNITS = {
    "carton",
    "cartons",
    "ctn",
    "ct",
    "colis",
    "caisse",
    "caisses",
    "box",
    "boxes",
    "cs",
}
# Alias d'en-tête propres à la sortie ; les autres viennent de TASK-061.
_UNIT_ALIASES = {
    "unite",
    "unité",
    "unites",
    "unités",
    "unit",
    "units",
    "uom",
    "um",
    "unite de mesure",
    "unité de mesure",
}


class WmsOutboundRequestImport(models.TransientModel):
    _name = "wms.outbound.request.import"
    _description = "Outbound Request Import Wizard"

    request_id = fields.Many2one(
        comodel_name="wms.outbound.request",
        string="Outbound Request",
        required=True,
        ondelete="cascade",
        check_company=True,
    )
    owner_id = fields.Many2one(
        related="request_id.owner_id", string="Client (Owner)", readonly=True
    )
    file = fields.Binary(string="File", required=True)
    filename = fields.Char(string="Filename", required=True)
    state = fields.Selection(
        selection=[("draft", "Draft"), ("done", "Done")], default="draft"
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self.env.company,
        required=True,
        readonly=True,
    )

    # ------------------------------------------------------------------
    # Action principale
    # ------------------------------------------------------------------
    def action_import(self):
        self.ensure_one()
        request = self.request_id
        self._check_can_import(request)
        content = check_file_size(self.env, self.file or b"")
        if not content:
            raise UserError(_("The uploaded file is empty."))
        ext = (self.filename or "").rsplit(".", 1)[-1].lower()
        if ext not in ("xlsx", "csv"):
            raise UserError(
                _("Unsupported file type '%s'. Expected .xlsx or .csv.", ext)
            )
        # Le point de sauvegarde tient la promesse « jamais d'import
        # partiel » : une erreur en cours de qualification annule les lignes
        # déjà écrites au lieu de laisser une demande à moitié transcrite.
        with self.env.cr.savepoint():
            counters = self._qualify_file(request, content, ext)
            with_server_guard(request).write(
                {
                    "raw_file": self.file,
                    "filename": self.filename,
                    "import_datetime": fields.Datetime.now(),
                    "read_row_count": counters["read"],
                    "blank_row_count": counters["blank"],
                }
            )
        self.state = "done"
        self._log_import_summary(request)
        return {
            "type": "ir.actions.act_window",
            "res_model": "wms.outbound.request",
            "res_id": request.id,
            "view_mode": "form",
            "target": "current",
        }

    def _check_can_import(self, request):
        self.ensure_one()
        # Même verrou que l'ajout manuel d'une ligne : l'un attend que l'autre
        # ait fini, aucun ne qualifie contre des engagements périmés.
        request._wms_lock_for_edit()
        if request.company_id != self.company_id:
            raise UserError(
                _("The request and the import must belong to the same company.")
            )
        if request.state != "draft":
            raise UserError(
                _("Request %s is no longer a draft: it cannot be re-imported.", request.name)
            )
        if request.line_ids:
            raise UserError(
                _(
                    "Request %s already carries imported lines. Create a new "
                    "request rather than merging two client files into one.",
                    request.name,
                )
            )

    # ------------------------------------------------------------------
    # Lecture — déléguée à la brique durcie de TASK-061
    # ------------------------------------------------------------------
    def _reader(self):
        """Assistant de TASK-061 utilisé comme lecteur, sans enregistrement.

        Les méthodes empruntées (``_read_xlsx``, ``_read_csv``,
        ``_check_row_limits``, ``_build_column_map``, ``_coerce_date``) ne
        lisent que ``self.env`` : un recordset vide suffit, et rien n'est
        créé côté réception.
        """
        return self.env["wms.reception.listing.import"]

    def _qualify_file(self, request, content, ext):
        reader = self._reader()
        max_bytes = reader._get_max_bytes()
        try:
            rows = (
                reader._read_xlsx(content, max_bytes)
                if ext == "xlsx"
                else reader._read_csv(content)
            )
            header = next(rows, None)
        except UserError:
            raise
        except Exception:
            # Un fichier illisible doit produire un refus parlant, jamais une
            # exception nue remontée à l'utilisateur.
            raise UserError(_("The uploaded file could not be parsed.")) from None
        if header is None or not any(
            self._text(cell) for cell in header
        ):
            # Fichier vide (ou sans ligne d'en-tête) : rapport « 0 ligne lue »,
            # pas d'exception — un classeur vide n'est pas un fichier cassé.
            return {"read": 0, "blank": 0}
        reader._check_row_limits(header)
        column_map = self._build_column_map(header)
        if "product_ref" not in column_map:
            raise UserError(
                _(
                    "No usable column header found: the article reference column "
                    "is required to interpret a client outbound listing."
                )
            )
        return self._qualify_rows(request, rows, column_map)

    def _build_column_map(self, header):
        """Carte des colonnes : celle de TASK-061, plus deux tolérances.

        La grille d'alias est celle de TASK-061 — une seconde grille
        divergerait dès la première colonne ajoutée au format. Deux passes
        s'y ajoutent ici, propres à la sortie :

        * les accents sont repliés (« Référence article » ≡ « reference
          article ») : un classeur client écrit en français ne doit pas être
          refusé pour une cédille ;
        * la colonne « Unité » est reconnue, car une quantité dont l'unité
          n'est pas résolue est un rejet, jamais une conversion implicite.
        """
        reader = self._reader()
        column_map = reader._build_column_map(header)
        used = set(column_map.values())
        folded_aliases = {
            field: {self._fold(alias) for alias in aliases}
            for field, aliases in _HEADER_ALIASES.items()
        }
        folded_aliases["unit"] = {self._fold(alias) for alias in _UNIT_ALIASES}
        for index, raw in enumerate(header):
            if index in used:
                continue
            label = self._fold(raw)
            if not label:
                continue
            for field, aliases in folded_aliases.items():
                if field in column_map:
                    continue
                if label in aliases:
                    column_map[field] = index
                    used.add(index)
                    break
        return column_map

    @api.model
    def _fold(self, value):
        """Normaliser un en-tête : sans accent, sans casse, sans séparateur."""
        text = self._text(value).lower().replace("_", " ").replace("-", " ")
        decomposed = unicodedata.normalize("NFKD", text)
        stripped = "".join(
            char for char in decomposed if not unicodedata.combining(char)
        )
        return " ".join(stripped.split())

    # ------------------------------------------------------------------
    # Qualification
    # ------------------------------------------------------------------
    def _qualify_rows(self, request, rows, column_map):
        """Une ligne de fichier → une ligne de demande, acceptée ou rejetée."""
        reader = self._reader()
        max_lines = reader._get_max_lines()
        seen_keys = set()
        partner_cache = {}
        # Engagements déjà pris par les lignes précédentes du même fichier :
        # deux lignes ne peuvent pas promettre deux fois le même carton.
        committed_product = {}
        committed_lot = {}
        committed_pallet = {}
        # Le stock ne bouge pas pendant la lecture d'un fichier : le total
        # disponible est calculé une fois par (article, lot), les engagements
        # des lignes précédentes étant suivis à part.
        availability_cache = {}
        vals_list = []
        read_count = 0
        blank_count = 0
        for index, row in enumerate(rows, start=1):
            if index > max_lines:
                raise UserError(_("The file has more rows than permitted."))
            reader._check_row_limits(row)
            if not any(str(cell).strip() for cell in row if cell is not None):
                blank_count += 1
                continue
            read_count += 1
            parsed = self._parse_row(row, column_map, reader)
            vals_list.append(
                self._qualify_one(
                    request,
                    read_count,
                    parsed,
                    seen_keys,
                    partner_cache,
                    committed_product,
                    committed_lot,
                    availability_cache,
                    committed_pallet=committed_pallet,
                )
            )
        if vals_list:
            with_server_guard(self.env["wms.outbound.request.line"]).create(vals_list)
        return {"read": read_count, "blank": blank_count}

    def _parse_row(self, row, column_map, reader):
        def cell(field):
            position = column_map.get(field)
            if position is None or position >= len(row):
                return None
            return row[position]

        quantity_ok, quantity = self._coerce_quantity(cell("quantity"))
        return {
            "client_ref": self._text(cell("client_ref")),
            "product_ref": self._text(cell("product_ref")),
            "product_name": self._text(cell("product_name")),
            "quantity_ok": quantity_ok,
            "quantity": quantity,
            "unit": self._text(cell("unit")),
            "pallet_ref": self._text(cell("pallet_ref")),
            "lot_name": self._text(cell("lot_name")),
            "expiry_date": reader._coerce_date(cell("expiry_date")),
        }

    @api.model
    def _text(self, value):
        if value is None:
            return ""
        try:
            return str(value).strip()
        except (AttributeError, TypeError, ValueError):
            return ""

    @api.model
    def _coerce_quantity(self, value):
        """Une quantité doit être un entier positif — jamais approchée."""
        if value in (None, ""):
            return False, 0
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return False, 0
        if number != number or number in (float("inf"), float("-inf")):
            return False, 0
        if number != int(number):
            # Un demi-carton n'existe pas : arrondir déciderait à la place du
            # client ce qu'il faut charger.
            return False, 0
        return True, int(number)

    def _qualify_one(
        self,
        request,
        sequence,
        parsed,
        seen_keys,
        partner_cache,
        committed_product,
        committed_lot,
        availability_cache,
        product=None,
        manual=False,
        committed_pallet=None,
    ):
        """Qualifier une ligne. ``product`` : l'article déjà choisi à la main,
        que la référence ne doit jamais remplacer par un homonyme.

        ``manual`` : ligne saisie à la main, qui ne change que le message du
        doublon — la règle est la même pour l'import et la saisie.

        ``committed_pallet`` : cartons déjà engagés par les lignes précédentes
        du fichier, par palette (``pallet.id``) et par palette et lot
        (``(pallet.id, lot.id)``).
        """
        base = {
            "request_id": request.id,
            "sequence": sequence,
            "client_ref": parsed["client_ref"],
            "product_ref": parsed["product_ref"],
            "product_name": parsed["product_name"],
            "unit_label": parsed["unit"],
            "quantity_requested": parsed["quantity"] if parsed["quantity"] > 0 else 0,
            "pallet_ref": parsed["pallet_ref"],
            "lot_name": parsed["lot_name"],
            "expiry_date": parsed["expiry_date"],
            "quantity": 0,
        }

        # 1. Le client nommé dans le fichier ne peut pas en désigner un autre.
        mismatch = self._owner_mismatch_reason(request, parsed, partner_cache)
        if mismatch:
            return self._rejected(base, mismatch)

        # 2. Article — jamais créé depuis un fichier de sortie.
        if product is None and not parsed["product_ref"]:
            return self._rejected(
                base, REASON_MISSING + _(" article reference is required.")
            )
        if product is None:
            product = self._find_product(parsed["product_ref"], request)
        if not product:
            return self._rejected(
                base,
                REASON_UNKNOWN_PRODUCT
                + _(" article '%s' is not in the catalogue.", parsed["product_ref"]),
            )
        base["product_id"] = product.id
        base["product_name"] = parsed["product_name"] or product.name
        # Décision du 17/11 : une variante générée sans référence ne sert à
        # rien tant que sa fiche ne l'a pas reçue, choisie à la main non plus.
        if product._wms_missing_reference_for_use(request.company_id):
            return self._rejected(
                base,
                REASON_MISSING
                + _(
                    " article '%s' has no internal reference: set it on the "
                    "article before using it.",
                    product.display_name,
                ),
            )
        # L'article choisi à la main peut appartenir à un autre client (CDC v3
        # §12.1) : il ne sert jamais la demande d'un autre client.
        if product.wms_owner_id and product.wms_owner_id != request.owner_id:
            return self._rejected(
                base,
                REASON_OWNER_MISMATCH
                + _(
                    " article '%(product)s' belongs to another client than %(owner)s.",
                    product=product.default_code or product.display_name,
                    owner=request.owner_id.display_name,
                ),
            )

        # 3. Unité — reconnue, sinon rejet ; aucune conversion implicite.
        unit_reason = self._unit_reason(parsed["unit"], product)
        if unit_reason:
            return self._rejected(base, unit_reason)

        # 4. Quantité.
        if not parsed["quantity_ok"]:
            return self._rejected(
                base,
                REASON_MISSING
                + _(" quantity is not a whole number of cartons."),
            )
        if parsed["quantity"] <= 0:
            return self._rejected(
                base, REASON_MISSING + _(" quantity must be positive.")
            )

        # 5. Doublon interne au fichier — même grille que TASK-061. Une ligne
        # à palette n'est comparée ici qu'aux lignes sans palette ; la même
        # palette se compare une fois la palette résolue (5 bis).
        pallet_ref = parsed["pallet_ref"]
        if self._is_duplicate(
            seen_keys, product, parsed["lot_name"], pallet_named=bool(pallet_ref)
        ):
            return self._duplicate_rejected(base, manual)

        # 6. Lot demandé — il doit exister et appartenir au client.
        lot = self.env["stock.lot"]
        if parsed["lot_name"]:
            lot = self._find_lot(request, product, parsed["lot_name"])
            if not lot and pallet_ref:
                return self._rejected(
                    base,
                    REASON_UNAVAILABLE
                    + _(
                        " pallet '%(pallet)s': lot '%(lot)s' is unknown for this "
                        "article.",
                        pallet=pallet_ref,
                        lot=parsed["lot_name"],
                    ),
                )
            if not lot:
                return self._rejected(
                    base,
                    REASON_UNAVAILABLE
                    + _(" lot '%s' is unknown for this article.", parsed["lot_name"]),
                )
            base["lot_id"] = lot.id

        # 6 bis. Palette nommée — imposée, jamais remplacée (décision du 09/11).
        pallet = self.env["wms.pallet"]
        if pallet_ref:
            pallet, reason = self._resolve_pallet(
                request, product, lot, pallet_ref, availability_cache
            )
            if reason:
                return self._rejected(base, reason)
            base["pallet_id"] = pallet.id
            # 5 bis. Même article, même lot, même palette : un doublon.
            if self._duplicate_key(product, parsed["lot_name"], pallet) in seen_keys:
                return self._duplicate_rejected(base, manual)

        # 7. Disponibilité chez ce propriétaire, et chez lui seul (INV-127).
        if committed_pallet is None:
            committed_pallet = {}
        available = self._remaining_available(
            request, product, lot, committed_product, committed_lot, availability_cache
        )
        if pallet:
            available = min(
                available, self._pallet_remaining(request, pallet, lot, committed_pallet)
            )
        base["quantity_available"] = available
        if available <= 0 and pallet:
            return self._rejected(
                base,
                REASON_UNAVAILABLE
                + _(
                    " pallet '%(pallet)s' has no carton of '%(product)s'%(lot)s "
                    "left to serve.",
                    pallet=pallet_ref,
                    product=parsed["product_ref"],
                    lot=_(" for lot '%s'", parsed["lot_name"])
                    if parsed["lot_name"]
                    else "",
                ),
            )
        if available <= 0:
            return self._rejected(
                base,
                REASON_UNAVAILABLE
                + _(
                    " no stock of '%(product)s'%(lot)s belongs to %(owner)s.",
                    product=parsed["product_ref"],
                    lot=_(" for lot '%s'", parsed["lot_name"])
                    if parsed["lot_name"]
                    else "",
                    owner=request.owner_id.display_name,
                ),
            )
        seen_keys.add(self._duplicate_key(product, parsed["lot_name"], pallet))
        retained = min(parsed["quantity"], available)
        committed_product[product.id] = (
            committed_product.get(product.id, 0) + retained
        )
        if lot:
            lot_key = (product.id, lot.id)
            committed_lot[lot_key] = committed_lot.get(lot_key, 0) + retained
        if pallet:
            for pallet_key in (pallet.id, (pallet.id, lot.id)) if lot else (pallet.id,):
                committed_pallet[pallet_key] = (
                    committed_pallet.get(pallet_key, 0) + retained
                )
        base.update(
            {
                "state": "accepted",
                "quantity": retained,
                "is_partial": retained < parsed["quantity"],
            }
        )
        return base

    # ------------------------------------------------------------------
    # Résolutions élémentaires
    # ------------------------------------------------------------------
    def _rejected(self, base, reason):
        vals = dict(base)
        vals.update({"state": "rejected", "rejection_reason": reason})
        return vals

    def _duplicate_rejected(self, base, manual):
        if manual:
            return self._rejected(
                base,
                REASON_DUPLICATE
                + _(
                    " the request already has an accepted line for this "
                    "article and lot: change the quantity of that line "
                    "instead."
                ),
            )
        return self._rejected(
            base,
            REASON_DUPLICATE
            + _(
                " an earlier line of the file already asks for this article "
                "and lot: merge the two quantities into one line."
            ),
        )

    @api.model
    def _duplicate_key(self, product, lot_name, pallet=None):
        """Clé de doublon d'une demande : l'article, le lot (vide compris) et la
        palette imposée (``False`` sans palette).

        Décision de l'exploitant du 2026-09-24 : la référence client ne
        distingue plus deux lignes, à l'import comme à la saisie. Une seconde
        ligne du même article et du même lot se corrige en changeant la
        quantité de la première. Elle remplace la grille de TASK-061
        (article, lot, référence client) que TASK-082 reprenait. Décision du
        09/11 : deux palettes imposées différentes distinguent deux lignes
        (``_is_duplicate``).
        """
        return (product.id, self._normalize_key(lot_name), pallet.id if pallet else False)

    @api.model
    def _is_duplicate(self, seen_keys, product, lot_name, pallet_named=False):
        """Une ligne sans palette double toute ligne du même article et lot ;
        une ligne à palette, avant résolution, double une ligne sans palette."""
        key = self._duplicate_key(product, lot_name)
        if pallet_named:
            return key in seen_keys
        return any(seen[:2] == key[:2] for seen in seen_keys)

    def _resolve_pallet(self, request, product, lot, reference, cache):
        """La palette que nomme le fichier, ou le motif de rejet.

        Égalité exacte sur la référence palette ou la référence client, parmi
        les seules palettes que le client peut faire sortir de cet article (et
        de ce lot) : aucune recherche approchée, aucune palette d'un autre
        client.
        """
        key = ("pallets", product.id, lot.id if lot else False)
        if key not in cache:
            cache[key] = request._wms_owner_pallets(product, lot)
        matches = cache[key].filtered(
            lambda pallet: reference in (pallet.name, pallet.client_ref)
        )
        if len(matches) > 1:
            return matches.browse(), REASON_UNAVAILABLE + _(
                " pallet '%s' designates several pallets of this client "
                "(reference or client reference): write the pallet reference.",
                reference,
            )
        if not matches:
            return matches, REASON_UNAVAILABLE + _(
                " pallet '%(pallet)s' holds no '%(product)s'%(lot)s of %(owner)s "
                "that can be served: unknown pallet, other client, other "
                "article or lot, or pallet not available.",
                pallet=reference,
                product=product.default_code or product.display_name,
                lot=_(" for lot '%s'", lot.name) if lot else "",
                owner=request.owner_id.display_name,
            )
        return matches, False

    @api.model
    def _pallet_remaining(self, request, pallet, lot, committed_pallet):
        """Disponible de la palette (et du lot), engagements du fichier déduits."""
        remaining = request._wms_pallet_available(pallet) - committed_pallet.get(
            pallet.id, 0
        )
        if lot:
            remaining = min(
                remaining,
                request._wms_pallet_available(pallet, lot)
                - committed_pallet.get((pallet.id, lot.id), 0),
            )
        return max(remaining, 0)

    @api.model
    def _normalize_key(self, value):
        return (value or "").strip().casefold()

    def _find_product(self, reference, request):
        """Article du catalogue, par code interne ou code-barres.

        Jamais de recherche par désignation : deux articles peuvent porter un
        libellé proche, et servir le mauvais est le défaut que cette tâche
        doit empêcher. Deux clients pouvant employer la même référence (CDC v3
        §12.1) : l'article du client de la demande d'abord, puis un article
        partagé, jamais celui d'un autre client.
        """
        return self.env["product.product"]._wms_find_by_reference(
            reference, company=request.company_id, owner=request.owner_id
        )

    def _find_lot(self, request, product, lot_name):
        return self.env["stock.lot"].search(
            [
                ("name", "=", lot_name),
                ("product_id", "=", product.id),
                ("company_id", "in", [False, request.company_id.id]),
            ],
            limit=1,
        )

    def _owner_mismatch_reason(self, request, parsed, partner_cache):
        """Refuser une ligne dont la colonne « Client » désigne un autre client.

        Le propriétaire n'est **jamais** inféré depuis le fichier : il vient
        de la demande. Cette colonne ne sert donc qu'à détecter une
        contradiction. Une valeur qui ne désigne aucun partenaire connu est
        traitée pour ce qu'elle est — une simple référence client.
        """
        value = parsed["client_ref"]
        if not value:
            return False
        partners = self._resolve_partners(value, partner_cache)
        if not partners:
            return False
        if request.owner_id in partners:
            return False
        return REASON_OWNER_MISMATCH + _(
            " the file names '%(file_client)s' while the request belongs to "
            "%(owner)s.",
            file_client=value,
            owner=request.owner_id.display_name,
        )

    def _resolve_partners(self, value, partner_cache):
        key = self._normalize_key(value)
        if key in partner_cache:
            return partner_cache[key]
        pattern = self._escape_like(value)
        partners = self.env["res.partner"].search(
            [
                "|",
                "|",
                ("ref", "=ilike", pattern),
                ("name", "=ilike", pattern),
                ("vat", "=ilike", pattern),
            ],
            limit=5,
        )
        partner_cache[key] = partners
        return partners

    @api.model
    def _escape_like(self, value):
        """Neutraliser les jokers d'un ``ILIKE`` venant du fichier client."""
        return (
            (value or "")
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )

    def _unit_reason(self, unit, product):
        if not unit:
            # Colonne absente ou vide : le format exprime les quantités en
            # cartons, c'est la lecture par défaut du format.
            return False
        normalized = unit.strip().casefold().rstrip(".")
        if normalized in _CARTON_UNITS:
            return False
        if normalized == (product.uom_id.name or "").strip().casefold():
            return False
        return REASON_UNIT + _(
            " unit '%(unit)s' cannot be resolved into cartons for '%(product)s'.",
            unit=unit,
            product=product.default_code or product.name,
        )

    def _remaining_available(
        self, request, product, lot, committed_product, committed_lot, cache
    ):
        """Disponible restant pour cette ligne, engagements du fichier déduits."""
        product_available = self._total_available(request, product, None, cache) - (
            committed_product.get(product.id, 0)
        )
        if not lot:
            return max(product_available, 0)
        lot_available = self._total_available(request, product, lot, cache) - (
            committed_lot.get((product.id, lot.id), 0)
        )
        return max(min(product_available, lot_available), 0)

    def _total_available(self, request, product, lot, cache):
        key = (product.id, lot.id if lot else False)
        if key not in cache:
            cache[key] = request._wms_available_cartons(product, lot)
        return cache[key]

    # ------------------------------------------------------------------
    # Journalisation
    # ------------------------------------------------------------------
    def _log_import_summary(self, request):
        """Journaliser le décompte — jamais une valeur déclarée.

        Un échec de journalisation ne doit pas faire échouer un import déjà
        commis ; le rapport, lui, est porté par la demande.
        """
        try:
            _logger.info(
                "outbound request %s: %d row(s) read, %d accepted (%d partial), "
                "%d rejected [missing=%d duplicate=%d unknown_product=%d "
                "unavailable=%d owner_mismatch=%d unit=%d]",
                request.name,
                request.read_row_count,
                request.accepted_count,
                request.partial_count,
                request.rejected_count,
                request.missing_data_count,
                request.duplicate_count,
                request.unknown_product_count,
                request.unavailable_count,
                request.owner_mismatch_count,
                request.invalid_unit_count,
            )
        except Exception:  # noqa: BLE001 - l'observabilité ne bloque jamais
            _logger.debug("outbound import summary logging failed", exc_info=True)
