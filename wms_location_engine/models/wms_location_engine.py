# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, api, models

from .wms_location_neighbourhood import WmsNeighbourhood


class WmsLocationEngine(models.AbstractModel):
    """Moteur de proposition d'emplacement — socle et cinq critères durs.

    Architecture à deux étages, imposée par la règle : « Le système ne doit pas
    proposer une chambre incompatible ». Un score pondéré, même très
    défavorable sur un critère, laisserait théoriquement remonter un
    emplacement sanitairement interdit (approche A écartée en recherche) ; un
    filtre l'exclut par construction (INV-041). Les cinq critères qui
    rendent un emplacement *impossible* — sanitaire (1), température (2),
    dimension (7), capacité (8), réservation contractuelle (13) — sont
    donc des domaines SQL appliqués via
    ``search()``, jamais un ``.filtered()`` Python sur le recordset complet
    des emplacements (risque de performance identifié en recherche : plusieurs
    centaines d'emplacements par proposition).

    Le classement des survivants (``_rank_candidates``) est le point
    d'extension unique que TASK-060 remplira avec les huit critères de
    préférence ; il ne doit jamais réintroduire un candidat déjà exclu par un
    filtre dur.

    Le moteur ne bloque jamais un mouvement (INV-042) : il ne lève pas
    d'exception et ne fait qu'une suggestion, ignorée d'un geste.

    Critère 8 (capacité) — deux étages :
      1. Filtre SQL (``_wms_capacity_domain``) : ``allow_new_product`` +
         ``fill_state`` — ce qui est exprimable en domaine SQL natif.
      2. Post-filtre borné (``_check_can_be_used``) : poids, capacité par
         type de colis, capacité par produit, ``allow_new_product='same'`` —
         ce qui nécessite un appel Python sur un nombre borné de candidats.

    La fenêtre de récupération est bornée (``_WMS_CANDIDATE_WINDOW × limit``)
    pour que la boucle Python ne dépende pas de la taille de l'entrepôt
    (TASK-059) ; une fenêtre suivante n'est lue que si le post-filtre laisse
    moins de ``limit`` survivants.

    Domain glossary: this class is the Location proposal engine ; its hard
    filters enforce the Compatibility matrix declared on ``wms.zone.category``
    (``wms_zone_constraint``; ``wms_onssa_ma``, when installed, adds the ONSSA
    rules to it). The engine does not depend on ``wms_onssa_ma``.
    """

    _name = "wms.location.engine"
    _description = "Moteur de proposition d'emplacement"

    # Fenêtre de récupération : on récupère au maximum _WMS_CANDIDATE_WINDOW
    # fois la limite demandée, puis on post-filtre par _check_can_be_used.
    # Cela garantit que la boucle Python est bornée et ne dépend pas de la
    # taille de l'entrepôt.
    _WMS_CANDIDATE_WINDOW = 4

    # Survivants que le classement départage au moins, quel que soit le nombre
    # de propositions demandées. Sans ce plancher, la fenêtre suivait la
    # limite : le formulaire de palette et l'écran de scan (une proposition),
    # la fiche de contrôle (trois) et le motif de ``explain`` classaient chacun
    # un autre lot d'alvéoles, et ne proposaient pas la même première.
    _WMS_RANKING_POOL = 5

    # --- Ranking criteria configuration (TASK-060) --------------------
    # Master switch: when False, _rank_candidates returns candidates
    # unchanged (trivial passthrough, pre-TASK-060 behaviour).
    _RANKING_ENABLED = True

    # Per-criterion on/off switches.  Disabling a criterion sets its
    # sort-key contribution to 0 (neutral) for all candidates, which
    # effectively skips it without changing the architecture.
    _RANKING_CRITERIA_ENABLED = {
        "c0_owner_reservation": True,
        "c3_client_proximity": True,
        "c4_confusion_penalty": True,
        "c5_article_grouping": True,
        "c6_fefo": True,
        "c9_rack_continuity": True,
        "c10_depth": True,
        "c11_abc_load": True,
        "c12_no_fragmentation": True,
    }

    # Human-readable labels for each criterion (used in explanations).
    _RANKING_CRITERIA_LABELS = {
        "c0_owner_reservation": "zone réservée au client",
        "c3_client_proximity": "proximité client",
        "c4_confusion_penalty": "éloignement inter-clients",
        "c5_article_grouping": "regroupement article",
        "c6_fefo": "traçabilité DLC",
        "c9_rack_continuity": "continuité de rayon",
        "c10_depth": "profondeur",
        "c11_abc_load": "charge opérationnelle",
        "c12_no_fragmentation": "optimisation future",
    }

    # ------------------------------------------------------------------
    # API publique
    # ------------------------------------------------------------------

    @api.model
    def suggest_locations(self, pallet, limit=5):
        """Retourne jusqu'à ``limit`` emplacements candidats, dans l'ordre.

        Sans palette, retourne un recordset vide sans lever (INV-042) : un
        appel malformé ne doit jamais faire planter la réception.

        Le post-filtre ``_check_can_be_used`` s'applique sur une fenêtre
        bornée de candidats (``limit × _WMS_CANDIDATE_WINDOW``) pour que la
        boucle Python ne dépende pas du nombre total d'emplacements de
        l'entrepôt ; tant qu'il reste moins de ``limit`` survivants, la
        fenêtre suivante est examinée.
        """
        if not pallet:
            return self.env["stock.location"]

        # F3: Si aucune catégorie sanitaire n'est résoluble, refuser de
        # suggérer plutôt que de proposer à l'aveugle (INV-041).
        if not self._wms_resolve_sanitary_category(pallet):
            return self.env["stock.location"]

        filtered = self._wms_compute_candidates(
            pallet, max(limit, self._WMS_RANKING_POOL)
        )
        return self._rank_candidates(filtered, pallet)[:limit]

    @api.model
    def explain(self, pallet, location):
        """Raison d'éligibilité ou de rejet d'un emplacement.

        Sans ``location`` (recordset vide ou falsy), retourne le message
        nommant le critère bloquant quand aucun candidat ne subsiste
        (INV-044) — jamais un silence.

        F7.a: Sans ``pallet`` (recordset vide ou falsy), retourne un message
        d'erreur au lieu de lever un AttributeError.
        """
        if not pallet:
            return _("Aucune palette fournie au moteur de proposition.")
        if not location:
            return self._wms_no_candidate_message(pallet)
        reasons = self._wms_rejection_reasons(pallet, location)
        if reasons:
            return _("Emplacement rejeté : %s.", "; ".join(reasons))
        # TASK-060: enriched explanation for eligible locations (INV-050).
        return self._wms_eligible_explanation(pallet, location)

    @api.model
    def suggest_location_with_reason(self, pallet, limit=1):
        """Les ``limit`` premières propositions, dans l'ordre de
        ``suggest_locations``, et le motif de la première, en un seul calcul.

        Le motif est celui que ``explain`` donnerait pour la première, sans
        second parcours de l'entrepôt (test de charge du 28 octobre 2026) ;
        ``explain`` reste le motif d'un emplacement quelconque. L'écran de
        scan en demande trois (CDC v3 §4.2) ; sans ``limit``, une seule.
        """
        locations = self.suggest_locations(pallet, limit=limit)
        first = locations[:1]
        if not pallet:
            return locations, self.explain(pallet, first)
        if not locations:
            return locations, self._wms_no_candidate_message(pallet, searched=True)
        if not self._RANKING_ENABLED:
            return locations, _("Emplacement compatible.")
        # Classée première, elle a passé les filtres : aucun motif de rejet.
        return locations, self._wms_top_explanation(first, pallet, first)

    @api.model
    def wms_capacity_hint(self, pallet, location):
        """Indication de capacité restante, en clair, pour l'opérateur.

        La règle demande d'afficher les trois meilleurs
        emplacements « avec indication de capacité ». L'indication est donnée
        dans l'unité que l'opérateur manipule — des places palette — dès que
        la catégorie de stockage plafonne le type de colis de la palette. Sans
        plafond configuré, aucun nombre ne peut être annoncé sans l'inventer :
        l'état de remplissage est alors rapporté tel quel, ce qui reste une
        information de capacité honnête.

        Ne lève jamais (INV-042) : une indication absente ne doit pas empêcher
        une proposition d'emplacement de s'afficher.
        """
        if not location:
            return ""
        free = self._wms_free_slots(pallet, location)
        if free is not None:
            if free <= 0:
                return _("complet")
            if free == 1:
                return _("1 place libre")
            return _("%s places libres", free)
        return self._wms_fill_state_hint(location)

    @api.model
    def wms_capacity_warning(
        self, location, product, quantity, package=None, pallet=None, exclude_ids=()
    ):
        """Avertissement d'un choix de destination au-delà de sa capacité.

        Décision du 11 octobre 2026 : dépasser la capacité d'un emplacement
        avertit et reste possible. Les règles sont celles du post-filtre du
        moteur — ``_check_can_be_used`` (règle « nouveau produit », poids,
        quantité, nombre de colis) et le format de palette accepté par la
        catégorie de stockage. Renvoie le
        dictionnaire ``warning`` d'un onchange, ou ``False``.
        """
        if not (location and product):
            return False
        reasons = []
        # Format de palette : la règle du filtre (``_wms_category_refuses_format``).
        if pallet:
            dimension_reason = self._wms_dimension_rejection_reason(pallet, location)
            if dimension_reason:
                reasons.append(dimension_reason)
        # Les places par format se comptent par ``_wms_free_slots``, comme
        # dans le post-filtre du moteur : ``_check_can_be_used`` ne reçoit
        # donc aucun compte de colis (zéro), seulement la quantité de produit
        # quand aucun colis typé n'est rangé.
        location_qty = 0
        if not (package and package.package_type_id):
            location_qty = sum(
                location.quant_ids.filtered(
                    lambda q: q.product_id == product and q.quantity > 0
                ).mapped("quantity")
            )
        located = location.with_context(exclude_sml_ids=set(exclude_ids))
        engine = self.with_context(exclude_sml_ids=set(exclude_ids))
        free = engine._wms_free_slots(pallet, location, package=package)
        blocked = (free is not None and free <= 0) or not located._check_can_be_used(
            product, quantity=quantity, package=package, location_qty=location_qty
        )
        reason = blocked and self._wms_product_rule_reason(location, product)
        # « Vide seulement » : une autre palette en route occupe déjà la
        # position, ce que ``_check_can_be_used`` ne voit pas.
        own_packages = (package or self.env["stock.package"]) | (
            pallet.package_id if pallet else self.env["stock.package"]
        )
        if not reason and engine._wms_empty_location_awaited(
            location, own_packages, pallet=pallet
        ):
            reason = self._wms_awaited_reason()
        if blocked or reason:
            reasons.append(
                reason or _("weight, quantity or package capacity exceeded")
            )
        if not reasons:
            return False
        return {
            "title": _("Destination location warning"),
            "message": _(
                "%(location)s cannot hold %(item)s: %(reasons)s. "
                "The move remains possible.",
                location=location.display_name,
                item=(pallet or product).display_name,
                reasons="; ".join(reasons),
            ),
        }

    @api.model
    def _wms_product_rule_reason(self, location, product):
        """Raison du refus quand la règle « nouveau produit » de la catégorie joue.

        Reprend les seules conditions ``allow_new_product`` de
        ``stock.location._check_can_be_used``, appelé avant : celui-ci rend
        ``False`` sans distinguer cette règle d'un dépassement de capacité.
        Chaîne vide quand la règle n'explique pas le refus.
        """
        rule = location.storage_category_id.allow_new_product
        if rule not in ("empty", "same"):
            return ""
        stocked = location.quant_ids.filtered(
            lambda q: q.product_id.uom_id.compare(q.quantity, 0) > 0
        )
        if rule == "empty":
            if stocked:
                return _("the storage category accepts only an empty location")
            return ""
        if stocked.product_id - product or self.env["stock.move.line"].search_count(
            [
                ("product_id", "!=", product.id),
                ("state", "not in", ("done", "cancel")),
                ("location_dest_id", "=", location.id),
            ],
            limit=1,
        ):
            return _("the storage category accepts only the same product")
        return ""

    @api.model
    def _wms_free_slots(self, pallet, location, package=None):
        """Places restantes quand un plafond par type de colis est configuré.

        Seule mesure d'occupation du moteur : son post-filtre, l'indication
        de capacité et ``wms_capacity_warning`` la lisent tous.

        Retourne ``None`` — et non zéro — quand aucun plafond n'existe : un
        zéro se lirait « complet », ce qui est faux.

        Le format est celui du colis donné s'il est typé, sinon celui de la
        palette. Seuls les colis de ce format se comptent contre sa ligne de
        capacité, comme dans ``_check_can_be_used`` : une palette US présente
        n'occupe pas la place Euro d'une alvéole qui admet les deux. Se
        comptent les colis en stock (quantité positive) et ceux qu'un
        mouvement non fait y amène, comme le rangement natif ; chacun une
        fois, jamais le colis qu'on range lui-même ni les lignes de
        ``exclude_sml_ids`` du contexte.
        """
        own_package = package or (pallet.package_id if pallet else False)
        package_type = (package and package.package_type_id) or (
            pallet.dimension_id.wms_package_type_id if pallet else False
        )
        if not package_type:
            return None
        capacity = location.storage_category_id.capacity_ids.filtered(
            lambda c: c.package_type_id == package_type
        )
        if not capacity:
            return None
        packages = location.quant_ids.filtered(
            lambda quant: quant.quantity > 0
        ).package_id
        packages |= self.env["stock.move.line"].search(
            self._wms_awaited_line_domain(location)
            + [("result_package_id", "!=", False)]
        ).result_package_id
        packages -= own_package or self.env["stock.package"]
        same_type = packages.filtered(
            lambda p: self._wms_package_format(p) == package_type
        )
        return int(capacity[0].quantity) - len(same_type)

    @api.model
    def _wms_package_format(self, package):
        """Format d'un colis : son type, sinon celui de la palette qu'il porte.

        Une palette n'exige pas un colis typé : son format reste celui de sa
        dimension.
        """
        if package.package_type_id:
            return package.package_type_id
        # F6: .sudo() conservé — seul le format sert, pour compter une place
        # occupée ; une palette d'une autre société cachée par sa règle
        # occupe la place tout autant.
        pallet = self.env["wms.pallet"].sudo().search(
            [("package_id", "=", package.id)], limit=1
        )
        return pallet.dimension_id.wms_package_type_id

    @api.model
    def _wms_awaited_line_domain(self, location):
        """Lignes de mouvement encore ouvertes qui amènent un colis ou un
        produit vers ``location``, hors lignes ``exclude_sml_ids`` du contexte
        (celle qu'on saisit)."""
        return [
            ("location_dest_id", "=", location.id),
            ("state", "not in", ("draft", "cancel", "done")),
            ("id", "not in", list(self.env.context.get("exclude_sml_ids", ()))),
        ]

    @api.model
    def _wms_empty_location_awaited(self, location, own_packages=None, pallet=None):
        """Une position « vide seulement » attend-elle une autre palette ?

        ``_check_can_be_used`` n'y voit que le stock en place. Comme une tâche
        de rangement ouverte dans les autres WMS, toute ligne de mouvement
        ouverte vers la position l'occupe : colis typé, colis sans type ou
        aucun colis (palette annoncée par un listing). Seules ne comptent pas
        les lignes qui portent l'un des ``own_packages``, ceux de la palette
        qu'on range elle-même. Une fiche de contrôle de réception encore
        ouverte qui y retient une autre palette l'occupe aussi.
        """
        if location.storage_category_id.allow_new_product != "empty":
            return False
        if self._wms_retained_by_control(location, own_packages, pallet):
            return True
        # F6: .sudo() — une position partagée est occupée aussi par la palette
        # d'une autre société, dont les lignes sont cachées à l'utilisateur.
        # Seule l'existence d'une ligne sert ; rien n'en est rendu.
        lines = (
            self.env["stock.move.line"]
            .sudo()
            .search(self._wms_awaited_line_domain(location))
        )
        if own_packages:
            # Le colis d'arrivée dit quelle palette entre ; le colis source ne
            # compte que si rien n'est reconditionné (palette déballée).
            lines = lines.filtered(
                lambda line: not (line.result_package_id or line.package_id)
                & own_packages
            )
        return bool(lines)

    @api.model
    def _wms_retained_by_control(self, location, own_packages=None, pallet=None):
        """Une fiche de contrôle ouverte retient-elle ``location`` pour une
        autre palette que ``pallet`` ou celle des ``own_packages`` ?

        La fiche vit dans ``wms_reception_control``, dont le moteur ne dépend
        pas : elle n'est lue que si son modèle existe, par sa propre règle
        (``_wms_lines_retaining``).
        """
        if "wms.reception.control.line" not in self.env:
            return False
        # F6: .sudo() — comme les lignes de mouvement : la fiche d'une autre
        # société occupe la position partagée. Seule l'existence sert.
        lines = self.env["wms.reception.control.line"].sudo()._wms_lines_retaining(
            location
        )
        own_packages = own_packages or self.env["stock.package"]
        return bool(
            lines.filtered(
                lambda line: line.pallet_id != pallet
                and not line.pallet_id.package_id & own_packages
            )
        )

    @api.model
    def _wms_awaited_reason(self):
        return _(
            "the storage category accepts only an empty location, "
            "and another pallet is on its way to it"
        )

    @api.model
    def _wms_fill_state_hint(self, location):
        """Repli sur l'état de remplissage, seule capacité connue sans plafond."""
        labels = {
            "empty": _("emplacement vide"),
            "being_filled": _("en cours de remplissage"),
            "being_emptied": _("en cours de vidage"),
            "filled": _("occupé, sans plafond configuré"),
        }
        if "fill_state" not in location._fields:
            return ""
        return labels.get(location.fill_state, "")

    # ------------------------------------------------------------------
    # Étage 2 — classement (huit critères, TASK-060)
    # ------------------------------------------------------------------

    @api.model
    def _rank_candidates(self, candidates, pallet):
        """Classe les survivants des filtres durs par 9 critères (4 paliers).

        Tri lexicographique par paliers — non pondéré.  Chaque palier
        départage successivement les candidats restés à égalité :

        Palier 0 — Contrat : C0 (zone réservée au client)
        Palier 1 — Client : C3 (proximité), C4 (éloignement)
        Palier 2 — Article : C5 (regroupement ABC), C6 (FEFO)
        Palier 3 — Géométrie : C9 (continuité), C10 (profondeur),
                   C11 (charge ABC), C12 (anti-fragmentation)

        INV-046 : ne jamais éliminer un candidat — seuls les filtres durs
        de TASK-059 le peuvent.  INV-049 : tie-break déterministe sur
        l'identifiant d'emplacement.
        """
        if not self._RANKING_ENABLED or len(candidates) <= 1:
            return candidates

        nbhd = WmsNeighbourhood(self.env, candidates, pallet)

        def sort_key(loc):
            return self._wms_sort_key(loc, pallet, nbhd)

        return candidates.sorted(key=sort_key)

    @api.model
    def _wms_sort_key(self, loc, pallet, nbhd):
        """Retourne la clé de comparaison lexicographique pour le tri.

        Plus la valeur du tuple est basse, meilleur est le rang
        (tri ascendant).  Les critères désactivés produisent 0
        (neutre) et n'influencent pas l'ordre.
        """
        data = nbhd.get(loc.id)
        crit = self._RANKING_CRITERIA_ENABLED

        # Tier 0 — Réservation contractuelle
        # Le filtre dur a déjà écarté les zones réservées à un AUTRE client.
        # Ce palier traite le cas symétrique : une zone que le client paie
        # pour lui seul doit se remplir avant les zones mutualisées, sans quoi
        # sa marchandise s'éparpille pendant que sa zone reste vide.
        c0 = 0
        if crit.get("c0_owner_reservation"):
            c0 = 0 if self._wms_is_reserved_for(loc, pallet) else 1

        # Tier 1 — Client
        # C4: confusion penalty — higher = worse → ascending (low first).
        #     Evaluated BEFORE C3 because the confusion
        #     penalty must outweigh same-owner proximity (FLOW-032).
        c4 = (
            data["confusion_count"]
            if crit.get("c4_confusion_penalty")
            else 0
        )
        # C3: same-owner proximity — higher = better → negate
        c3 = (
            -data["same_owner_count"]
            if crit.get("c3_client_proximity")
            else 0
        )

        # Tier 2 — Article & traceability
        # C5: same ABC in zone — higher = better → negate
        c5 = (
            -data["same_abc_count"]
            if crit.get("c5_article_grouping")
            else 0
        )
        # C6: same-product lots (FEFO) — higher = better → negate
        c6 = (
            -data["same_product_count"]
            if crit.get("c6_fefo")
            else 0
        )

        # Tier 3 — Geometry & load
        # C9: rack continuity — higher fill = better → negate
        c9 = (
            -data["zone_fill_count"]
            if crit.get("c9_rack_continuity")
            else 0
        )
        # C10: depth — deeper = better → negate
        c10 = -data["depth"] if crit.get("c10_depth") else 0
        # C11: ABC-adjusted depth (A→shallow, C→deep)
        c11 = (
            data["abc_depth_score"]
            if crit.get("c11_abc_load")
            else 0
        )
        # C12: anti-fragmentation — more filled = better → negate
        c12 = (
            -data["anti_fragmentation"]
            if crit.get("c12_no_fragmentation")
            else 0
        )

        # INV-049: deterministic tie-break on location ID
        return (c0, c4, c3, c5, c6, c9, c10, c11, c12, loc.id)

    @api.model
    def _wms_reservation_of(self, location):
        """Client réservataire opposable à cet emplacement, hérité compris.

        La réservation se pose normalement sur la zone, mais l'écran l'offre
        sur tout emplacement interne : rayonnage, allée, magasin. La lire
        seulement sur l'alvéole et sa zone ferait de toute réservation posée à
        un niveau intermédiaire un geste sans effet — coché, affiché, et
        ignoré. Toute la branche est donc relue, du plus proche au plus
        lointain.
        """
        node = location
        while node:
            if node.wms_reserved_owner_id:
                return node.wms_reserved_owner_id
            node = node.location_id
        return self.env["res.partner"]

    @api.model
    def _wms_is_reserved_for(self, location, pallet):
        """L'emplacement est-il contractuellement réservé au client de la palette ?

        La comparaison se fait sur le partenaire commercial de part et d'autre :
        une zone réservée à la société cliente doit accueillir les palettes
        entrées au nom d'un de ses contacts, sans quoi le filtre dur fermerait
        la zone à son propre client.

        Une palette sans propriétaire ne peut honorer aucune réservation.
        """
        owner = pallet.owner_id
        if not owner:
            return False
        reserved = self._wms_reservation_of(location)
        return (
            bool(reserved)
            and reserved.commercial_partner_id == owner.commercial_partner_id
        )

    # ------------------------------------------------------------------
    # Étage 1 — filtres durs (domaines SQL)
    # ------------------------------------------------------------------

    @api.model
    def _wms_base_domain(self):
        """Emplacements de stockage actifs et de type bin (alvéoles).

        F5: ``location_kind = 'bin'`` restreint aux emplacements réellement
        destinés au rangement (alvéoles dans une zone), excluant les quais
        (WH/Input, WH/Output), les zones de préparation (WH/Packing Zone),
        le contrôle qualité (WH/Quality Control) et le magasin principal
        (WH/Stock) lui-même — tous ``usage='internal'`` mais pas des bins.

        ``active`` est filtré implicitement par l'ORM : un emplacement
        désactivé n'a pas besoin d'un domaine explicite pour être exclu.

        Si l'entrepôt n'a pas encore de ``is_zone`` posé, ``location_kind``
        vaut ``other`` pour tous les emplacements internes et le moteur ne
        proposera plus rien — c'est le comportement attendu : un entrepôt
        sans zones configurées n'a pas d'alvéoles de rangement.
        """
        return [("location_kind", "=", "bin")]

    @api.model
    def _wms_company_domain(self):
        """F6: Filtre société aligné sur la règle native
        ``stock_location_comp_rule``.  On retire le ``.sudo()`` des
        ``search()`` sur ``stock.location`` pour respecter cette règle, et
        on ajoute un filtre société explicite comme替代 de la protection que
        le ``.sudo()`` court-circuitait.
        """
        return [("company_id", "in", list(self.env.companies.ids) + [False])]

    @api.model
    def _wms_owner_reservation_domain(self, pallet):
        """F13 : une zone réservée n'accueille que le client qui l'a réservée.

        Filtre dur et non critère de classement, par la même raison que les
        quatre autres : un emplacement qu'un contrat interdit ne doit jamais
        remonter, fût-il dernier du classement (INV-041). Ranger la
        marchandise d'Alpha dans la zone que Beta paie pour lui seul n'est pas
        un mauvais rangement, c'est une rupture de contrat.

        Une palette sans propriétaire ne peut honorer aucune réservation :
        seules les zones mutualisées lui restent ouvertes.

        Le filtre part des emplacements réservés — une poignée
        d'enregistrements — et exclut toute leur descendance par ``child_of``,
        plutôt que de tester l'alvéole et sa zone. Une réservation posée sur un
        rayonnage, une allée ou le magasin porte ainsi autant que sur la zone ;
        la lire à deux niveaux seulement rendait sans effet, et sans le dire,
        toute réservation posée ailleurs.

        Les emplacements archivés sont relus eux aussi : une zone réservée puis
        archivée continue d'engager ses alvéoles restées actives.
        """
        owner = pallet.owner_id
        Location = self.env["stock.location"].with_context(active_test=False)
        domain = [("wms_reserved_owner_id", "!=", False)]
        if owner:
            domain.append(
                (
                    "wms_reserved_owner_id.commercial_partner_id",
                    "!=",
                    owner.commercial_partner_id.id,
                )
            )
        blocked = Location.search(domain)
        if not blocked:
            return []
        return ["!", ("id", "child_of", blocked.ids)]

    @api.model
    def _wms_hard_filter_domain(self, pallet):
        domain = self._wms_base_domain()
        domain += self._wms_company_domain()
        domain += self._wms_sanitary_domain(pallet) or []
        domain += self._wms_dimension_domain(pallet) or []
        domain += self._wms_capacity_domain(pallet) or []
        domain += self._wms_owner_reservation_domain(pallet) or []
        return domain + self._wms_warehouse_domain()

    @api.model
    def _wms_warehouse_domain(self):
        """Un appelant qui doit rester dans un entrepôt (réorganisation,
        écran de scan) le filtre dans le domaine, avant le classement :
        filtrer après la coupe à ``limit`` laisserait sans place une palette
        dont l'entrepôt en a."""
        warehouse_id = self.env.context.get("wms_warehouse_id")
        if warehouse_id:
            return [("warehouse_id", "=", warehouse_id)]
        return []

    @api.model
    def _wms_resolve_sanitary_category(self, pallet):
        """F3: Résolution en cascade de la catégorie sanitaire.

        1. ``pallet.sanitary_category_id`` si renseignée.
        2. Sinon ``pallet.product_id.product_tmpl_id.wms_zone_category_id``
           (rendue obligatoire par ``wms_onssa_ma`` quand il est installé).

        Si la cascade ne produit toujours aucune catégorie, retourne ``False``.
        Le moteur refuse alors de suggérer plutôt que de proposer à l'aveugle.
        """
        category = pallet.sanitary_category_id
        if not category:
            category = pallet.product_id.product_tmpl_id.wms_zone_category_id
        return category

    @api.model
    def _wms_sanitary_domain(self, pallet):
        """Critères durs 1 (sanitaire) et 2 (température).

        ``wms.zone.category.is_incompatible_with`` couvre déjà les deux :
        ``wms_onssa_ma``, quand il est installé, l'étend pour y ajouter le
        conflit de régime de température (TASK-053). Le calcul parcourt la
        table des catégories — une trentaine d'enregistrements — jamais celle
        des emplacements ; c'est ensuite un domaine ``not in`` (SQL) qui
        filtre les emplacements.

        F3: Sans catégorie sanitaire résoluble, retourne ``False`` pour que
        ``_wms_hard_filter_domain`` n'ajoute aucun filtre sanitaire. Le refus
        de suggérer est géré dans ``suggest_locations()`` (F3).

        INV-093 : un emplacement sans catégorie sanitaire déclarée est
        **toujours exclu**, jamais compatible par défaut (toute paire
        non explicitement autorisée est refusée). ``("wms_zone_category_id",
        "!=", False)`` est une clause **ET** (concaténée, jamais dans une
        disjonction ``'|'``) : sans elle, le quirk de l'ORM Odoo sur
        ``not in`` pour un many2one réadmettrait silencieusement les
        emplacements sans catégorie (``NULL NOT IN (...)`` est traité comme
        vrai côté ORM, pour imiter la sémantique Python ``x not in liste``) —
        exactement l'inversion de la règle sanitaire que TASK-069 corrige.
        """
        category = self._wms_resolve_sanitary_category(pallet)
        if not category:
            return False
        # F6: .sudo() conservé — wms.zone.category est une table de
        # référence bornée, en lecture seule, et le moteur doit pouvoir la
        # lire pour un cariste.
        categories = self.env["wms.zone.category"].sudo().search([])
        incompatible = categories.filtered(
            lambda cat: cat.is_incompatible_with(category)
        )
        return [
            ("wms_zone_category_id", "!=", False),
            ("wms_zone_category_id", "not in", incompatible.ids),
        ]

    @api.model
    def _wms_dimension_domain(self, pallet):
        """Critère 7 : dimension palette vs. capacité déclarée par la
        catégorie de stockage de l'emplacement.

        F2: Utilise ``stock.storage.category.capacity_ids`` (native Odoo 19,
        cléée sur ``package_type_id``) au lieu de l'ancien
        ``wms_pallet_dimension_ids`` inventé.  Le lien passe par
        ``wms_pallet_dimension.wms_package_type_id`` →
        ``stock.package.type`` → ``capacity_ids.package_type_id``.

        Si ``dimension.wms_package_type_id`` est vide, ou si la catégorie de
        stockage ne déclare aucune capacité, le critère 7 est ignoré pour
        cette catégorie.  C'est un fail-open assumé et documenté pour la
        dimension seule — une palette trop grande dans une alvéole trop
        petite est une gêne d'exploitation, non un incident sanitaire.  Il
        ne doit jamais être étendu au chemin sanitaire (voir F3).

        Le calcul parcourt ``stock.storage.category`` (table bornée, jamais
        ``stock.location``) pour construire l'ensemble ``rejecting``.
        """
        dimension = pallet.dimension_id
        if not dimension:
            return None
        package_type = dimension.wms_package_type_id
        if not package_type:
            # Pas de lien vers un package type : le critère ne peut pas
            # être évalué — fail-open documenté.
            return None

        # F6: .sudo() conservé — stock.storage.category est une table de
        # référence bornée, en lecture seule.
        categories_with_capacity = (
            self.env["stock.storage.category"]
            .sudo()
            .search([("capacity_ids", "!=", False)])
        )
        rejecting = categories_with_capacity.filtered(
            lambda cat: self._wms_category_refuses_format(cat, package_type)
        )
        if not rejecting:
            return None
        return [("storage_category_id", "not in", rejecting.ids)]

    @api.model
    def _wms_capacity_domain(self, pallet):
        """Critère 8 : capacité réelle — préfiltre SQL.

        F1.a: Exprime en SQL la seule règle de capacité réellement
        exprimable en domaine natif :

        - ``allow_new_product != 'empty'`` → l'emplacement accepte du
          nouveau produit même s'il n'est pas vide.
        - ``fill_state = 'empty'`` → l'emplacement est vide, donc tout
          type de produit y est accepté quel que soit ``allow_new_product``.

        Les vérifications complètes (poids max, capacité par type de colis,
        capacité par produit, ``allow_new_product='same'``) sont assurées
        par le post-filtre ``_check_can_be_used`` dans ``suggest_locations``
        (F1.b).

        ``fill_state`` reste utilisé, mais pour ce qu'il dit vraiment
        (« vide / non vide »), et uniquement là où la sémantique native
        l'exige.  Les états ``being_filled`` et ``being_emptied`` restent
        proposables, comme aujourd'hui.
        """
        return [
            "|",
            ("storage_category_id.allow_new_product", "!=", "empty"),
            ("fill_state", "=", "empty"),
        ]

    # ------------------------------------------------------------------
    # Helpers — candidate computation (shared logic)
    # ------------------------------------------------------------------

    @api.model
    def _wms_reserved_roots(self, pallet):
        """Emplacements réservés au client de cette palette (racines).

        Retourne un recordset vide — sans interroger la base — quand la
        palette n'a pas de client : le cas général ne paie ainsi aucune
        requête supplémentaire.
        """
        Location = self.env["stock.location"]
        owner = pallet.owner_id
        if not owner:
            return Location
        return Location.with_context(active_test=False).search(
            [
                (
                    "wms_reserved_owner_id.commercial_partner_id",
                    "=",
                    owner.commercial_partner_id.id,
                )
            ]
        )

    @api.model
    def _wms_compute_candidates(self, pallet, limit=5):
        """Compute post-filtered candidate locations for a pallet.

        Shared between ``suggest_locations()`` and ``explain()`` to avoid
        duplicating the hard-filter + post-filter pipeline.  The returned
        recordset is NOT ranked — callers must invoke
        ``_rank_candidates()`` separately.
        """
        Location = self.env["stock.location"]
        window = limit * self._WMS_CANDIDATE_WINDOW
        if window <= 0:
            return Location
        domain = self._wms_hard_filter_domain(pallet)
        # F6: No sudo() — stock.location respects ir.rule.
        #
        # Réservation contractuelle : une zone réservée au client dont le
        # nom tombe tard dans l'alphabet n'entrerait jamais dans une fenêtre
        # prise dans l'ordre alphabétique, et le palier 0 du classement
        # n'aurait rien à classer. Les alvéoles réservées à ce client sont
        # donc parcourues d'abord, jusqu'à ``limit`` survivants ou jusqu'à
        # la dernière : le classement place toujours une alvéole réservée
        # avant une alvéole mutualisée, qui ne sert qu'à compléter.
        roots = self._wms_reserved_roots(pallet)
        filtered = Location
        if roots:
            filtered = self._wms_scan_candidates(
                pallet, domain + [("id", "child_of", roots.ids)], limit, window
            )
            if len(filtered) >= limit:
                return filtered
            domain = domain + ["!", ("id", "child_of", roots.ids)]
        return filtered | self._wms_scan_candidates(
            pallet, domain, limit - len(filtered), window
        )

    @api.model
    def _wms_scan_candidates(self, pallet, domain, needed, window):
        """Survivants du post-filtre, lus par fenêtres de ``window``.

        La première fenêtre est toujours lue en entier, pour que le
        classement ait de quoi choisir ; une fenêtre suivante ne l'est que
        tant que moins de ``needed`` emplacements ont survécu. Chaque
        fenêtre reste bornée : la boucle ne charge jamais tout l'entrepôt
        d'un coup, et ne s'arrête plus sur une fenêtre entièrement rejetée
        quand une alvéole compatible suit.
        """
        Location = self.env["stock.location"]
        filtered = Location
        offset = 0
        while True:
            batch = Location.search(
                # ``id`` départage les noms complets égaux : sans ordre
                # total, deux fenêtres pourraient relire ou sauter une alvéole.
                domain,
                order="complete_name asc, id asc",
                offset=offset,
                limit=window,
            )
            filtered |= self._wms_post_filter(pallet, batch)
            if len(batch) < window or len(filtered) >= needed:
                return filtered
            offset += window

    @api.model
    def _wms_post_filter(self, pallet, candidates):
        """F1.b : les candidats que la capacité réelle admet."""
        return candidates.filtered(
            lambda loc: self._wms_capacity_allows(pallet, loc)
        )

    @api.model
    def _wms_capacity_allows(self, pallet, location):
        """Critère 8 complet : ``_check_can_be_used`` et plafond de format.

        ``_check_can_be_used`` ne vérifie le plafond par type de colis que
        quand on lui passe un colis, que la palette n'a pas encore à la
        réception. Le plafond se lit donc ici en places palette, avec le
        décompte de l'indication de capacité : une alvéole dite « complet »
        n'est jamais proposée.

        Une position « vide seulement » qu'une autre palette doit rejoindre
        est occupée. Le préfiltre SQL l'écarte déjà de la proposition :
        ``fill_state`` n'y vaut plus « vide » dès qu'un mouvement arrive. Ce
        contrôle donne la même réponse à ``explain``, qui ne passe pas par
        le préfiltre.
        """
        free = self._wms_free_slots(pallet, location)
        if free is not None and free <= 0:
            return False
        return location._check_can_be_used(
            pallet.product_id,
            quantity=pallet.carton_qty or 1,
            location_qty=self._get_location_qty(location),
        ) and not self._wms_empty_location_awaited(
            location, pallet.package_id, pallet=pallet
        )

    # ------------------------------------------------------------------
    # Helpers — ranking explanations (INV-050)
    # ------------------------------------------------------------------

    @api.model
    def _wms_eligible_explanation(self, pallet, location):
        """Explain why an eligible location received its ranking (INV-050).

        Re-runs the candidate pipeline to find the full ranked list,
        determines the position of *location*, and identifies the first
        criterion that differentiates it from the top candidate.  The cost
        is bounded (≤20 candidates, 2 extra SQL queries for neighbourhood)
        and ``explain()`` is called at most once per pallet.
        """
        if not self._RANKING_ENABLED:
            return _("Emplacement compatible.")

        # Le lot classé par ``suggest_locations`` : la première proposition
        # est celle que ce motif dit première.
        filtered = self._wms_compute_candidates(pallet, self._WMS_RANKING_POOL)
        ranked = self._rank_candidates(filtered, pallet)

        if not ranked or location.id not in ranked.ids:
            return _("Emplacement compatible.")

        top = ranked[0]
        if top.id == location.id:
            return self._wms_top_explanation(location, pallet, ranked)

        # Find the decisive criterion vs the top candidate.
        return self._wms_vs_top_explanation(
            location, top, pallet, ranked
        )

    @api.model
    def _wms_top_explanation(self, location, pallet, ranked):
        """Explain why this location is ranked #1."""
        nbhd = WmsNeighbourhood(self.env, ranked[:1], pallet)
        data = nbhd.get(location.id)
        zone = location.zone_location_id
        zone_name = zone.complete_name if zone else ""

        parts = []

        # C0 — réservation contractuelle
        if self._wms_is_reserved_for(location, pallet):
            parts.append(_("Zone %s réservée par contrat à ce client", zone_name))

        # C3 — client proximity
        count = data["same_owner_count"]
        if count:
            parts.append(
                _("%s palette(s) du même client dans la zone %s", count, zone_name)
            )
        else:
            parts.append(_("Aucune palette du même client à proximité"))

        # C4 — confusion
        confusion = data["confusion_count"]
        if confusion:
            parts.append(
                _(
                    "%s article(s) identique(s) d'un autre client — "
                    "risque de confusion",
                    confusion,
                )
            )
        else:
            parts.append(_("Aucun article confondable d'un autre client"))

        # C5 — ABC grouping
        if data["same_abc_count"]:
            parts.append(
                _("%s article(s) de même classification ABC dans la zone", data["same_abc_count"])
            )

        # C9 — zone continuity
        fill = data["zone_fill_count"]
        if fill:
            parts.append(_("Zone %s déjà occupée (%s palette(s))", zone_name, fill))

        if parts:
            return _("Classement : %s.", ", ".join(parts))
        return _("Meilleur score global parmi les candidats.")

    @api.model
    def _wms_vs_top_explanation(
        self, location, top, pallet, ranked
    ):
        """Explain what differentiates *location* from the top candidate.

        Finds the first criterion in the sort key where the two differ
        and returns a human-readable explanation (INV-050).
        """
        nbhd = WmsNeighbourhood(self.env, ranked[:2], pallet)
        top_key = self._wms_sort_key(top, pallet, nbhd)
        loc_key = self._wms_sort_key(location, pallet, nbhd)

        crit = self._RANKING_CRITERIA_ENABLED
        # L'ordre doit suivre la clé de tri de _wms_sort_key, position par
        # position :
        # (c0, c4, c3, c5, c6, c9, c10, c11, c12, loc.id)
        # Ajouter un critère en tête du tuple sans décaler cette table ferait
        # nommer le mauvais critère dans chaque explication, en silence.
        criteria_order = [
            ("c0_owner_reservation", 0),
            ("c4_confusion_penalty", 1),
            ("c3_client_proximity", 2),
            ("c5_article_grouping", 3),
            ("c6_fefo", 4),
            ("c9_rack_continuity", 5),
            ("c10_depth", 6),
            ("c11_abc_load", 7),
            ("c12_no_fragmentation", 8),
        ]

        for crit_key, idx in criteria_order:
            if crit.get(crit_key) and top_key[idx] != loc_key[idx]:
                label = self._RANKING_CRITERIA_LABELS.get(crit_key, crit_key)
                return _("Classement : classé après %s (critère : %s).", top.complete_name, label)

        # All criteria equal — tie-break was the location ID.
        return _("Classement : classé après %s (ordre alphabétique).", top.complete_name)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @api.model
    def _get_location_qty(self, location):
        """Quantité totale présente dans l'emplacement.

        Utilisée par ``_check_can_be_used`` comme ``location_qty`` pour
        vérifier que la capacité par type de colis / par produit n'est pas
        déjà atteinte.  Retourne la somme des quants positifs — c'est la
        valeur que ``_check_can_be_used`` utilise pour la vérification.
        """
        return sum(
            location.quant_ids.filtered(lambda q: q.quantity > 0).mapped("quantity")
        )

    # ------------------------------------------------------------------
    # Explications
    # ------------------------------------------------------------------

    @api.model
    def _wms_sanitary_rejection_reasons(self, pallet, location):
        """Motifs de rejet pour les critères 1+2 (sanitaire + température),
        extraits de ``_wms_rejection_reasons`` pour rester sous le seuil de
        longueur de fonction sans changer le comportement.
        """
        reasons = []
        category = self._wms_resolve_sanitary_category(pallet)
        if category and location.wms_zone_category_id:
            if location.wms_zone_category_id.is_incompatible_with(category):
                reasons.append(
                    _(
                        "catégorie sanitaire incompatible (%s)",
                        location.wms_zone_category_id.display_name,
                    )
                )
        elif not category:
            reasons.append(
                _("catégorie sanitaire inconnue")
            )
        # F3.5: Emplacement sans catégorie sanitaire déclarée — la
        # compatibilité n'est pas vérifiée, le signaler dans l'explication.
        if not location.wms_zone_category_id:
            reasons.append(
                _("emplacement sans catégorie sanitaire déclarée : "
                  "compatibilité non vérifiée")
            )
        return reasons

    @api.model
    def _wms_dimension_rejection_reason(self, pallet, location):
        """Motif de rejet pour le critère 7 (dimension), ou ``None`` si le
        critère ne s'applique pas ou est satisfait. Extrait de
        ``_wms_rejection_reasons`` — voir sa note de refactoring.
        """
        dimension = pallet.dimension_id
        if not (dimension and location.storage_category_id):
            return None
        pkg_type = dimension.wms_package_type_id
        if not pkg_type:
            return None
        if not self._wms_category_refuses_format(
            location.storage_category_id, pkg_type
        ):
            return None
        return _("format de palette non accepté par %s", location.storage_category_id.display_name)

    @api.model
    def _wms_category_refuses_format(self, category, package_type):
        """La règle unique du format de palette (critère 7), pour le filtre
        SQL comme pour le motif : une catégorie de stockage qui déclare des
        capacités refuse un format qu'aucune ne nomme ; sans capacité
        déclarée, elle accepte tous les formats, comme l'avertissement de
        capacité de l'écran de scan."""
        return bool(category.capacity_ids) and package_type not in (
            category.capacity_ids.package_type_id
        )

    @api.model
    def _wms_rejection_reasons(self, pallet, location):
        """Liste des critères durs qui écartent ``location`` pour ``pallet``.

        Recalcule au niveau d'un seul emplacement — jamais un parcours de
        recordset — donc réutilise directement les objets métier plutôt que
        les domaines SQL de l'étage 1. Les critères 1+2 et 7 sont calculés
        par des helpers dédiés (voir leurs docstrings) pour rester sous le
        seuil de longueur de fonction sans changer le comportement.

        F3: Utilise la résolution en cascade pour la catégorie sanitaire.
        F1.b: Utilise ``_check_can_be_used`` pour la capacité réelle au
        lieu du simple test ``fill_state == 'filled'``.
        """
        reasons = self._wms_sanitary_rejection_reasons(pallet, location)

        dimension_reason = self._wms_dimension_rejection_reason(pallet, location)
        if dimension_reason:
            reasons.append(dimension_reason)

        # Critère 8 : capacité réelle, celle du post-filtre
        if not self._wms_capacity_allows(pallet, location):
            reasons.append(self._wms_capacity_rejection_reason(
                pallet, location, pallet.carton_qty or 1
            ))

        return reasons

    @api.model
    def _wms_capacity_rejection_reason(self, pallet, location, qty):
        """F1.b: Déterminer le motif précis du rejet de capacité.

        Distingue : cet emplacement n'accepte de nouveau produit que
        s'il est vide (allow_new_product=empty), ou capacité insuffisante.
        """
        sc = location.storage_category_id
        if sc:
            # Vérifier allow_new_product
            if sc.allow_new_product == "empty":
                positive_quants = location.quant_ids.filtered(
                    lambda q: q.quantity > 0
                )
                if positive_quants:
                    return _(
                        "cet emplacement n'accepte de nouveau produit "
                        "que s'il est vide (allow_new_product=empty)"
                    )
                if self._wms_empty_location_awaited(
                    location, pallet.package_id, pallet=pallet
                ):
                    return self._wms_awaited_reason()
            # Vérifier capacité par type de colis, en places palette
            free = self._wms_free_slots(pallet, location)
            if free is not None and free <= 0:
                return _(
                    "capacité du type de colis atteinte (%s)",
                    pallet.dimension_id.wms_package_type_id.name,
                )
        return _("capacité insuffisante")

    @api.model
    def _wms_no_candidate_label(self, category):
        """Code technique lisible par l'opérateur pour nommer la catégorie
        sanitaire bloquante dans le message d'absence de candidat.

        Le code technique (« PEC_CONGELES ») est ce que l'opérateur reconnaît
        sur le plan des chambres — le nom long resterait ambigu en message
        court.
        """
        return category.code or category.display_name or _("(sans catégorie)")

    @api.model
    def _wms_no_candidate_stages(self, pallet, label):
        """Étapes du filtre dur (sanitaire/température, dimension, capacité),
        chacune un incrément de domaine et le message à renvoyer si cette
        étape vide le recordset. Extrait de ``_wms_no_candidate_message``
        pour rester sous le seuil de longueur de fonction sans changer le
        comportement : les messages sont formatés une fois, la progression
        de domaine et l'ordre des étapes restent identiques.
        """
        return [
            (self._wms_sanitary_domain(pallet), _(
                "Aucun emplacement compatible %s : le critère sanitaire ou de "
                "température élimine tous les emplacements actifs.",
                label,
            )),
            (self._wms_dimension_domain(pallet), _(
                "Aucun emplacement compatible %s avec un format de palette "
                "accepté.",
                label,
            )),
            # F1.a: Le préfiltre SQL couvre allow_new_product + fill_state.
            # Le message ne doit plus affirmer « capacité disponible » quand
            # la cause réelle est le poids ou le type de colis — voir F1.b.
            (self._wms_capacity_domain(pallet), _(
                "Aucun emplacement compatible %s avec allow_new_product "
                "autorisant un nouveau produit.",
                label,
            )),
        ]

    @api.model
    def _wms_no_candidate_message(self, pallet, searched=False):
        """Message nommant le critère bloquant (INV-044) — jamais un silence.

        Réévalue les filtres par étapes, dans l'ordre des critères durs (sanitaire puis
        température, dimension, capacité), pour identifier celle qui vide le
        recordset. Chaque étape est un simple ``search_count`` — pas de
        parcours Python des emplacements. Quand toutes passent, le
        post-filtre de capacité est rejoué jusqu'au premier survivant : sans
        survivant, le message nomme la capacité réelle.

        F3: La résolution en cascade est utilisée pour la catégorie
        sanitaire.  Si la cascade ne produit rien, le message nomme la
        cause explicitement.
        """
        category = self._wms_resolve_sanitary_category(pallet)
        if not category:
            return _(
                "Aucune proposition : la catégorie sanitaire de la palette "
                "est inconnue."
            )

        # F6: Pas de sudo() sur stock.location — on respecte les règles
        # d'enregistrement.
        Location = self.env["stock.location"]
        domain = (
            self._wms_base_domain()
            + self._wms_company_domain()
            + self._wms_warehouse_domain()
        )
        if not Location.search_count(domain):
            return _("Aucun emplacement actif disponible dans l'entrepôt.")

        label = self._wms_no_candidate_label(category)
        for extra_domain, message in self._wms_no_candidate_stages(pallet, label):
            domain = domain + (extra_domain or [])
            if not Location.search_count(domain):
                return message

        # Le post-filtre de capacité n'est pas un domaine : des alvéoles
        # passent les étapes SQL et sont toutes rejetées ensuite. La
        # recherche s'arrête au premier survivant ; ``searched`` dit qu'elle
        # vient d'être faite, sans survivant.
        if Location.search_count(
            self._wms_hard_filter_domain(pallet), limit=1
        ) and (searched or not self._wms_compute_candidates(pallet, limit=1)):
            return self._wms_post_filter_empty_message(pallet, label)
        return _("Un emplacement compatible existe.")

    @api.model
    def _wms_post_filter_empty_message(self, pallet, label):
        """Des emplacements passent les étapes SQL, le post-filtre les écarte
        tous : il ne connaît ici que la capacité réelle. Un module qui ajoute
        sa règle au post-filtre la nomme en surchargeant ce message."""
        return _(
            "Aucun emplacement compatible %s : la capacité réelle (règle "
            "de produit de la catégorie de stockage, poids, quantité ou "
            "places par format de palette) écarte tous les emplacements "
            "restants.",
            label,
        )
