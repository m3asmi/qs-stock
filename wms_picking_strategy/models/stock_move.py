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
from odoo.tools.float_utils import float_compare, float_is_zero

_logger = logging.getLogger(__name__)


class StockMove(models.Model):
    _inherit = "stock.move"

    def _action_assign(self, force_qty=False):
        if not force_qty:
            for move in self:
                move._wms_orient_reservation()
            # Appel sans argument : ``wms_zone_constraint._action_assign``
            # (chargé plus tôt dans la chaîne d'héritage) ne déclare pas
            # ``force_qty`` et ne le retransmet pas non plus à son propre
            # ``super()``. Le forcer ici casserait cette composition pour le
            # chemin courant (jamais appelé avec ``force_qty=True`` en
            # pratique) ; un futur appelant qui le ferait heurterait déjà
            # cette même limite, indépendamment de ce module.
            return super()._action_assign()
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
            self._wms_orient_palette_precise(picking)
            return
        if mode == "palette_entamee":
            self._wms_reserve_pallets(self._wms_open_pallet_candidates(), picking)
            return
        if mode == "fefo":
            self._wms_reserve_pallets(self._wms_fefo_pallet_candidates(), picking)
            return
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
        rounding = self.product_id.uom_id.rounding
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
        if float_is_zero(need, precision_rounding=rounding):
            return
        available = self._get_available_quantity(
            self.location_id, lot_id=self.restrict_lot_id, strict=False
        )
        if float_compare(available, need, precision_rounding=rounding) < 0:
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
            # rien à orienter ici, la réservation native s'applique.
            return
        self._wms_reserve_pallets(pallet, picking)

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
        ]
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
        ]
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
        rounding = self.product_id.uom_id.rounding
        for pallet in pallets:
            need = self.product_uom_qty - self.quantity
            if float_compare(need, 0, precision_rounding=rounding) <= 0:
                break
            available = self._get_available_quantity(
                self.location_id,
                package_id=pallet.package_id,
                strict=False,
            )
            if float_compare(available, 0, precision_rounding=rounding) <= 0:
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
