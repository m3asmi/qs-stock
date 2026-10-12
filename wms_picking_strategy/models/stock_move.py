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
autorité pour ``fifo``/``lifo``/``closest``. ``fifo`` reste un pur
laisser-passer : Odoo trie par ``in_date`` nativement, y compris sans
``product_expiry``, et c'est déjà l'ordre appliqué par défaut quand aucune
stratégie n'est configurée (``stock.quant._get_removal_strategy``).
"""

import logging
from datetime import date

from odoo import _, models
from odoo.exceptions import UserError
from odoo.tools.misc import formatLang

from .security import with_server_guard

_logger = logging.getLogger(__name__)


class StockMove(models.Model):
    _inherit = "stock.move"

    def _action_assign(self, force_qty=False):
        if not force_qty:
            oriented = self.browse(
                [move.id for move in self if move._wms_orient_reservation()]
            )
            reserved_by_strategy = {move.id: move.quantity for move in oriented}
            lines_by_strategy = {move.id: move.move_line_ids for move in oriented}
            # Appel sans argument : ``wms_zone_constraint._action_assign``
            # (chargé plus tôt dans la chaîne d'héritage) ne déclare pas
            # ``force_qty`` et ne le retransmet pas non plus à son propre
            # ``super()``. Le forcer ici casserait cette composition pour le
            # chemin courant (jamais appelé avec ``force_qty=True`` en
            # pratique) ; un futur appelant qui le ferait heurterait déjà
            # cette même limite, indépendamment de ce module.
            res = super()._action_assign()
            oriented._wms_signal_native_topup(reserved_by_strategy, lines_by_strategy)
            return res
        return super()._action_assign(force_qty=force_qty)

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
        if not picking or picking.picking_type_code != "outgoing":
            return
        mode = picking.wms_picking_strategy
        if mode == "lot_impose":
            self._wms_check_lot_impose_available()
            # stock_restrict_lot fait le reste : restrict_lot_id force déjà
            # lot_id sur toute la chaîne de réservation (_get_available_quantity,
            # _update_reserved_quantity, _get_available_move_lines).
            return
        if mode == "palette_precise":
            return self._wms_orient_palette_precise(picking)
        if mode == "palette_entamee":
            self._wms_reserve_pallets(self._wms_open_pallet_candidates(), picking)
            return True
        if mode == "fefo":
            self._wms_reserve_pallets(self._wms_fefo_pallet_candidates(), picking)
            return True
        # "fifo" et "article" : aucune orientation. Odoo trie nativement par
        # in_date (fifo, y compris comme défaut sans réglage) ; "article"
        # laisse expressément la réservation libre sur la référence.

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
        available = self._get_available_quantity(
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
        ] + self._wms_quarantine_domain()
        owner = self._wms_expected_owner()
        if owner:
            domain.append(("owner_id", "=", owner.id))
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
        domain = [
            ("product_id", "=", self.product_id.id),
            ("state", "=", "stored"),
            ("residual_carton_qty", ">", 0),
        ] + self._wms_quarantine_domain()
        owner = self._wms_expected_owner()
        if owner:
            domain.append(("owner_id", "=", owner.id))
        pallets = self.env["wms.pallet"].search(domain)
        return pallets.sorted(
            key=lambda pallet: (pallet.expiry_date is False, pallet.expiry_date or date.max)
        )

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

    def _wms_expected_owner(self):
        """Client attendu pour ce mouvement, au sens de la ségrégation par client.

        Même résolution que ``stock_owner_restriction`` (``owner_id`` du
        picking, ou son destinataire à défaut) : pas une seconde règle, la
        même appliquée ici pour filtrer les palettes candidates.
        """
        self.ensure_one()
        picking = self.picking_id
        return picking.owner_id or picking.partner_id

    def _wms_reserve_pallets(self, pallets, picking):
        """Réserver les palettes candidates dans l'ordre donné.

        S'arrête dès que le besoin est couvert ; si aucune candidate ne
        suffit, le reliquat est laissé à ``super()._action_assign()``, qui
        réserve alors sur le reste du stock selon la stratégie native —
        jamais un blocage (Resolved Decisions #20).

        Filtre uniquement par ``package_id`` : ``wms.pallet.owner_id`` est la
        ségrégation client, portée par le modèle métier, jamais par
        ``stock.quant.owner_id`` (le mécanisme de consignation natif
        d'Odoo, une notion distincte que ce dépôt ne synchronise pas). Une
        palette n'a qu'un seul colis (INV-002) : ``package_id`` isole déjà
        entièrement ses quants, sans qu'il soit nécessaire — ni correct —
        d'ajouter un filtre owner_id au niveau du quant.
        """
        self.ensure_one()
        if not pallets:
            return
        uom = self.product_id.uom_id
        for pallet in pallets:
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
