# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

"""Orientation de la réservation selon le sélecteur du picking (TASK-081).

FEFO et FIFO sont annoncés comme couverts nativement par Odoo — via
``removal_strategy_id`` sur la catégorie d'article ou l'emplacement — mais ce
réglage a deux limites documentées ici :

* il est déclaratif et global, jamais piloté par bon de sortie (c'est
  précisément ce que ce module ajoute) ;
* la méthode ``fefo`` de ``product.removal`` n'existe qu'avec le module
  ``product_expiry`` installé (``stock.quant._get_removal_strategy_order``,
  cœur Odoo). Ce dépôt exclut délibérément cette dépendance : la DLC vit sur
  ``wms.pallet.lot.expiry_date``, pas sur ``stock.lot.expiration_date``, pour
  ne pas ouvrir un second mécanisme concurrent (voir CLAUDE.md). Sans ce
  pont, choisir « fefo » lèverait ``UserError`` dès le premier essai de
  réservation, ou pire, retomberait silencieusement sur l'ordre d'entrée.

Le mode ``fefo`` (défaut, INV-125) source donc son ordre directement sur la
DLC de la palette plutôt que sur ``removal_strategy_id`` — sans jamais
toucher ce champ ni le modèle ``product.removal``, qui restent l'unique
autorité pour ``fifo``/``lifo``/``closest``. ``fifo`` suit l'ordre d'Odoo,
par ``in_date``, y compris sans ``product_expiry`` : c'est l'ordre appliqué
par défaut quand aucune stratégie n'est configurée
(``stock.quant._get_removal_strategy``). Ce module ne fait que l'appliquer
palette par palette, pour départager les palettes de même date d'entrée
comme en FEFO (CDC v3 §7.1, décision du 17/11) ; une autre méthode de
retrait configurée reste seule maîtresse de l'ordre.
"""

import logging
from datetime import date

from odoo import _, fields, models
from odoo.addons.wms_pallet.models.stock_quant import OUTBOUND_EXPIRY_COMPANY_KEY
from odoo.exceptions import UserError
from odoo.tools.mail import html2plaintext
from odoo.tools.misc import formatLang

from .security import with_server_guard
from .stock_quant import RESERVE_PACKAGE_KEY, RESERVE_SCOPE_KEY

_logger = logging.getLogger(__name__)


def _fefo_key(pallet):
    """Clé FEFO d'une palette : DLC croissante, absente en dernier."""
    return (pallet.expiry_date is False, pallet.expiry_date or date.max)


class StockMove(models.Model):
    _inherit = "stock.move"

    wms_restrict_pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        string="Palette imposée",
        readonly=True,
        index="btree_not_null",
        check_company=True,
        help="Palette nommée par le client pour ce mouvement : la réservation "
        "ne prend que dans son colis (et le lot imposé), sans stratégie ni "
        "complément ; le reste éventuel reste à réserver. Gardée par le "
        "reliquat d'un bon partiellement livré.",
    )

    def write(self, vals):
        # La palette imposée est celle de la demande du client, posée à la
        # création du mouvement (le reliquat et la scission la recopient) :
        # aucune écriture ne la change ensuite, par aucune voie.
        if "wms_restrict_pallet_id" in vals:
            new_id = vals["wms_restrict_pallet_id"] or False
            changed = self.filtered(lambda move: move.wms_restrict_pallet_id.id != new_id)
            if changed:
                raise UserError(
                    _(
                        "The imposed pallet of a stock move is set when the move is "
                        "created and cannot be changed (move(s): %s).",
                        ", ".join(changed.mapped("display_name")),
                    )
                )
        return super().write(vals)

    def _action_assign(self, force_qty=False):
        # Une sortie de stock client sans client ne réserve rien. Ici, sans
        # erreur : le planificateur et la validation d'une réception
        # réservent des lots de mouvements, qu'un refus ferait tous échouer ;
        # le refus est rendu par ``stock.picking.action_assign``.
        moves = self - self._wms_client_outgoing_without_owner()
        expired = moves.browse()
        for move in moves:
            reason = move._wms_expired_imposed_reason(force_qty=force_qty)
            if reason:
                move._wms_signal_expired_imposed(reason)
                expired |= move
        moves -= expired
        kwargs = {"force_qty": force_qty}
        # La palette imposée vaut aussi pour une réservation forcée
        # (``force_qty``), qui ne prend alors que dans son colis.
        imposed = moves._wms_with_imposed_pallet()
        for move in imposed:
            move._wms_assign_imposed_pallet(kwargs)
        moves -= imposed
        if force_qty:
            return moves._wms_native_assign_by_owner(kwargs)
        oriented = moves.browse(
            [move.id for move in moves if move._wms_client_scoped()._wms_orient_reservation()]
        )
        reserved_by_strategy = {move.id: move.quantity for move in oriented}
        lines_by_strategy = {move.id: move.move_line_ids for move in oriented}
        res = moves._wms_native_assign_by_owner(kwargs)
        oriented._wms_signal_native_topup(reserved_by_strategy, lines_by_strategy)
        return res

    def _wms_native_assign_by_owner(self, kwargs):
        """Réservation native d'une sortie, limitée par propriétaire effectif.

        Une sortie de stock client ne prend que les quants dont le
        propriétaire effectif (``stock_quant.py``) est son client ; le stock
        sans propriétaire effectif ne s'y ajoute, en second passage, que sur un
        type ``partner_or_unassigned``, comme dans ``stock_owner_restriction``.
        Une sortie de stock propre (``unassigned_owner``) ne prend que le
        stock sans propriétaire effectif. Le filtre de l'OCA, qui ne lit que
        ``quant.owner_id``, ne s'applique pas à ces mouvements (voir
        ``_get_moves_to_assign_with_standard_behavior``).
        """
        if not self:
            return super()._action_assign(**kwargs)
        batches = {}
        for move in self:
            scope = move._wms_reserve_scope()
            company_id = move.picking_id.company_id.id if scope is not None else False
            key = (scope, company_id)
            batches[key] = batches.get(key, self.browse()) | move
        res = None
        for (scope, _company_id), batch in batches.items():
            if scope is None:
                res = super(StockMove, batch)._action_assign(**kwargs)
                continue
            owner_id, allow_unowned = scope
            # Stock propre : un seul passage, sur le stock sans propriétaire.
            first_scope = (owner_id, False) if owner_id else scope
            res = super(StockMove, batch._wms_scoped(first_scope))._action_assign(
                **kwargs
            )
            if owner_id and allow_unowned:
                res = super(
                    StockMove, batch._wms_scoped((owner_id, True))
                )._action_assign(**kwargs)
        return res

    def _get_available_move_lines(self, assigned_moves_ids, partially_available_moves_ids):
        """Écarter aussi les colis expirés du chemin chaîné d'Odoo.

        Ce chemin lit les lignes du mouvement d'origine puis réserve par
        recherche stricte, que le filtre de ``stock.quant._get_gather_domain``
        laisse volontairement entière pour les mouvements manuels et faits.
        """
        available = super()._get_available_move_lines(
            assigned_moves_ids, partially_available_moves_ids
        )
        if (
            not available
            or self._wms_reserve_scope() is None
            or self.location_id._wms_is_quarantine_area()
        ):
            return available
        expired = self.env["stock.quant"]._wms_expired_package_ids(
            self.picking_id.company_id
        )
        return {
            key: quantity
            for key, quantity in available.items()
            if key[2].id not in expired
        }

    def _prepare_merge_moves_distinct_fields(self):
        # Deux palettes imposées du même article ne se fondent jamais en un
        # mouvement : la fusion à la confirmation garderait l'une des deux.
        distinct_fields = super()._prepare_merge_moves_distinct_fields()
        distinct_fields.append("wms_restrict_pallet_id")
        return distinct_fields

    def _wms_with_imposed_pallet(self):
        """Mouvements dont le client a nommé la palette, et qui réservent."""
        return self.filtered(
            lambda move: move.wms_restrict_pallet_id
            and not move._should_bypass_reservation()
        )

    def _wms_assign_imposed_pallet(self, kwargs):
        """Réserver dans le seul colis de la palette imposée.

        Ni stratégie ni complément : la palette nommée par le client n'est
        jamais remplacée, et ce qui y manque reste à réserver (mouvement
        partiellement disponible). La réservation native s'exécute sous la
        portée client habituelle et garde le lot imposé (``stock_restrict_lot``) ;
        seul son choix de quants est limité au colis. Une palette sans colis
        n'a rien à réserver.
        """
        self.ensure_one()
        package = self.wms_restrict_pallet_id.package_id
        if not package:
            return None
        return self.with_context(
            **{RESERVE_PACKAGE_KEY: package.id}
        )._wms_native_assign_by_owner(kwargs)

    def _wms_scoped(self, scope):
        """Ces mouvements, sous le filtre de propriétaire ``scope``."""
        return self.with_context(
            **{
                RESERVE_SCOPE_KEY: scope,
                OUTBOUND_EXPIRY_COMPANY_KEY: self.picking_id.company_id.id,
            }
        )

    def _wms_client_scoped(self):
        """Ce mouvement, limité au seul stock de son client pour la stratégie
        à palettes ; inchangé quand ce module ne le limite pas."""
        self.ensure_one()
        scope = self._wms_reserve_scope()
        return self._wms_scoped((scope[0], False)) if scope else self

    def _wms_reserve_scope(self):
        """``(propriétaire attendu, stock sans propriétaire admis)``, ou ``None``.

        Le propriétaire attendu est l'id du client d'une sortie de stock
        client, ou ``False`` pour une sortie de stock propre
        (``unassigned_owner``), qui n'admet alors que le stock sans
        propriétaire effectif. ``None`` hors sortie, ou hors société
        logistique 3PL (``res.company.wms_3pl``) : la réservation reste celle
        d'Odoo et de ``stock_owner_restriction``.
        """
        self.ensure_one()
        picking = self.picking_id
        if picking.picking_type_code != "outgoing" or not picking.company_id.wms_3pl:
            return None
        restriction = picking.picking_type_id.owner_restriction
        if restriction == "unassigned_owner":
            return (False, True)
        owner = self._wms_expected_owner()
        if not owner:
            return None
        return (owner.id, restriction == "partner_or_unassigned")

    def _get_moves_to_assign_with_standard_behavior(self):
        """Une sortie que ce module limite échappe au filtre de l'OCA.

        ``stock_owner_restriction`` limiterait ses quants par
        ``quant.owner_id`` seul : la palette du client dont les quants n'ont
        pas de propriétaire serait écartée. Le filtre de propriétaire effectif
        (``RESERVE_SCOPE_KEY``) la remplace, posé par
        ``_wms_native_assign_by_owner``.
        """
        moves = super()._get_moves_to_assign_with_standard_behavior()
        if self.env.context.get(RESERVE_SCOPE_KEY) is None:
            return moves
        return moves | self.filtered(lambda move: move._wms_reserve_scope() is not None)

    def _wms_client_outgoing_without_owner(self):
        """Mouvements d'une sortie de stock client dont le bon n'a pas de client.

        Dans un 3PL, toute sortie appartient à un déposant : sans client, la
        réservation prendrait le stock de tous les clients. Un type de sortie
        de stock propre (``unassigned_owner`` de ``stock_owner_restriction``)
        n'a pas de client par construction, et un mouvement qu'Odoo ne
        réserve pas (article non stocké) ne prend rien. Hors société
        logistique 3PL, une sortie n'a pas de déposant.
        """
        return self.filtered(
            lambda move: move.picking_id.picking_type_code == "outgoing"
            and move.picking_id.company_id.wms_3pl
            and move.picking_id.picking_type_id.owner_restriction != "unassigned_owner"
            and not move._wms_expected_owner()
            and not move._should_bypass_reservation()
        )

    # ------------------------------------------------------------------
    # Aiguillage par mode
    # ------------------------------------------------------------------
    def _wms_orient_reservation(self):
        """Orienter la réservation avant que la mécanique native ne s'exécute.

        Les modes non natifs réservent d'abord une ou plusieurs palettes
        candidates dans un ordre métier, puis laissent ``super()`` gérer le
        reliquat — jamais un blocage, un classement (Resolved Decisions #20
        du contrat de conception). Seuls les bons de sortie sont concernés :
        les pickings entrants ne sont jamais affectés (Test Requirements).

        Renvoie ``True`` quand une stratégie à palettes a orienté le
        mouvement : seul ce cas peut voir un complément natif signalé.
        """
        self.ensure_one()
        if self.picked or self.state not in (
            "confirmed",
            "waiting",
            "partially_available",
        ):
            return
        picking = self.picking_id
        if (
            not picking
            or picking.picking_type_code != "outgoing"
            or not picking.company_id.wms_3pl
        ):
            return
        mode = picking.wms_picking_strategy
        if mode == "lot_impose":
            self._wms_check_lot_impose_available()
            # stock_restrict_lot fait le reste : restrict_lot_id force déjà
            # lot_id sur toute la chaîne de réservation (_get_available_quantity,
            # _update_reserved_quantity, _get_available_move_lines).
            return
        if self._wms_reserve_scope() == (False, True):
            # Sortie de stock propre : toute palette appartient à un client,
            # aucune n'est candidate.
            return
        if mode == "palette_precise":
            return self._wms_orient_palette_precise(picking)
        if mode == "palette_entamee":
            self._wms_reserve_pallets(self._wms_open_pallet_candidates(), picking)
            return True
        if mode == "fefo":
            pallets = self._wms_fefo_pallet_candidates()
            self._wms_reserve_pallets(self._wms_serve_order(pallets, _fefo_key), picking)
            return True
        if mode == "fifo" and self._wms_native_fifo():
            pallets, position, first_outside = self._wms_fifo_pallet_candidates()
            self._wms_reserve_pallets(
                self._wms_serve_order(
                    pallets,
                    lambda pallet: position(pallet)[0],
                    position=position,
                    stop_after=first_outside,
                ),
                picking,
            )
            # Rien à signaler : la réservation native qui suit sert déjà
            # dans l'ordre FIFO.
            return
        # "article" (et "fifo" sous une autre méthode de retrait configurée) :
        # aucune orientation ; la réservation native reste libre.

    # ------------------------------------------------------------------
    # Lot imposé
    # ------------------------------------------------------------------
    def _wms_check_lot_impose_available(self):
        """Refuser explicitement un lot imposé indisponible.

        ``stock_restrict_lot`` restreint déjà la réservation au lot demandé ;
        seul mais il ne lève jamais si ce lot manque de stock — la
        réservation reste simplement partielle, sans aucun signal. La règle
        (« refus explicite nommant le lot, jamais un repli silencieux sur
        FEFO ») exige ce contrôle en plus, pas à la place.
        """
        self.ensure_one()
        uom = self.product_id.uom_id
        if not self.restrict_lot_id:
            raise UserError(
                _(
                    "Mode « Lot imposé » sur %(picking)s : aucun lot n'est "
                    "désigné pour %(product)s. La demande explicite du client "
                    "doit être renseignée avant la réservation.",
                    picking=self.picking_id.name,
                    product=self.product_id.display_name,
                )
            )
        need = self.product_uom_qty - self.quantity
        if uom.is_zero(need):
            return
        # Le stock que la réservation native pourra prendre : celui du client.
        scope = self._wms_reserve_scope()
        move = self._wms_scoped(scope) if scope else self
        available = move._get_available_quantity(
            self.location_id, lot_id=self.restrict_lot_id, strict=False
        )
        if uom.compare(available, need) < 0:
            raise UserError(
                _(
                    "Le lot %(lot)s demandé pour %(picking)s ne dispose que de "
                    "%(available)s unité(s) disponible(s) pour %(needed)s "
                    "demandée(s) : réservation refusée, aucun repli "
                    "automatique sur un autre lot.",
                    lot=self.restrict_lot_id.name,
                    picking=self.picking_id.name,
                    available=available,
                    needed=need,
                )
            )

    # ------------------------------------------------------------------
    # Palette précise
    # ------------------------------------------------------------------
    def _wms_orient_palette_precise(self, picking):
        self.ensure_one()
        pallet = picking.wms_picking_strategy_pallet_id
        if not pallet:
            raise UserError(
                _(
                    "Mode « Palette précise » sur %(picking)s : aucune "
                    "palette n'est désignée.",
                    picking=picking.name,
                )
            )
        if pallet.product_id != self.product_id:
            # Ce mouvement ne concerne pas l'article de la palette désignée :
            # la stratégie n'en couvre rien, la réservation native s'applique
            # et ce complément est signalé comme tout autre.
            return True
        self._wms_reserve_pallets(pallet, picking)
        return True

    # ------------------------------------------------------------------
    # Palette entamée
    # ------------------------------------------------------------------
    def _wms_open_pallet_candidates(self):
        self.ensure_one()
        domain = [
            ("product_id", "=", self.product_id.id),
            ("is_open", "=", True),
            ("state", "=", "stored"),
            ("residual_carton_qty", ">", 0),
            ("owner_id.commercial_partner_id", "=", self._wms_expected_owner().id),
        ] + self._wms_quarantine_domain() + self._wms_expiry_domain()
        return self.env["wms.pallet"].search(
            domain, order="residual_carton_qty asc, expiry_date asc"
        )

    # ------------------------------------------------------------------
    # FEFO (défaut, INV-125)
    # ------------------------------------------------------------------
    def _wms_fefo_pallet_candidates(self):
        """Palettes candidates triées par DLC croissante, absente en dernier.

        Même idiome que ``wms.pallet._compute_lot_and_expiry`` /
        ``_impute_lot_lines`` : une DLC absente n'est pas une date
        nulle triable comme la plus proche, elle passe en dernier, et
        l'alerte de TASK-073 la signale.
        """
        self.ensure_one()
        pallets = self.env["wms.pallet"].search(self._wms_stored_pallet_domain())
        return pallets.sorted(key=_fefo_key)

    def _wms_stored_pallet_domain(self):
        """Palettes rangées de l'article et du client, servables d'ici."""
        self.ensure_one()
        return [
            ("product_id", "=", self.product_id.id),
            ("state", "=", "stored"),
            ("residual_carton_qty", ">", 0),
            ("owner_id.commercial_partner_id", "=", self._wms_expected_owner().id),
        ] + self._wms_quarantine_domain() + self._wms_expiry_domain()

    # ------------------------------------------------------------------
    # FIFO
    # ------------------------------------------------------------------
    def _wms_native_fifo(self):
        """Vrai quand la méthode de retrait d'Odoo pour l'article à cet
        emplacement est ``fifo`` (le défaut sans réglage) : une autre
        méthode configurée garde seule l'ordre (en-tête du module)."""
        self.ensure_one()
        method = self.env["stock.quant"]._get_removal_strategy(
            self.product_id, self.location_id
        )
        return method == "fifo"

    def _wms_fifo_pallet_candidates(self):
        """Palettes candidates dans l'ordre FIFO d'Odoo, leur place dans cet
        ordre, et celle du premier stock disponible hors de ces palettes.

        L'ordre est celui de la réservation native (``in_date ASC, id`` des
        quants, ``stock.quant._get_removal_strategy_order``), lu par palette
        sur ses quants disponibles à l'emplacement du mouvement : la place
        d'une palette est ``(in_date, id)`` de son premier quant, sa clé la
        date d'entrée ; à date égale, l'ordre d'aujourd'hui est celui du plus
        petit id de quant. Le stock disponible hors de ces palettes (sans
        colis, palette non rangée) n'est pas candidat : la place de son
        premier quant (``None`` sans un tel stock) borne l'orientation, la
        réservation native le servant d'abord quand il la précède.
        """
        self.ensure_one()
        pallets = self.env["wms.pallet"].search(self._wms_stored_pallet_domain())
        pallet_by_package = {
            pallet.package_id.id: pallet.id for pallet in pallets if pallet.package_id
        }
        uom = self.product_id.uom_id
        firsts = {}
        first_outside = None
        quants = self.env["stock.quant"]._gather(
            self.product_id, self.location_id, lot_id=self.restrict_lot_id or None
        )
        for quant in quants:
            if uom.compare(quant.quantity - quant.reserved_quantity, 0) <= 0:
                continue
            first = (quant.in_date, quant.id)
            pallet_id = pallet_by_package.get(quant.package_id.id)
            if pallet_id is None:
                if first_outside is None or first < first_outside:
                    first_outside = first
                continue
            if pallet_id not in firsts or first < firsts[pallet_id]:
                firsts[pallet_id] = first
        candidates = pallets.filtered(lambda pallet: pallet.id in firsts).sorted(
            key=lambda pallet: firsts[pallet.id]
        )
        return candidates, lambda pallet: firsts[pallet.id], first_outside

    # ------------------------------------------------------------------
    # FEFO et FIFO : à clé égale, l'entamée d'abord, puis la palette entière
    # que le besoin couvre (CDC v3 §7.1, décision du 17/11 au soir)
    # ------------------------------------------------------------------
    def _wms_serve_order(self, pallets, key, position=None, stop_after=None):
        """Les palettes à servir, une à une, selon le besoin restant.

        ``pallets`` est trié par la clé de la stratégie (``key`` : DLC en
        FEFO, date d'entrée en FIFO), qui reste la première : une palette
        d'une clé plus lointaine n'est jamais servie avant. Parmi les
        palettes de la clé de tête, ``_wms_next_tied_pallet`` choisit. Le
        besoin est relu sur le mouvement avant chaque palette, la boucle de
        ``_wms_reserve_pallets`` ayant réservé la précédente ; il est ramené
        de l'unité du mouvement à celle de l'article, celle des palettes.

        ``stop_after`` (FIFO) est la place ``(clé, id)``, dans l'ordre
        d'aujourd'hui, du premier stock hors palette, ``position`` celle d'une
        palette : rien n'est orienté à une clé plus lointaine que la sienne ;
        à clé égale, seule une palette que la règle préfère (entamée, ou
        entière que le besoin couvre) passe devant lui, une palette choisie
        par défaut garde sa place d'aujourd'hui.
        """
        self.ensure_one()
        uom = self.product_id.uom_id
        # Une seule mesure de « palette entière » par candidate : ce mouvement
        # ne réserve que sur les palettes déjà servies, la disponibilité des
        # autres ne bouge pas d'un tour à l'autre.
        whole = {}
        remaining = pallets
        while remaining:
            need = self.uom_id._compute_quantity(
                self.product_uom_qty - self.quantity, uom, round=False
            )
            if uom.compare(need, 0) <= 0:
                return
            head = key(remaining[0])
            if stop_after is not None and head > stop_after[0]:
                return
            tied = remaining.browse([p.id for p in remaining if key(p) == head])
            pallet, preferred = self._wms_next_tied_pallet(tied, need, whole)
            if stop_after is not None and not preferred and position(pallet) > stop_after:
                return
            remaining -= pallet
            yield pallet

    def _wms_next_tied_pallet(self, tied, need, whole):
        """Parmi des palettes de même clé, dans l'ordre d'aujourd'hui : la
        première entamée (``is_open``), pour la finir ; sinon la première
        palette entière dont le besoin ``need`` (unité de l'article) couvre
        toute la quantité ; sinon la première. Rend la palette, avec ``True``
        quand la règle l'a préférée (entamée ou entière) et ``False`` pour la
        première par défaut. ``whole`` garde la mesure de
        ``_wms_whole_pallet_qty``, par id de palette."""
        self.ensure_one()
        opened = tied.filtered("is_open")
        if opened:
            return opened[0], True
        uom = self.product_id.uom_id
        for pallet in tied:
            if pallet.id not in whole:
                whole[pallet.id] = self._wms_whole_pallet_qty(pallet)
            quantity = whole[pallet.id]
            if quantity and uom.compare(need, quantity) >= 0:
                return pallet, True
        return tied[0], False

    def _wms_whole_pallet_qty(self, pallet):
        """Quantité d'une palette entière, dans l'unité de l'article ; 0 sinon.

        Entière : jamais entamée (``open_since``, posé à la première entame
        et jamais réécrit, INV-008, reste vide), à sa pleine capacité
        (``full_pallet_equivalent``), son colis porte toute sa quantité reçue
        (``carton_qty`` ; un carton vaut une unité de l'article, comme
        ``wms.pallet._wms_physical_residual``), et tout ce stock est à
        l'emplacement du mouvement et disponible : aucune part n'en est
        ailleurs ni réservée par un autre mouvement. Une palette entamée puis remontée à
        sa capacité ne compte donc pas. Le colis est compté en entier, tous
        propriétaires, articles, lots et emplacements confondus : un colis
        mélangé (un autre article, des cartons d'un autre propriétaire) ou
        réparti sur plusieurs emplacements n'est jamais entier.
        """
        self.ensure_one()
        if pallet.open_since or not pallet.full_pallet_equivalent:
            return 0.0
        uom = self.product_id.uom_id
        # Contenu physique du colis, où qu'il soit : sans le filtre de
        # propriétaire que pose la portée client (``_gather`` y écarte les
        # quants d'un propriétaire en conflit) ni ceux d'article et
        # d'emplacement de ``_gather`` ; lecture seule en ``sudo``, qui ne
        # décide que « pas entière », jamais une réservation. La disponibilité
        # lue ci-dessous à l'emplacement du mouvement doit couvrir ce tout.
        quants = (
            self.env["stock.quant"]
            .sudo()
            .search([("package_id", "=", pallet.package_id.id)])
        )
        if quants.product_id != self.product_id:
            return 0.0
        on_hand = sum(quants.mapped("quantity"))
        if uom.compare(on_hand, pallet.carton_qty) != 0:
            return 0.0
        available = self._get_available_quantity(
            self.location_id, package_id=pallet.package_id, strict=False
        )
        return on_hand if uom.compare(available, on_hand) >= 0 else 0.0

    # ------------------------------------------------------------------
    # Mécanique commune
    # ------------------------------------------------------------------
    def _wms_quarantine_domain(self):
        """Une palette en quarantaine n'est candidate que depuis sa zone.

        Décision du 11 octobre 2026 : hors de la zone de quarantaine (et pour
        la proposition d'une demande de sortie, sans source), elle n'est
        jamais proposée ; depuis la zone, elle se sert comme les autres.
        """
        self.ensure_one()
        if self.location_id._wms_is_quarantine_area():
            return []
        return [("wms_quarantined", "=", False)]

    def _wms_company_today(self):
        """Jour de la société du bon, indépendant du fuseau de l'opérateur."""
        self.ensure_one()
        return fields.Date.context_today(
            self.with_context(tz=self.picking_id.company_id.tz or "UTC")
        )

    def _wms_expiry_domain(self):
        """Limiter la DLC aux vraies réservations de sortie 3PL."""
        self.ensure_one()
        if (
            self._wms_reserve_scope() is None
            or self.location_id._wms_is_quarantine_area()
        ):
            return []
        return [
            "|",
            ("expiry_date", "=", False),
            ("expiry_date", ">=", self._wms_company_today()),
        ]

    def _wms_expired_lot_pallet(self):
        """Palette expirée du lot imposé encore présente à la source."""
        self.ensure_one()
        pallets = self.env["wms.pallet"].search(
            [
                ("company_id", "=", self.picking_id.company_id.id),
                ("product_id", "=", self.product_id.id),
                ("owner_id.commercial_partner_id", "=", self._wms_expected_owner().id),
                ("lot_line_ids.lot_id", "=", self.restrict_lot_id.id),
                ("expiry_date", "<", self._wms_company_today()),
            ]
            + self._wms_quarantine_domain()
        )
        unfiltered = self.with_context(**{OUTBOUND_EXPIRY_COMPANY_KEY: False})
        for pallet in pallets:
            if unfiltered._get_available_quantity(
                self.location_id,
                lot_id=self.restrict_lot_id,
                package_id=pallet.package_id,
                strict=False,
            ) > 0:
                return pallet
        return self.env["wms.pallet"]

    def _wms_expired_imposed_reason(self, force_qty=False):
        """Motif qui interdit seulement la réservation automatique imposée."""
        self.ensure_one()
        if (
            self._wms_reserve_scope() is None
            or self._should_bypass_reservation()
            or self.location_id._wms_is_quarantine_area()
        ):
            return False
        today = self._wms_company_today()
        pallet = self.wms_restrict_pallet_id
        if pallet and pallet.expiry_date and pallet.expiry_date < today:
            return _(
                "La palette %(pallet)s imposée sur %(picking)s a une DLC "
                "dépassée (%(expiry)s) : réservation automatique refusée.",
                pallet=pallet.name,
                picking=self.picking_id.name,
                expiry=pallet.expiry_date,
            )
        if pallet:
            return False
        picking = self.picking_id
        pallet = picking.wms_picking_strategy_pallet_id
        if (
            picking.wms_picking_strategy == "palette_precise"
            and pallet.product_id == self.product_id
            and pallet.expiry_date
            and pallet.expiry_date < today
        ):
            return _(
                "La palette %(pallet)s demandée pour %(picking)s a une DLC "
                "dépassée (%(expiry)s) : réservation automatique refusée.",
                pallet=pallet.name,
                picking=picking.name,
                expiry=pallet.expiry_date,
            )
        if picking.wms_picking_strategy != "lot_impose" or not self.restrict_lot_id:
            return False
        need = force_qty if force_qty else self.product_uom_qty - self.quantity
        need = self.uom_id._compute_quantity(
            need, self.product_id.uom_id, rounding_method="HALF-UP"
        )
        if self.product_id.uom_id.compare(need, 0) <= 0:
            return False
        scope = self._wms_reserve_scope()
        available = self._wms_scoped(scope)._get_available_quantity(
            self.location_id, lot_id=self.restrict_lot_id, strict=False
        )
        if self.product_id.uom_id.compare(available, need) >= 0:
            return False
        pallet = self._wms_expired_lot_pallet()
        if not pallet:
            return False
        return _(
            "Le lot %(lot)s demandé pour %(picking)s comprend la "
            "palette %(pallet)s à DLC dépassée (%(expiry)s) : elle "
            "est exclue de la réservation automatique.",
            lot=self.restrict_lot_id.name,
            picking=picking.name,
            pallet=pallet.name,
            expiry=pallet.expiry_date,
        )

    def _wms_signal_expired_imposed(self, reason):
        """Tracer une seule fois le motif sur le bon, sans arrêter le flux entrant."""
        self.ensure_one()
        picking = self.picking_id
        if not any(
            html2plaintext(message.body or "").strip() == reason
            for message in picking.message_ids
        ):
            picking.sudo().message_post(body=reason)

    def _wms_expected_owner(self):
        """Client attendu pour ce mouvement, au sens de la ségrégation par client.

        ``owner_id`` du picking, ou son destinataire à défaut, comme
        ``stock_owner_restriction`` ; un contact du client le désigne par son
        entité commerciale, comme le scan de sortie (``wms_scan_enforce``).
        """
        self.ensure_one()
        if not self.picking_id:
            return self.env["res.partner"]
        return self.picking_id._wms_expected_owner()

    def _wms_reserve_pallets(self, pallets, picking):
        """Réserver les palettes candidates dans l'ordre donné.

        S'arrête dès que le besoin est couvert ; si aucune candidate ne
        suffit, le reliquat est laissé à ``super()._action_assign()``, qui
        réserve alors sur le reste du stock selon la stratégie native —
        jamais un blocage (Resolved Decisions #20).

        Filtre par ``package_id`` : une palette n'a qu'un seul colis
        (INV-002). Appelée sous la portée client de ``_action_assign``, elle
        ne prend de ce colis que les quants dont tous les propriétaires
        connus sont le client (``stock_quant.py``) : un quant d'un autre
        client dans la palette n'est jamais servi.
        """
        self.ensure_one()
        if not pallets:
            return
        uom = self.product_id.uom_id
        is_quarantine_source = self.location_id._wms_is_quarantine_area()
        for pallet in pallets:
            if (
                not is_quarantine_source
                and pallet.expiry_date
                and pallet.expiry_date < self._wms_company_today()
            ):
                continue
            need = self.product_uom_qty - self.quantity
            if uom.compare(need, 0) <= 0:
                break
            available = self._get_available_quantity(
                self.location_id,
                package_id=pallet.package_id,
                strict=False,
            )
            if uom.compare(available, 0) <= 0:
                continue
            taken = self._update_reserved_quantity(
                min(need, available),
                self.location_id,
                package_id=pallet.package_id,
                strict=False,
            )
            if taken:
                _logger.debug(
                    "picking %s (mode %s) : %.3f réservé sur la palette %s "
                    "(DLC %s, résiduel %s)",
                    picking.name,
                    picking.wms_picking_strategy,
                    taken,
                    pallet.name,
                    pallet.expiry_date or "absente",
                    pallet.residual_carton_qty,
                )

    # ------------------------------------------------------------------
    # Complément natif signalé (décision du 11 octobre 2026)
    # ------------------------------------------------------------------
    def _wms_signal_native_topup(self, reserved_by_strategy, lines_by_strategy):
        """Signaler sur le bon de sortie ce que la réservation native a ajouté.

        La stratégie reste une préférence : quand ses palettes ne couvrent pas
        le besoin, ``super()._action_assign()`` complète sur le reste du stock.
        Ce complément n'est jamais bloqué, mais il est rendu visible : les
        lignes que ``super()`` a créées portent la marque
        ``wms_native_topup``, le drapeau du picking se calcule sur les lignes
        marquées qui restent, et un message nomme l'article et la quantité
        réservée hors stratégie au moment du complément.

        Règle de marquage : une ligne est native si elle n'existait pas après
        le passage de la stratégie. Le complément ne peut pas grossir une
        ligne de la stratégie : celle-ci a épuisé ses palettes candidates
        avant de laisser la main. Seule une quantité prise sur le stock
        compte : un mouvement dont Odoo contourne la réservation (article non
        stocké, emplacement sans réservation) n'est jamais signalé. Écrit en
        ``sudo`` sous le jeton serveur : c'est une trace du système, qui ne
        doit jamais faire échouer une réservation faute de droit.
        """
        topups = {}
        for move in self:
            if move._should_bypass_reservation():
                continue
            native = move.quantity - reserved_by_strategy[move.id]
            if move.uom_id.compare(native, 0) <= 0:
                continue
            new_lines = move.move_line_ids - lines_by_strategy[move.id]
            with_server_guard(new_lines.sudo()).write({"wms_native_topup": True})
            topups.setdefault(move.picking_id, []).append((move, native))
        for picking, lines in topups.items():
            strategies = dict(
                picking._fields["wms_picking_strategy"]._description_selection(self.env)
            )
            details = "; ".join(
                _(
                    "%(product)s : %(quantity)s %(uom)s",
                    product=move.product_id.display_name,
                    quantity=formatLang(self.env, native, dp="Product Unit"),
                    uom=move.uom_id.name,
                )
                for move, native in lines
            )
            picking.sudo().message_post(
                body=_(
                    "Stratégie « %(strategy)s » insuffisante : réservation "
                    "complétée par Odoo hors stratégie, %(details)s.",
                    strategy=strategies.get(picking.wms_picking_strategy),
                    details=details,
                )
            )
