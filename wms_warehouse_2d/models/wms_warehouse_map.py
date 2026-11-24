# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import re

from odoo import api, fields, models
from odoo.tools.misc import format_date, formatLang

#: Seuil d'occupation : « Orange : emplacement partiellement occupé (< 80 %) ;
#: Rouge : emplacement plein ». En deçà du seuil, l'emplacement est partiel ;
#: au-delà, il est annoncé plein — un emplacement rempli à 85 % n'accueillera
#: plus une palette entière, l'annoncer « partiel » enverrait le cariste pour
#: rien.
FULL_THRESHOLD_PERCENT = 80

#: États d'âge du stock, du plus récent au plus ancien : une case prend l'âge
#: de sa position la plus ancienne.
AGE_STATES = ("none", "fresh", "aging", "old")

# fill_state values from stock_location_fill_state module
FILL_STATE_MAP = {
    "empty": "empty",
    "filled": "full",
    "being_filled": "partial",
    "being_emptied": "partial",
    False: "unknown",
    None: "unknown",
}


def fill_state_label(env, code):
    """Libellé affiché pour un état de remplissage.

    Traduit à la lecture, et non figé dans une table : la valeur part en JSON
    vers le composant du plan, qui la rend telle quelle — sans traduction ici,
    le badge affichait « Empty » sous une légende disant « Vide ». La langue
    est celle de `env` : une fonction de module n'a ni `self` ni contexte où
    `_()` la trouverait hors d'une requête HTTP.
    """
    return {
        "empty": env._("Empty"),
        "full": env._("Full"),
        "partial": env._("Partial"),
        "blocked": env._("Blocked"),
        "unknown": env._("Unknown"),
    }.get(code, env._("Unknown"))


def _natural_key(value):
    """Clé de tri d'un code : « E10 » vient après « E9 », pas après « E1 »."""
    return [
        int(part) if part.isdigit() else part
        for part in re.split(r"(\d+)", value or "")
    ]


class WmsWarehouseMap(models.AbstractModel):
    """Provides map data for the OWL 2D warehouse map component.

    This is a read-only service model — it writes nothing and exposes
    no stored fields. All data is computed on demand from stock.location
    and stock.quant records visible to the requesting user.

    Deux familles de filtres, volontairement distinctes :

    - les filtres **de structure** — chambre, zone — retirent des cellules du
      plan : ils répondent à « montre-moi cette chambre » ;
    - les filtres **de contenu** — client propriétaire, catégorie d'article —
      gardent toutes les cellules et signalent celles qui portent la
      marchandise cherchée : masquer les autres ferait disparaître le plan de
      l'entrepôt, alors que l'opérateur a justement besoin de le lire en
      entier pour se repérer.
    """

    _name = "wms.warehouse.map"
    _description = "Warehouse Map Data Service"

    @api.model
    def get_map_data(
        self,
        warehouse_id=None,
        owner_id=None,
        chamber_id=None,
        zone_id=None,
        product_category_id=None,
        level=None,
    ):
        """Return structured map data for the OWL warehouse map component.

        :param warehouse_id: optional int, filter to a single warehouse
        :param owner_id: optional int (res.partner id), filter visible quants by owner
        :param chamber_id: optional int (wms.chamber id), structural filter
        :param zone_id: optional int (stock.location id of a zone), structural filter
        :param product_category_id: optional int (product.category id), content filter
        :param level: optional str (stock.location level, e.g. "10"), structural
            filter: only the positions of that level are drawn, so every tile
            percentage is computed on them alone
        :returns: dict with keys:
            - locations: list of location dicts
            - tiles: one dict per corridor × rack cell, aggregating its
              positions, with one tile per position laid out levels × depth
            - meta: grid dimensions for CSS grid layout
        """
        Location = self.env["stock.location"]
        Quant = self.env["stock.quant"]

        locations = Location.search(
            self._wms_location_domain(warehouse_id, chamber_id, zone_id, level)
        )

        # Build quant data: group quants by location (respecting user access)
        quant_domain = [("location_id", "in", locations.ids)]
        if owner_id:
            quant_domain.extend(
                [("owner_id", "=", owner_id), ("quantity", ">", 0)]
            )

        quants = Quant.search(quant_domain)
        category_ids = self._wms_category_descendants(product_category_id)
        pallet_refs_by_package = self._wms_pallet_refs_by_package(quants)

        # Index quants by location_id
        quant_by_location = {}
        for quant in quants:
            loc_id = quant.location_id.id
            if loc_id not in quant_by_location:
                quant_by_location[loc_id] = []
            quant_by_location[loc_id].append(quant)

        # Build location data
        result_locations = []
        zone_of = {}
        corridors = set()
        racks = set()

        for loc in locations:
            corridor = loc.corridor or ""
            row = loc.row or ""
            rack = loc.rack or ""
            level = loc.level or ""
            depth = loc.wms_depth_position or 0

            # Skip locations with no meaningful position data
            if not corridor and not rack:
                continue

            if "zone_location_id" in loc._fields and loc.zone_location_id:
                zone_of[loc.id] = loc.zone_location_id
            corridors.add(corridor)
            racks.add(rack)

            loc_quants = quant_by_location.get(loc.id, [])
            # L'état stocké est celui de tous les propriétaires. Une carte
            # filtrée ne doit pas en déduire l'occupation d'un autre client.
            raw_fill = (
                "being_filled" if loc_quants else "empty"
            ) if owner_id else (loc.fill_state if hasattr(loc, "fill_state") else False)
            top_products = self._build_product_summary(loc_quants)
            owner_breakdown = self._build_owner_breakdown(loc_quants)
            age_days, age_state = self._wms_stock_age(loc_quants)

            slots = self._wms_capacity_slots(loc)
            fill_percent = self._compute_fill_percent(
                loc, loc_quants, raw_fill, slots, owner_filtered=bool(owner_id)
            )
            blocked = self._wms_is_blocked(loc)
            bucket = self._wms_fill_bucket(
                fill_percent, raw_fill, blocked, capacity_known=bool(slots)
            )

            result_locations.append(
                {
                    "id": loc.id,
                    "name": loc.name,
                    "display_name": loc.display_name,
                    "corridor": corridor,
                    "row": row,
                    "rack": rack,
                    "level": level,
                    "depth": depth,
                    "fill_state": bucket,
                    "fill_state_label": fill_state_label(self.env, bucket),
                    "fill_percent": fill_percent,
                    "age_days": age_days,
                    "age_state": age_state,
                    "blocked": blocked,
                    "blocked_reason": self._wms_blocked_reason(loc),
                    "top_products": top_products,
                    "owner_breakdown": owner_breakdown,
                    "pallet_refs": self._build_pallet_refs(
                        loc_quants, pallet_refs_by_package
                    ),
                    "has_category_stock": self._wms_has_category_stock(
                        loc_quants, category_ids
                    ),
                    "quant_count": len(loc_quants),
                }
            )

        # Compute grid meta: sorted unique corridors and racks as axes
        sorted_corridors = sorted(corridors)
        sorted_racks = sorted(racks)

        meta = {
            "corridors": sorted_corridors,
            "racks": sorted_racks,
            "total": len(result_locations),
            "zone_fill": self._wms_zone_fill(result_locations, zone_of),
            "age_legend": self._wms_age_legend(),
        }
        if not result_locations:
            # Deux causes très différentes derrière une grille vide, et
            # l'opérateur ne doit pas les confondre : rien n'est configuré
            # dans CET entrepôt (aucun emplacement positionné, warehouse_id
            # excepté), ou le filtre en cours ne retient simplement aucune
            # cellule (une chambre/zone existante mais vide au regard de ce
            # filtre, ou un filtre de contenu). warehouse_id reste appliqué
            # ici : "not_configured" pour l'entrepôt B ne doit pas devenir
            # "no_match" au seul motif que l'entrepôt A, lui, est configuré.
            meta["empty_reason"] = (
                "not_configured"
                if not self._wms_has_any_configured_location(warehouse_id)
                else "no_match"
            )

        return {
            "locations": result_locations,
            "tiles": self._wms_build_tiles(result_locations),
            "meta": meta,
        }

    # ------------------------------------------------------------------
    # Cases du plan
    # ------------------------------------------------------------------

    @api.model
    def _wms_age_thresholds(self):
        """Jours à partir desquels le stock est « vieillissant », puis « ancien ».

        Valeurs neutres : un client les redéfinit dans son propre dépôt.
        """
        return (30, 90)

    @api.model
    def _wms_stock_age(self, quants):
        """``(jours, état)`` du stock le plus ancien d'une position.

        Une position sans stock daté n'a pas d'âge : ``(None, "none")``.
        """
        dates = [quant.in_date for quant in quants if quant.quantity > 0 and quant.in_date]
        if not dates:
            return None, "none"
        days = max((fields.Datetime.now() - min(dates)).days, 0)
        aging, old = self._wms_age_thresholds()
        if days >= old:
            return days, "old"
        if days >= aging:
            return days, "aging"
        return days, "fresh"

    @api.model
    def _wms_age_legend(self):
        """Légende de la couleur par âge, seuils compris."""
        aging, old = self._wms_age_thresholds()
        labels = {
            "fresh": self.env._("Under %(days)s days", days=aging),
            "aging": self.env._(
                "%(low)s to %(high)s days", low=aging, high=old - 1
            ),
            "old": self.env._("%(days)s days or more", days=old),
            "none": self.env._("No stock"),
        }
        return [
            {"state": state, "label": label} for state, label in labels.items()
        ]

    @api.model
    def _wms_fill_bar(self, entries):
        """Taux moyen d'un groupe de positions, comme celui d'une case.

        Une position bloquée n'est pas une place libre : elle ne fait pas
        baisser le taux. La couleur suit la règle des cases : pleine
        seulement si toute position disponible l'est. Un groupe entièrement
        bloqué ou dont aucune position disponible n'est connue n'a pas de
        taux, et ne s'annonce jamais « vide ».
        """
        available = [e for e in entries if e["fill_state"] != "blocked"]
        bucket = self._wms_tile_fill_bucket([e["fill_state"] for e in entries])
        if all(e["fill_state"] == "unknown" for e in available):
            percent = None
        else:
            percent = int(
                round(sum(e["fill_percent"] for e in available) / len(available))
            )
        return {
            "fill_percent": percent,
            "fill_state": bucket,
            "fill_state_label": fill_state_label(self.env, bucket),
            "position_count": len(entries),
        }

    @api.model
    def _wms_zone_fill(self, locations, zone_of):
        """Barres de remplissage : une par zone et une pour toutes les zones.

        Calculées sur les positions que les filtres en cours ont gardées.
        Une position sans zone n'entre dans aucune barre, « toutes » comprise ;
        ``all`` vaut ``None`` quand aucune position gardée n'a de zone.
        """
        by_zone = {}
        in_a_zone = []
        for entry in locations:
            zone = zone_of.get(entry["id"])
            if zone:
                by_zone.setdefault(zone, []).append(entry)
                in_a_zone.append(entry)
        zones = [
            {
                "id": zone.id,
                "name": zone.display_name,
                "short_name": zone.name,
                **self._wms_fill_bar(entries),
            }
            for zone, entries in by_zone.items()
        ]
        return {
            "all": self._wms_fill_bar(in_a_zone) if in_a_zone else None,
            "zones": sorted(zones, key=lambda zone: zone["name"]),
        }

    @api.model
    def _wms_build_tiles(self, locations):
        """Cases du plan : une par couple allée × rayonnage, et une par position.

        Un rayonnage porte plusieurs positions (niveaux, profondeurs). Sa case
        dit l'état du rayonnage entier : n'en montrer que la position la plus
        pleine annonçait « Complet 100 % » sur un rayonnage dont une palette
        occupait une seule des dix positions.

        Chaque position a aussi sa propre case, à la couleur de son seul état,
        rangée dans le bloc de son rayonnage (``positions``) : l'état d'une
        position ne se lisait qu'au clic.
        """
        grouped = {}
        for entry in locations:
            key = "%s__%s" % (entry["corridor"], entry["rack"])
            grouped.setdefault(key, []).append(entry)
        tiles = []
        for key, entries in grouped.items():
            bucket = self._wms_tile_fill_bucket([e["fill_state"] for e in entries])
            # Une position bloquée n'est pas une place libre : elle ne fait
            # pas baisser le taux de la case.
            counted = [e for e in entries if e["fill_state"] != "blocked"] or entries
            corridor, rack = entries[0]["corridor"], entries[0]["rack"]
            tiles.append(
                {
                    "key": key,
                    "corridor": corridor,
                    "rack": rack,
                    "name": "-".join(part for part in (corridor, rack) if part),
                    "location_ids": [e["id"] for e in entries],
                    "position_count": len(entries),
                    "full_count": sum(1 for e in entries if e["fill_state"] == "full"),
                    "fill_percent": int(
                        round(sum(e["fill_percent"] for e in counted) / len(counted))
                    ),
                    "fill_state": bucket,
                    "fill_state_label": fill_state_label(self.env, bucket),
                    "age_state": max(
                        (e["age_state"] for e in entries), key=AGE_STATES.index
                    ),
                    **self._wms_rack_layout(entries),
                }
            )
        return tiles

    @api.model
    def _wms_rack_layout(self, entries):
        """Cases des positions d'un rayonnage, rangées en bloc niveaux × profondeurs.

        Chaque case porte l'indice de son niveau et celui de sa profondeur,
        comptés à partir de zéro : le composant en fait une colonne et une
        ligne du bloc.
        """
        levels = sorted({entry["level"] for entry in entries}, key=_natural_key)
        level_index = {level: index for index, level in enumerate(levels)}
        slots = self._wms_depth_slots(entries)
        return {
            "levels": levels,
            "depth_count": max(slots.values()),
            "positions": [
                {
                    "location_id": entry["id"],
                    "level_index": level_index[entry["level"]],
                    "depth_index": slots[entry["id"]] - 1,
                    "fill_state": entry["fill_state"],
                    "age_state": entry["age_state"],
                }
                for entry in entries
            ],
        }

    @api.model
    def _wms_depth_slots(self, entries):
        """Ligne de chaque position dans le bloc de son rayonnage, à partir de 1.

        La ligne est la profondeur : P01, côté allée, en tête, et une position
        absente laisse sa ligne vide plutôt que de faire remonter les
        suivantes. Une position dont la profondeur ne la distingue pas dans
        son niveau (non renseignée, ou déjà prise par une autre) ne déplace
        aucune autre : elle prend une ligne après la plus profonde du
        rayonnage, niveau par niveau, dans l'ordre de sa profondeur puis de
        son nom. Aucune ne recouvre une autre.
        """
        slots = {}
        taken = set()
        loose = []
        for entry in sorted(
            entries, key=lambda e: (_natural_key(e["name"]), e["id"])
        ):
            coordinate = (entry["level"], entry["depth"])
            if entry["depth"] > 0 and coordinate not in taken:
                taken.add(coordinate)
                slots[entry["id"]] = entry["depth"]
            else:
                loose.append(entry)
        deepest = max(slots.values(), default=0)
        rank_by_level = {}
        for entry in sorted(
            loose, key=lambda e: (e["depth"], _natural_key(e["name"]), e["id"])
        ):
            rank = rank_by_level.get(entry["level"], 0) + 1
            rank_by_level[entry["level"]] = rank
            slots[entry["id"]] = deepest + rank
        return slots

    @api.model
    def _wms_tile_fill_bucket(self, states):
        """Couleur d'une case qui regroupe plusieurs positions.

        Une case n'est pleine que si toutes ses positions disponibles le sont :
        une seule place libre suffit à y envoyer une palette. Elle est
        partielle quand elle porte du stock et qu'une place y est connue
        libre. Les positions bloquées ne comptent pas ; une case entièrement
        bloquée reste grise. Tout autre mélange (une position inconnue avec
        des positions seulement vides, ou seulement pleines) reste inconnu :
        la case ne peut annoncer ni une place libre ni un rayonnage complet
        que personne n'a vérifiés.
        """
        available = {state for state in states if state != "blocked"}
        if not available:
            return "blocked"
        if len(available) == 1:
            return next(iter(available))
        has_stock = available & {"full", "partial"}
        has_room = available & {"empty", "partial"}
        if has_stock and has_room:
            return "partial"
        return "unknown"

    # ------------------------------------------------------------------
    # Filtres
    # ------------------------------------------------------------------

    @api.model
    def _wms_location_domain(
        self, warehouse_id=None, chamber_id=None, zone_id=None, level=None
    ):
        """Domaine des emplacements portés par le plan, filtres de structure inclus."""
        Location = self.env["stock.location"]
        domain = [
            ("usage", "=", "internal"),
            ("active", "=", True),
            "|",
            ("corridor", "!=", False),
            ("rack", "!=", False),
        ]
        if warehouse_id:
            # Filter by warehouse view location
            wh_location = (
                self.env["stock.warehouse"]
                .browse(warehouse_id)
                .lot_stock_id.location_id
            )
            domain.append(("id", "child_of", wh_location.id))
        if chamber_id and "wms_chamber_id" in Location._fields:
            domain.append(("wms_chamber_id", "=", chamber_id))
        if zone_id and "zone_location_id" in Location._fields:
            domain.append(("zone_location_id", "=", zone_id))
        if level:
            domain.append(("level", "=", level))
        return domain

    @api.model
    def _wms_has_any_configured_location(self, warehouse_id=None):
        """Existe-t-il un seul emplacement positionné dans cet entrepôt ?

        Sert uniquement à distinguer, quand la grille filtrée est vide,
        « rien n'est configuré dans l'entrepôt demandé » de « aucune
        cellule ne correspond au filtre en cours » : la question porte sur
        l'entrepôt entier (warehouse_id excepté), sans les filtres de
        structure plus fins (chambre, zone) ni de contenu (propriétaire,
        catégorie) que l'appelant a pu demander en plus. warehouse_id doit
        rester appliqué : un entrepôt B vide ne doit pas être déclaré
        "no_match" simplement parce qu'un entrepôt A, ailleurs, est
        configuré.
        """
        return bool(
            self.env["stock.location"].search_count(
                self._wms_location_domain(warehouse_id)
            )
        )

    @api.model
    def get_map_filters(self, warehouse_id=None):
        """Valeurs proposées par les filtres du plan.

        Les listes sont construites depuis les emplacements réellement portés
        par le plan : proposer une chambre absente du plan enverrait
        l'opérateur sur une grille vide sans lui dire pourquoi.
        """
        Location = self.env["stock.location"]
        locations = Location.search(self._wms_location_domain(warehouse_id))

        chambers = []
        if "wms_chamber_id" in Location._fields:
            chambers = [
                {"id": chamber.id, "display_name": chamber.display_name}
                for chamber in locations.mapped("wms_chamber_id")
            ]
        zones = []
        if "zone_location_id" in Location._fields:
            zones = [
                {"id": zone.id, "display_name": zone.display_name}
                for zone in locations.mapped("zone_location_id")
            ]
        categories = [
            {"id": categ.id, "display_name": categ.display_name}
            for categ in self.env["stock.quant"]
            .search([("location_id", "in", locations.ids)])
            .mapped("product_id.categ_id")
        ]
        levels = sorted({loc.level for loc in locations if loc.level}, key=_natural_key)
        return {
            "levels": levels,
            "chambers": self._wms_sorted_by_name(chambers),
            "zones": self._wms_sorted_by_name(zones),
            "product_categories": self._wms_sorted_by_name(categories),
            "owners": self.get_stock_owners(warehouse_id=warehouse_id),
        }

    @api.model
    def _wms_sorted_by_name(self, entries):
        """Listes déroulantes triées comme elles se lisent."""
        return sorted(entries, key=lambda entry: entry["display_name"])

    @api.model
    def _wms_category_descendants(self, product_category_id):
        """Identifiants de la catégorie demandée et de toutes ses filles.

        Filtrer sur la seule catégorie choisie masquerait le stock rangé dans
        ses sous-catégories, que l'opérateur considère pourtant comme en
        faisant partie.
        """
        if not product_category_id:
            return set()
        return set(
            self.env["product.category"]
            .search([("id", "child_of", product_category_id)])
            .ids
        )

    @api.model
    def _wms_has_category_stock(self, quants, category_ids):
        """L'emplacement porte-t-il de la marchandise de cette catégorie ?

        Sans filtre actif, la réponse est vraie : aucune cellule ne doit être
        estompée tant que l'opérateur n'a rien demandé.
        """
        if not category_ids:
            return True
        return any(quant.product_id.categ_id.id in category_ids for quant in quants)

    # ------------------------------------------------------------------
    # État de l'emplacement
    # ------------------------------------------------------------------

    @api.model
    def _wms_is_blocked(self, location):
        """Emplacement bloqué ou en quarantaine (couleur grise).

        Deux situations, portées par deux modules distincts et lues ici sans
        en faire des dépendances : un emplacement mis hors service (motif
        d'inactivité) et une zone relais de quarantaine.
        """
        reason = location.wms_inactive_reason if (
            "wms_inactive_reason" in location._fields
        ) else False
        if reason:
            return True
        if "wms_relay_kind" in location._fields:
            return location.wms_relay_kind == "quarantaine"
        return False

    @api.model
    def _wms_blocked_reason(self, location):
        """Motif affiché derrière la couleur grise, jamais un gris muet."""
        if "wms_inactive_reason" in location._fields and location.wms_inactive_reason:
            selection = location._fields["wms_inactive_reason"].selection
            if isinstance(selection, (list, tuple)):
                return dict(selection).get(location.wms_inactive_reason, "")
            return location.wms_inactive_reason
        if (
            "wms_relay_kind" in location._fields
            and location.wms_relay_kind == "quarantaine"
        ):
            return self.env._("Quarantine")
        return ""

    @api.model
    def _wms_fill_bucket(
        self, fill_percent, raw_fill_state, blocked, capacity_known=False
    ):
        """Couleur de la cellule, dérivée du taux d'occupation.

        Le gris l'emporte : un emplacement bloqué ne doit pas s'afficher vert
        parce qu'il est vide — il n'est pas disponible pour autant.

        Un emplacement dont ni le plafond ni l'état de remplissage ne sont
        connus reste « inconnu » : l'afficher vert reviendrait à annoncer une
        place libre que personne n'a vérifiée.
        """
        if blocked:
            return "blocked"
        if not capacity_known and not raw_fill_state:
            return "unknown"
        if fill_percent <= 0:
            return "empty"
        if fill_percent < FULL_THRESHOLD_PERCENT:
            return "partial"
        return "full"

    @api.model
    def _wms_capacity_slots(self, location):
        """Nombre de places palette déclarées sur l'emplacement, ou ``None``.

        Le plafond vient de la catégorie de stockage native. Quand plusieurs
        types de colis y sont déclarés, le plus grand plafond est retenu : il
        représente le nombre de places physiques du rayonnage, la restriction
        de format étant, elle, l'affaire du moteur de proposition.
        """
        capacities = location.storage_category_id.capacity_ids
        if not capacities:
            return None
        return max(capacities.mapped("quantity") or [0]) or None

    def _compute_fill_percent(
        self, location, quants, raw_fill_state, slots=None, owner_filtered=False
    ):
        """Taux d'occupation réel de l'emplacement, en pourcentage.

        Mesuré en places palette dès qu'un plafond est configuré — c'est la
        seule lecture qui autorise le seuil de 80 %. Sans plafond,
        aucun pourcentage ne peut être calculé sans l'inventer : on retombe
        sur l'état de remplissage, qui ne connaît que vide, en cours et plein.

        Le décompte en places ne vaut que pour de la marchandise rangée en
        colis. Du stock présent hors colis donnerait zéro place occupée, donc
        une cellule verte sur un emplacement qui porte pourtant de la
        marchandise : dans ce cas le plafond est écarté au profit de l'état
        de remplissage.

        Seuls les colis qui portent encore de la marchandise occupent une
        place : une sortie laisse derrière elle un quant à zéro sur le colis,
        que le planificateur d'Odoo ne balaie que plus tard.
        """
        slots = self._wms_capacity_slots(location) if slots is None else slots
        if owner_filtered:
            if not quants:
                return 0
            if slots:
                used = len(
                    {
                        quant.package_id.id
                        for quant in quants
                        if quant.package_id
                        and quant.uom_id.compare(quant.quantity, 0) > 0
                    }
                )
                if used:
                    return min(100, int(round(100.0 * used / slots)))
            # Sans colis ou capacité, aucun taux réel n'est connu : seul le
            # stock positif du propriétaire permet l'état partiel.
            return 50
        if slots:
            used = len(
                location.quant_ids.filtered(
                    lambda quant: quant.uom_id.compare(quant.quantity, 0) > 0
                ).package_id
            )
            if used or not quants:
                return min(100, int(round(100.0 * used / slots)))
        if raw_fill_state == "empty":
            return 0
        elif raw_fill_state == "filled":
            return 100
        elif raw_fill_state in ("being_filled", "being_emptied"):
            return 50
        # Fallback: if quants exist, say 50; otherwise 0
        return 50 if quants else 0

    # ------------------------------------------------------------------
    # Contenu de l'emplacement
    # ------------------------------------------------------------------

    def _build_product_summary(self, quants, limit=5):
        """Return top products by qty from a list of quants.

        Chaque ligne porte aussi la DLC la plus proche et la date d'entrée la
        plus ancienne : le métier les exige sur la fiche détaillée, et ce sont
        elles qui disent à l'opérateur ce qui doit sortir en premier.

        Les dates et la quantité partent déjà écrites au format de la langue
        de l'utilisateur (`qty` reste un nombre, pour les filtres du plan) :
        le composant les affiche telles quelles.
        """
        product_qty = {}
        for quant in quants:
            pid = quant.product_id.id
            pname = quant.product_id.display_name
            if pid not in product_qty:
                product_qty[pid] = {
                    "id": pid,
                    "name": pname,
                    "qty": 0.0,
                    "expiry": False,
                    "in_date": False,
                }
            row = product_qty[pid]
            row["qty"] += quant.quantity
            # Comparées brutes : une date déjà formatée ne se trie plus.
            row["expiry"] = self._wms_min_date(
                row["expiry"], self._wms_expiry_value(quant)
            )
            row["in_date"] = self._wms_min_date(row["in_date"], quant.in_date)

        sorted_products = sorted(
            product_qty.values(), key=lambda p: p["qty"], reverse=True
        )[:limit]
        for row in sorted_products:
            row["qty_display"] = self._wms_format_qty(row["qty"])
            row["expiry"] = self._wms_format_date(row["expiry"])
            row["in_date"] = self._wms_format_date(row["in_date"])
        return sorted_products

    @api.model
    def _wms_min_date(self, current, candidate):
        """La plus ancienne des deux dates, chacune pouvant être absente."""
        if not candidate:
            return current
        if not current:
            return candidate
        return min(current, candidate)

    @api.model
    def _wms_format_date(self, value):
        """Une date ou une date-heure au format de la langue de l'utilisateur.

        Une date-heure est d'abord ramenée au fuseau de l'utilisateur
        (`format_date`), sans quoi une entrée de 23 h passait au lendemain.
        """
        return format_date(self.env, value) if value else ""

    @api.model
    def _wms_format_qty(self, quantity):
        """Une quantité au format de la langue, à la précision des unités."""
        return formatLang(self.env, quantity, dp="Product Unit")

    @api.model
    def _wms_expiry_value(self, quant):
        """DLC du lot, quand le suivi des dates de péremption est installé."""
        lot = quant.lot_id
        if not lot or "expiration_date" not in lot._fields:
            return False
        return lot.expiration_date or False

    @api.model
    def _wms_expiry(self, quant):
        """DLC du lot, telle qu'elle s'affiche."""
        return self._wms_format_date(self._wms_expiry_value(quant))

    @api.model
    def _wms_entry_date(self, quant):
        """Date d'entrée du stock dans l'emplacement (champ natif), affichée."""
        return self._wms_format_date(quant.in_date)

    @api.model
    def _wms_pallet_refs_by_package(self, quants):
        """Noms et codes-barres de palette, indexés par colis.

        Une seule recherche pour tout le plan : interroger le référentiel
        emplacement par emplacement multiplierait les requêtes par le nombre
        de cellules affichées.
        """
        if "wms.pallet" not in self.env:
            return {}
        package_ids = [quant.package_id.id for quant in quants if quant.package_id]
        if not package_ids:
            return {}
        refs = {}
        for pallet in self.env["wms.pallet"].search(
            [("package_id", "in", package_ids)]
        ):
            refs[pallet.package_id.id] = [
                value for value in (pallet.name, pallet.barcode) if value
            ]
        return refs

    @api.model
    def _build_pallet_refs(self, quants, refs_by_package=None):
        """Identifiants de palette présents, tels qu'ils sont scannés.

        Le métier veut qu'une recherche accepte « référence produit ou ID
        palette ». L'identifiant scanné est celui du colis — celui que porte
        l'étiquette collée sur la palette ; le nom et le code-barres de la
        fiche palette s'y ajoutent quand le référentiel est installé, car
        c'est ce que l'opérateur lit à l'écran.
        """
        refs_by_package = refs_by_package or {}
        refs = []
        for quant in quants:
            package = quant.package_id
            if not package:
                continue
            for value in [package.name] + refs_by_package.get(package.id, []):
                if value and value not in refs:
                    refs.append(value)
        return refs

    def _build_owner_breakdown(self, quants):
        """Return per-owner quantity breakdown from a list of quants."""
        owner_qty = {}
        for quant in quants:
            if not quant.owner_id:
                continue
            oid = quant.owner_id.id
            oname = quant.owner_id.display_name
            if oid not in owner_qty:
                owner_qty[oid] = {"id": oid, "name": oname, "qty": 0.0}
            owner_qty[oid]["qty"] += quant.quantity

        owners = sorted(owner_qty.values(), key=lambda o: o["qty"], reverse=True)
        for owner in owners:
            owner["qty_display"] = self._wms_format_qty(owner["qty"])
        return owners

    # ------------------------------------------------------------------
    # Fiche de localisation imprimable
    # ------------------------------------------------------------------

    @api.model
    def action_print_location_sheet(self, location_id):
        """Action d'impression de la fiche de localisation d'un emplacement.

        Le métier demande un « export PDF de la fiche de localisation » : le
        plan montre où se trouve la marchandise, la fiche en donne la preuve
        écrite — emplacement, article, lot, DLC, propriétaire, quantité et
        date d'entrée.
        """
        location = self.env["stock.location"].browse(location_id)
        location.check_access("read")
        # `config=False` : l'impression part directement. Avec la valeur par
        # défaut, Odoo intercale l'assistant de mise en page de l'entreprise
        # tant qu'elle n'a pas été configurée — un détour incompréhensible
        # pour un cariste qui vient de cliquer sur une cellule du plan.
        return self.env.ref(
            "wms_warehouse_2d.action_report_wms_location_sheet"
        ).report_action(location, config=False)

    @api.model
    def get_location_sheet_data(self, location_id):
        """Contenu imprimé de la fiche de localisation, ligne par ligne."""
        location = self.env["stock.location"].browse(location_id)
        location.check_access("read")
        quants = self.env["stock.quant"].search([("location_id", "=", location.id)])
        lines = []
        for quant in quants:
            lines.append(
                {
                    "product": quant.product_id.display_name,
                    "lot": quant.lot_id.name or "",
                    "expiry": self._wms_expiry(quant),
                    "owner": quant.owner_id.display_name or "",
                    "package": quant.package_id.name or "",
                    "quantity": quant.quantity,
                    "uom": quant.uom_id.display_name or "",
                    "in_date": self._wms_entry_date(quant),
                }
            )
        return sorted(lines, key=lambda line: (line["product"], line["lot"]))

    @api.model
    def get_stock_owners(self, warehouse_id=None):
        """Return distinct owners that hold stock in internal locations.

        Mirrors the same warehouse scoping used by get_map_data so the
        dropdown only lists owners visible on the current map.

        :param warehouse_id: optional int — when given, scope to the
            warehouse's internal locations (same logic as get_map_data).
        :returns: list of {id, display_name} dicts sorted by display_name.
        """
        Quant = self.env["stock.quant"]

        locations = self.env["stock.location"].search(
            self._wms_location_domain(warehouse_id)
        )

        # Distinct owners with at least one quant in those locations
        quants = Quant.search(
            [
                ("location_id", "in", locations.ids),
                ("owner_id", "!=", False),
                ("quantity", ">", 0),
            ]
        )

        seen = {}
        for quant in quants:
            owner = quant.owner_id
            if owner.id not in seen:
                seen[owner.id] = owner.display_name

        return sorted(
            [{"id": oid, "display_name": name} for oid, name in seen.items()],
            key=lambda o: o["display_name"],
        )
