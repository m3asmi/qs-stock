# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Qualification of the lines of an initial stock import.

Each line is checked in file order, against the database and against the lines
of the same file accepted before it: two pallets of the file cannot take the
last place of a location. The rejection reasons carry the listing's prefixes
(``missing:``, ``duplicate:``, ``unknown_product:``, ``inconsistent:``), kept
outside ``_()`` as in the listing, so that they stay readable whatever the
language.
"""
import unicodedata
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta

from odoo import _, fields
from odoo.exceptions import ValidationError
from odoo.tools.sql import escape_like_value

from odoo.addons.wms_reception_listing.wizards.wms_reception_listing_import import (
    _REASON_DUPLICATE,
    _REASON_INCONSISTENT,
    _REASON_MISSING,
    _REASON_UNKNOWN_PRODUCT,
)

from .security import with_server_step


def entry_datetime(entry_date):
    """The pallet's reception date/time for an entry date of the file.

    Noon UTC keeps the same calendar day in UTC, which bounds the billing
    periods (``wms.billing.stock.basis``), and in the closing time zone, which
    decides the business day (``wms_audit_config``): midnight would move a
    pallet entered on the 1st of a month into the previous month east of UTC.
    """
    return datetime.combine(entry_date, time(12, 0))


def _fold(text):
    """A name as a file and the catalogue compare it: no case, accents or extra spaces."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    bare = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(bare.casefold().split())


class InitialStockQualifier:
    """Qualifies the lines of one import; one instance per qualification run."""

    def __init__(self, record):
        self.env = record.env
        self.record = record
        self.company = record.company_id
        self.today = fields.Date.context_today(record)
        self.import_date = fields.Date.context_today(record, record.import_datetime)
        self.engine = self.env["wms.location.engine"]
        # A line without a pallet format is a pallet of this one.
        self.default_dimension = record._wms_pallet_dimension()
        self.dimensions = None
        self.probes = {}
        self.owners = {}
        self.products = {}
        self.locations = {}
        self.pallet_refs = {}
        self.identities = {}
        self.serials = {}
        self.lots = {}
        self.accepted = defaultdict(list)

    def qualify(self, lines, keep_rejected=None):
        """Qualify ``lines`` in file order; ``keep_rejected`` keep their reason."""
        keep_rejected = keep_rejected or lines.browse()
        for line in lines.sorted("sequence"):
            if line not in keep_rejected:
                with_server_step(line).write(self._qualify_line(line))

    def _qualify_line(self, line):
        resolved = {
            "owner_id": False,
            "product_id": False,
            "location_id": False,
            "dimension_id": False,
        }
        owner = product = location = dimension = None
        reason = self._unreadable_reason(line) or self._missing_reason(line)
        if not reason:
            owner, reason = self._owner(line.owner_ref)
            resolved["owner_id"] = owner.id
        if not reason:
            product, reason = self._product(line.product_ref, owner)
            resolved["product_id"] = product.id
        if not reason:
            location, reason = self._location(line.location_ref)
            resolved["location_id"] = location.id
        if not reason:
            dimension, reason = self._dimension(line.pallet_format)
            resolved["dimension_id"] = dimension.id
        if not reason:
            reason = (
                self._tracking_reason(line, product)
                or self._quantity_reason(line, product)
                or self._entry_date_reason(line)
                or self._duplicate_reason(line, owner, product, location)
                or self._zone_reason(product, location)
                or self._capacity_reason(line, product, location, dimension)
            )
        if reason:
            return dict(resolved, state="rejected", rejection_reason=reason, wms_warning=False)
        self._accept(line, owner, product, location)
        return dict(
            resolved,
            state="valid",
            rejection_reason=False,
            wms_warning=self._lot_expiry_warning(line, product),
        )

    def _lot_expiry_warning(self, line, product):
        """Accepted: an existing lot keeps its DLC, and the pallet carries it.

        The warning names the lot and both dates; the confirmation applies the
        lot's (``wms.initial.stock.import._wms_pallet_expiry``).
        """
        if not (line.lot_name and line.expiry_date):
            return False
        key = (product.id, line.lot_name)
        if key not in self.lots:
            self.lots[key] = self.record._wms_find_lot(line.lot_name, product)
        return self.env["wms.reception.listing"]._wms_lot_expiry_warning(
            self.lots[key], line.expiry_date
        )

    # ------------------------------------------------------------------
    # Values the file must carry
    # ------------------------------------------------------------------
    def _unreadable_reason(self, line):
        """A cell that could not be read stays a reason until it is written."""
        if not line.unreadable_fields:
            return False
        names = line.unreadable_fields.split(",")
        return _REASON_MISSING + _(
            "value is invalid for: %s.",
            ", ".join(self.record._wms_column_labels(names)),
        )

    def _missing_reason(self, line):
        if not line.owner_ref:
            return _REASON_MISSING + _("client is required.")
        if not line.product_ref:
            return _REASON_MISSING + _("article is required.")
        if not line.location_ref:
            return _REASON_MISSING + _("location is required.")
        if line.carton_qty <= 0:
            return _REASON_MISSING + _("carton count must be a positive whole number.")
        if line.quantity <= 0:
            return _REASON_MISSING + _("quantity must be positive.")
        if not line.entry_date:
            return _REASON_MISSING + _("entry date is required.")
        return False

    # ------------------------------------------------------------------
    # Reference data
    # ------------------------------------------------------------------
    def _owner(self, reference):
        """The client by its client code, else by its exact name."""
        if reference not in self.owners:
            partners = self.env["res.partner"]
            company = [("company_id", "in", [False, self.company.id])]
            found = partners.search([("wms_client_code", "=", reference)] + company, limit=1)
            if not found:
                found = partners.search(
                    [("name", "=ilike", escape_like_value(reference)), ("parent_id", "=", False)]
                    + company,
                    limit=2,
                )
            reason = False
            if not found:
                reason = _REASON_INCONSISTENT + _("client %s is unknown.", reference)
            elif len(found) > 1:
                reason = _REASON_INCONSISTENT + _(
                    "client %s matches several partners: use its client code.", reference
                )
            self.owners[reference] = (partners if reason else found, reason)
        return self.owners[reference]

    def _product(self, reference, owner):
        """The article by its internal reference or barcode, as in a listing.

        Two clients may use the same reference (CDC v3 §12.1): the line's
        client's article first, then a shared one, never another client's.
        """
        key = (reference, owner.id)
        if key not in self.products:
            catalogue = self.env["product.product"].with_context(
                allowed_company_ids=self.company.ids
            )
            product = catalogue._wms_find_by_reference(
                reference, company=self.company, owner=owner
            )
            category = product.product_tmpl_id.wms_zone_category_id
            reason = False
            if not product:
                reason = _REASON_UNKNOWN_PRODUCT + _(
                    "article %s is not in the catalogue.", reference
                )
            elif not product.is_storable:
                reason = _REASON_INCONSISTENT + _(
                    "article %s is not stored in stock.", reference
                )
            elif not category.active:
                # The zone rule refuses an article without an active category
                # only in a categorised zone (stock.move._wms_check_zone_pair),
                # and the location engine refuses to place one: placing it
                # here would be blind.
                reason = _REASON_INCONSISTENT + _(
                    "article %s has no sanitary category: its location cannot be "
                    "checked against the zone rules. Set its category first.",
                    reference,
                )
            self.products[key] = (product.browse() if reason else product, reason)
        return self.products[key]

    def _location(self, reference):
        """The location by its barcode, else its full name, else its name."""
        if reference not in self.locations:
            locations = self.env["stock.location"]
            found = locations
            for field_name in ("barcode", "complete_name", "name"):
                found = locations.search(
                    [(field_name, "=", reference), ("company_id", "=", self.company.id)],
                    limit=2,
                )
                if found:
                    break
            reason = False
            if not found:
                reason = _REASON_INCONSISTENT + _("location %s is unknown.", reference)
            elif len(found) > 1:
                reason = _REASON_INCONSISTENT + _(
                    "location %s matches several locations: use its barcode.", reference
                )
            elif found.usage != "internal" or found.location_kind != "bin":
                # The storage positions are the bins the location engine
                # proposes (wms.location.engine._wms_base_domain).
                reason = _REASON_INCONSISTENT + _(
                    "location %s is not an internal storage position.", reference
                )
            elif "wms_inactive_reason" in found._fields and found.wms_inactive_reason:
                # Une position neutralisée (wms_warehouse_plan) ne prend aucun
                # stock nouveau ; sa garde exempte l'inventaire, chemin de la
                # reprise : la règle est appliquée ici.
                reasons = dict(
                    found._fields["wms_inactive_reason"]._description_selection(self.env)
                )
                reason = _REASON_INCONSISTENT + _(
                    "location %(location)s is inactive (%(reason)s): it takes no new stock.",
                    location=reference,
                    reason=reasons.get(found.wms_inactive_reason, found.wms_inactive_reason),
                )
            self.locations[reference] = (locations if reason else found, reason)
        return self.locations[reference]

    def _dimension(self, reference):
        """The pallet format by its name, case and accents aside; Euro without one."""
        if not reference:
            return self.default_dimension, False
        dimensions = self.env["wms.pallet.dimension"]
        if self.dimensions is None:
            # A short reference table, read once: each active format by its
            # name in the user's language and in English.
            self.dimensions = {}
            formats = dimensions.search([])
            for named in (formats, formats.with_context(lang="en_US")):
                for dimension in named:
                    key = _fold(dimension.name)
                    self.dimensions[key] = self.dimensions.get(key, dimensions) | dimension
        found = self.dimensions.get(_fold(reference), dimensions)
        if not found:
            return dimensions, _REASON_INCONSISTENT + _(
                "pallet format %s is unknown.", reference
            )
        if len(found) > 1:
            return dimensions, _REASON_INCONSISTENT + _(
                "pallet format %s matches several pallet formats.", reference
            )
        return found, False

    # ------------------------------------------------------------------
    # The line itself
    # ------------------------------------------------------------------
    def _tracking_reason(self, line, product):
        if product.tracking and not line.lot_name:
            return _REASON_MISSING + _(
                "lot is required for article %s.", product.display_name
            )
        if product.use_expiration_date and not line.expiry_date:
            return _REASON_MISSING + _(
                "expiry date is required for article %s.", product.display_name
            )
        if product.tracking == "serial" and product.uom_id.compare(line.quantity, 1):
            return _REASON_INCONSISTENT + _(
                "article %s is tracked by serial number: a line holds one unit.",
                product.display_name,
            )
        return False

    def _quantity_reason(self, line, product):
        # Une palette compte son stock en cartons (wms.pallet.
        # _wms_physical_residual, 1 unité = 1 carton) : en dessous elle naîtrait
        # entamée, au-dessus son reste serait faux dès la première sortie.
        if product.uom_id.compare(line.quantity, line.carton_qty):
            return _REASON_INCONSISTENT + _(
                "quantity %(quantity)s differs from the carton count %(cartons)s: a "
                "pallet counts its stock in cartons, one unit per carton.",
                quantity="%g" % line.quantity,
                cartons=line.carton_qty,
            )
        return False

    def _entry_date_reason(self, line):
        if line.entry_date > self.today:
            return _REASON_INCONSISTENT + _(
                "entry date %s is in the future.", fields.Date.to_string(line.entry_date)
            )
        if line.entry_date > self.import_date:
            return _REASON_INCONSISTENT + _(
                "entry date %(entry)s is after the import date %(import_date)s.",
                entry=fields.Date.to_string(line.entry_date),
                import_date=fields.Date.to_string(self.import_date),
            )
        return False

    def _duplicate_reason(self, line, owner, product, location):
        if product.tracking == "serial":
            reason = self._serial_reason(line, product)
            if reason:
                return reason
        pallets = self.env["wms.pallet"]
        reference = (line.client_pallet_ref or "").strip()
        if reference:
            earlier = self.pallet_refs.get((owner.id, reference.casefold()))
            if earlier:
                return _REASON_DUPLICATE + _(
                    "same client pallet reference as line %s.", earlier
                )
            existing = pallets.search(
                [
                    ("owner_id", "=", owner.id),
                    ("client_ref", "=ilike", escape_like_value(reference)),
                ],
                limit=1,
            )
            if existing:
                return _REASON_DUPLICATE + _(
                    "pallet %(pallet)s already carries client pallet reference "
                    "%(reference)s for this client.",
                    pallet=existing.name,
                    reference=reference,
                )
            return False
        # Sans référence, une palette se reconnaît à son client, son article,
        # son lot, son emplacement et sa date d'entrée : deux lignes du fichier
        # ou une palette déjà importée qui les partagent sont la même palette.
        earlier = self.identities.get(self._identity(line, owner, product, location))
        if earlier:
            return _REASON_DUPLICATE + _(
                "same client, article, lot, location and entry date as line %s: "
                "give each pallet its client pallet reference.",
                earlier,
            )
        same_lot = (
            [("lot_line_ids.lot_id.name", "=", line.lot_name)]
            if line.lot_name
            else [("lot_id", "=", False)]
        )
        day_start, day_end = self._day_bounds(line.entry_date)
        existing = pallets.search(
            [
                ("owner_id", "=", owner.id),
                ("product_id", "=", product.id),
                ("location_id", "=", location.id),
                ("reception_datetime", ">=", day_start),
                ("reception_datetime", "<", day_end),
            ]
            + same_lot,
            limit=1,
        )
        if existing:
            return _REASON_DUPLICATE + _(
                "already in stock: pallet %s holds this article and lot at this "
                "location since the same entry date.",
                existing.name,
            )
        return False

    def _serial_reason(self, line, product):
        """A serial number names one unit: once in the file, never already in stock.

        Odoo's own check groups quants by location, so two pallets of the file
        in two places would both pass it.
        """
        earlier = self.serials.get((product.id, line.lot_name))
        if earlier:
            return _REASON_DUPLICATE + _(
                "serial number %(serial)s is already on line %(line)s.",
                serial=line.lot_name,
                line=earlier,
            )
        held = self.env["stock.quant"].search_count(
            [
                ("product_id", "=", product.id),
                ("lot_id.name", "=", line.lot_name),
                ("quantity", ">", 0),
                ("location_id.usage", "=", "internal"),
                ("company_id", "=", self.company.id),
            ],
            limit=1,
        )
        if held:
            return _REASON_DUPLICATE + _(
                "serial number %s is already in stock.", line.lot_name
            )
        return False

    def _day_bounds(self, day):
        """The UTC bounds of a calendar day, as the importing user lives it.

        The entry date of the file is a local calendar day, the one that
        ``context_today`` also gives the entry dates their bound in: the
        user's time zone (``env.tz``, UTC without one). A pallet received at
        any hour of that day falls between these bounds, and so does an
        imported one, dated at noon UTC.
        """
        tz = self.env.tz
        return tuple(
            datetime.combine(start, time.min, tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
            for start in (day, day + timedelta(days=1))
        )

    # ------------------------------------------------------------------
    # The location
    # ------------------------------------------------------------------
    def _zone_reason(self, product, location):
        """The zone rule of wms_zone_constraint, on the location and on its zone.

        A derogation is granted to one pallet (INV-017) and an imported pallet
        does not exist yet: none can apply, hence ``ignore_derogation``.
        """
        moves = self.env["stock.move"]
        for target in location | location.zone_location_id:
            try:
                moves._wms_check_zone_pair(product, target, ignore_derogation=True)
            except ValidationError:
                return _REASON_INCONSISTENT + _(
                    "location %(location)s is in a zone forbidden for article "
                    "%(article)s.",
                    location=location.display_name,
                    article=product.display_name,
                )
        return False

    def _probe(self, dimension):
        """A pallet of this format, and the domain of the positions that take it."""
        if dimension.id not in self.probes:
            probe = self.env["wms.pallet"].new({"dimension_id": dimension.id})
            # The storage categories that refuse this format, as the engine
            # filters its candidates (None: no format restriction applies).
            self.probes[dimension.id] = (probe, self.engine._wms_dimension_domain(probe))
        return self.probes[dimension.id]

    def _capacity_reason(self, line, product, location, dimension):
        """The capacity rules of the location engine, counting the earlier lines."""
        # The capacity of a position is counted in pallets of the line's format
        # (wms.location.engine._wms_free_slots).
        probe, format_domain = self._probe(dimension)
        # Critère 7 du moteur (format de palette) : une catégorie de stockage
        # qui déclare ses capacités sans ce format le refuse.
        if format_domain and not location.filtered_domain(format_domain):
            return _REASON_INCONSISTENT + _(
                "location %(location)s does not take this pallet format (%(format)s).",
                location=location.display_name,
                format=dimension.display_name,
            )
        accepted = self.accepted[location.id]
        category = location.storage_category_id
        free = self.engine._wms_free_slots(probe, location)
        full = free is not None and free - len(accepted) <= 0
        # _check_can_be_used ne voit que le stock en base : ses deux règles
        # « vide seulement » et « même article seulement » sont appliquées ici
        # aux lignes du fichier déjà acceptées pour cet emplacement.
        if accepted and category.allow_new_product == "empty":
            full = True
        if category.allow_new_product == "same" and any(
            other != product for other, _quantity in accepted
        ):
            full = True
        location_qty = self.engine._get_location_qty(location) + sum(
            quantity for _other, quantity in accepted
        )
        # _check_can_be_used pèse le stock en base et cette ligne seulement :
        # le poids des lignes déjà acceptées s'ajoute, contre le même plafond
        # et le même poids prévisionnel d'Odoo.
        if accepted and category:
            weight = location._get_weight()[location]["forecast_weight"] + sum(
                other.weight * quantity for other, quantity in accepted
            )
            if category.max_weight < weight + product.weight * line.quantity:
                full = True
        if full or not location._check_can_be_used(
            product, quantity=line.quantity, location_qty=location_qty
        ):
            return _REASON_INCONSISTENT + _(
                "location %s cannot take this pallet: it is full, or its storage "
                "category refuses it.",
                location.display_name,
            )
        return False

    def _accept(self, line, owner, product, location):
        reference = (line.client_pallet_ref or "").strip()
        if reference:
            self.pallet_refs[(owner.id, reference.casefold())] = line.sequence
        else:
            self.identities[self._identity(line, owner, product, location)] = line.sequence
        if product.tracking == "serial":
            self.serials[(product.id, line.lot_name)] = line.sequence
        self.accepted[location.id].append((product, line.quantity))

    @staticmethod
    def _identity(line, owner, product, location):
        """A pallet without client reference: client, article, lot, place, day."""
        return (owner.id, product.id, line.lot_name or "", location.id, line.entry_date)
