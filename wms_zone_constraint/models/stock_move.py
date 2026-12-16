# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import logging

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .stock_move_line import DEFER_LINE_CHECK

_logger = logging.getLogger(__name__)


class StockMove(models.Model):
    _inherit = "stock.move"

    def _wms_check_zone_pair(
        self,
        product,
        dest_location,
        pallet_ref=False,
        ignore_derogation=False,
        any_pallet=False,
    ):
        """Shared pair-check: raises ValidationError when product and zone are incompatible.

        Domain vocabulary: this is the enforcement point for the Sanitary
        derogation (Dérogation sanitaire) on a Chambre/Emplacement, covering
        the Palette or product's ONSSA category against the Compatibility
        matrix; an active derogation marks the couple as an Affectation
        exceptionnelle.

        Returns early (no error) when neither the destination nor its chamber
        carries an active category, or when a non-storable product has no
        active category (see below). Uses the symmetric
        ``is_incompatible_with`` helper so a single-sided declaration blocks both
        directions without requiring double-entry.

        TASK-054: before raising, consults an active ``wms.zone.derogation``
        for the (pallet or product, location) couple. **In the absence of an
        active derogation this is byte-identical to the pre-TASK-054
        behaviour** (INV-014) — the lookup only ever *suppresses* the raise,
        it never changes the raised message or widens any other condition.

        ``pallet_ref`` is a ``"wms.pallet,<id>"`` reference string (or
        ``False``), resolved by the caller via ``_wms_resolve_pallet_refs``.
        This method never imports or depends on ``wms_pallet`` itself — see
        ``models/wms_zone_derogation.py`` for why.

        ``ignore_derogation=True`` skips the derogation lookup entirely: used
        by ``wms.zone.derogation.action_plan_corrective_transfer`` to verify
        the *chosen destination is genuinely compatible on its own merits* —
        an existing active derogation for the couple must never let a
        corrective transfer land back on the same still-incompatible
        chamber, which would close the derogation administratively without
        actually resolving the sanitary anomaly.

        Décision du 11 octobre 2026 : les zones contrôlées sont la destination
        et la chambre qui la contient (``zone_location_id``, elle-même pour
        une zone) ; un casier d'une chambre interdite est refusé comme elle.
        Une dérogation sur la destination ou sur la zone qui refuse lève le
        refus ; le message nomme la zone qui refuse.

        ``any_pallet=True`` : voir ``_wms_has_active_derogation`` (en-tête).

        Comme le moteur de proposition : la catégorie de la palette, quand
        elle en porte une, prime celle de l'article
        (``_wms_sanitary_category``), et une destination qui porte sa propre
        catégorie la fait respecter même sans être une zone.

        Une marchandise stockée sans catégorie active (ni sur la palette, ni
        sur l'article ; une catégorie archivée compte pour aucune) n'entre
        pas dans une zone catégorisée : refusée comme un couple incompatible,
        sauf dérogation. Un article non stocké sans catégorie passe, comme
        avant. À l'en-tête (``any_pallet``), quand ``wms_pallet`` est
        installé, la palette n'est pas encore connue et peut porter la
        catégorie : les lignes décident.
        """
        refusal = self._wms_zone_pair_refusal(
            product,
            dest_location,
            self._wms_destination_zones(dest_location),
            pallet_ref=pallet_ref,
            ignore_derogation=ignore_derogation,
            any_pallet=any_pallet,
        )
        if refusal:
            raise ValidationError(refusal)

    def _wms_zone_pair_refusal(
        self,
        product,
        dest_location,
        zones,
        pallet_ref=False,
        ignore_derogation=False,
        any_pallet=False,
    ):
        """Le motif du refus de ``_wms_check_zone_pair`` limité à ``zones``,
        ou ``False`` : la règle et ses dérogations, sans lever.

        La recatégorisation d'un emplacement (``stock.location.write``) la
        reprend telle quelle pour le stock qu'il porte déjà.
        """
        product_cat = self._wms_sanitary_category(product, pallet_ref)
        if not product_cat.active:
            if not product.is_storable:
                return False
            if any_pallet and "wms.pallet" in self.env:
                return False
            product_cat = product_cat.browse()
        for zone in zones:
            zone_cat = zone.wms_zone_category_id
            if product_cat and not zone_cat.is_incompatible_with(product_cat):
                continue
            if not ignore_derogation and self._wms_has_active_derogation(
                product,
                dest_location | zone,
                pallet_ref=pallet_ref,
                any_pallet=any_pallet,
            ):
                continue
            if not product_cat:
                return _(
                    "Cannot move product '%(product)s' into zone '%(zone)s' "
                    "(zone category: %(zone_cat)s): the product has no "
                    "storage category. Set its storage category first.",
                    product=product.display_name,
                    zone=zone.display_name,
                    zone_cat=zone_cat.name,
                )
            return _(
                "Cannot move product '%(product)s' (storage category: "
                "%(prod_cat)s) into zone '%(zone)s' (zone category: "
                "%(zone_cat)s). These storage categories are incompatible.",
                product=product.display_name,
                prod_cat=product_cat.name,
                zone=zone.display_name,
                zone_cat=zone_cat.name,
            )
        return False

    def _wms_destination_zones(self, dest_location):
        """Les emplacements dont la catégorie active s'impose à ``dest_location``.

        Ici : la destination et sa zone (``zone_location_id``). Point
        d'extension : ``wms_warehouse_plan`` y ajoute la chambre, d'où le
        moteur tire la catégorie effective.
        """
        return (dest_location | dest_location.zone_location_id).filtered(
            lambda location: location.wms_zone_category_id.active
        )

    def _wms_sanitary_category(self, product, pallet_ref=False):
        """La catégorie contrôlée : celle de la palette, sinon celle de l'article.

        Même cascade que ``wms.location.engine._wms_resolve_sanitary_category``.
        ``pallet_ref`` n'existe que si ``wms_pallet``, qui déclare
        ``sanitary_category_id``, est installé : la chaîne
        ``"wms.pallet,<id>"`` de ``_wms_resolve_pallet_refs``, ou la palette
        elle-même (champ ``pallet_ref`` d'une dérogation, transfert correctif).
        """
        pallet = pallet_ref
        if isinstance(pallet_ref, str):
            model_name, res_id = pallet_ref.split(",")
            pallet = self.env[model_name].browse(int(res_id))
        if pallet:
            # sudo : la palette se lit comme dans _wms_resolve_pallet_refs.
            pallet = pallet.sudo()
            if pallet.sanitary_category_id:
                return pallet.sanitary_category_id
        return product.product_tmpl_id.wms_zone_category_id

    def _wms_has_active_derogation(
        self, product, location, pallet_ref=False, any_pallet=False
    ):
        """INV-017: a pallet-specific derogation only opens its own couple —
        it never falls back to a product-level match. A product-level
        derogation (no pallet involved, raw stock) matches on
        (product, location) only. The two granularities are deliberately
        kept separate so a pallet-scoped exception can never widen into a
        blanket permission for every future pallet of the same article.

        ``location`` peut réunir la destination et sa chambre : une dérogation
        sur l'une ou l'autre suffit.

        ``any_pallet=True`` (en-tête du mouvement seulement, sans palette
        connue) : une dérogation de palette de cet article suffit
        provisoirement ; les lignes vérifient ensuite la palette exacte.
        """
        Derogation = self.env["wms.zone.derogation"].sudo()
        domain = [("state", "=", "active"), ("location_id", "in", location.ids)]
        if pallet_ref:
            return bool(
                Derogation.search_count(domain + [("pallet_ref", "=", str(pallet_ref))])
            )
        if Derogation.search_count(domain + [("product_id", "=", product.id)]):
            return True
        if not any_pallet:
            return False
        pallet_derogations = Derogation.search(domain + [("pallet_ref", "!=", False)])
        return any(
            derogation.pallet_ref.exists().product_id == product
            for derogation in pallet_derogations
        )

    def _wms_resolve_pallet_refs(self, line, landed=False):
        """Best-effort: identify the ``wms.pallet`` records that land in the
        destination, without depending on ``wms_pallet`` (see
        ``models/wms_zone_derogation.py`` docstring). Returns a list of
        ``"wms.pallet,<id>"``, or ``[False]`` — including when ``wms_pallet``
        simply isn't installed in this database (Test Requirement 7).

        Ce qui arrive à destination est le colis de destination
        (``result_package_id``) : palette entière (même colis des deux côtés)
        ou palette qui reçoit un reconditionnement. Sans lui, la marchandise
        arrive en vrac (déballage) : ``False``, l'article répond pour
        lui-même. La palette source n'entre pas en chambre et n'est pas
        contrôlée.

        Un colis peut être rangé dans un autre (« Container ») : arrivent le
        colis de destination et ses conteneurs de destination
        (``package_dest_id``), que le cœur pose quand tout le conteneur part
        et détache sinon (``stock.package._apply_dest_to_package``). Une fois
        le mouvement fait (``landed``), le cœur a rangé chaque colis dans ce
        conteneur et vidé ``package_dest_id`` : la chaîne arrivée est alors
        celle des conteneurs (``parent_package_id``). Chaque palette qu'ils
        portent est rendue, de la plus proche de la marchandise à la plus
        extérieure. Aucune : ``[False]``.
        """
        container = "parent_package_id" if landed else "package_dest_id"
        return self._wms_package_pallet_refs(line.result_package_id, container)

    def _wms_package_pallet_refs(self, package, container="parent_package_id"):
        """Les palettes que porte ``package`` et ses conteneurs (``container``),
        de la plus proche de la marchandise à la plus extérieure, en
        ``"wms.pallet,<id>"`` ; ``[False]`` sans colis, sans palette ou sans
        ``wms_pallet``. Un quant en place se lit comme une ligne arrivée
        (``parent_package_id``)."""
        if "wms.pallet" not in self.env or not package:
            return [False]
        chain = []
        while package and package.id not in chain:
            chain.append(package.id)
            package = package[container]
        pallets = self.env["wms.pallet"].sudo().search(
            [("package_id", "in", chain)]
        )
        refs = [
            f"wms.pallet,{pallet.id}"
            for package_id in chain
            for pallet in pallets
            if pallet.package_id.id == package_id
        ]
        return refs or [False]

    def _wms_check_zone_line(self, line, landed=False):
        """Contrôle d'une ligne à sa destination résolue ; un refus est consigné.

        Appelé sur ``line.move_id`` — vide pour une ligne sans mouvement — par
        ``_action_assign``, ``_action_done`` (``landed``, après le mouvement)
        et la contrainte de la ligne. Le refus remonte tel quel : même
        exception, même message.
        """
        for pallet_ref in self._wms_resolve_pallet_refs(line, landed=landed):
            try:
                self._wms_check_zone_pair(
                    line.product_id, line.location_dest_id, pallet_ref=pallet_ref
                )
            except ValidationError as refusal:
                self._wms_record_zone_refusal(
                    refusal, line=line, pallet_ref=pallet_ref
                )
                raise

    def _wms_record_zone_refusal(self, refusal, line=None, pallet_ref=False):
        """Consigne un refus de zone sans jamais masquer le refus lui-même.

        Une trace qui ne s'écrit pas (connexion indisponible, verrou) est
        journalisée ; l'appelant relève ensuite le refus d'origine, inchangé.
        """
        try:
            values = self._wms_zone_refusal_values(
                refusal, line=line, pallet_ref=pallet_ref
            )
            self.env["wms.zone.refusal"]._wms_log_refusal(values)
        except Exception:
            _logger.exception(
                "wms_zone_constraint: a move refused into a forbidden zone "
                "could not be recorded"
            )

    def _wms_zone_refusal_values(self, refusal, line=None, pallet_ref=False):
        """Les valeurs simples d'un refus, lues avant l'annulation de la tentative.

        Des noms, et les ids d'enregistrements validés avant la tentative
        (utilisateur, article, emplacements) ; aucune clé vers le mouvement ni
        la ligne, que la transaction refusée a pu créer.
        """
        record = line or self
        picking = (line and line.picking_id) or self.picking_id
        if line:
            lot_name = line.lot_id.name or line.lot_name
            # Une palette se nomme par sa référence ; sans palette, le colis.
            pallet_name = (line.result_package_id or line.package_id).name
            if pallet_ref:
                model_name, res_id = pallet_ref.split(",")
                # sudo : la palette se lit comme dans _wms_resolve_pallet_refs.
                pallet = self.env[model_name].sudo().browse(int(res_id))
                pallet_name = pallet.display_name
        else:
            lot_name = ", ".join(self.move_line_ids.lot_id.mapped("name"))
            pallet_name = False
        return {
            "refusal_date": fields.Datetime.now(),
            "user_id": self.env.uid,
            "user_name": self.env.user.name,
            "product_id": record.product_id.id,
            "product_name": record.product_id.display_name,
            "lot_name": lot_name or False,
            "pallet_name": pallet_name or False,
            "location_id": record.location_id.id,
            "location_name": record.location_id.display_name,
            "location_dest_id": record.location_dest_id.id,
            "location_dest_name": record.location_dest_id.display_name,
            "picking_name": picking.name or False,
            "company_id": (record.company_id or self.env.company).id,
            "reason": str(refusal),
        }

    @api.constrains("location_dest_id", "product_id")
    def _check_zone_category_compatibility(self):
        """Header-level constraint: fires on move create/write (fast first-line check).

        No pallet resolution here: at header-create time move lines/packages
        are typically not resolved yet, and the original module never
        attempted it either (single-sided fast check). Pallet-aware
        derogations are honoured at the move-line level below, where
        putaway has already resolved the real destination.

        Un refus est consigné (``_wms_record_zone_refusal``) avant de remonter.
        """
        for move in self:
            try:
                # Sans palette à l'en-tête : une dérogation de palette de cet
                # article laisse passer, les lignes vérifient la palette exacte.
                move._wms_check_zone_pair(
                    move.product_id, move.location_dest_id, any_pallet=True
                )
            except ValidationError as refusal:
                move._wms_record_zone_refusal(refusal)
                raise

    def _action_assign(self, force_qty=False):
        """Extend assign: validate putaway-resolved move-line destinations.

        Putaway rules rewrite ``stock.move.line.location_dest_id`` during assign.
        The header constraint on ``stock.move.location_dest_id`` never sees this
        resolved location, so we iterate move lines after super() and re-run the
        pair check against each line's actual landing zone.

        Pendant la réservation, une ligne naît sans colis de destination, que
        le contrôle des palettes entières (``_check_entire_pack``) pose
        ensuite : la contrainte de ligne attend donc la fin de ``super()``
        (``wms_zone_defer_line_check``), sans quoi une palette entière serait
        jugée en vrac.
        """
        res = super(
            StockMove,
            self.with_context(wms_zone_defer_line_check=DEFER_LINE_CHECK),
        )._action_assign(force_qty=force_qty)
        for line in self.mapped("move_line_ids"):
            line.move_id._wms_check_zone_line(line)
        return res

    def _action_done(self, cancel_backorder=False):
        """Defensive pass at done time to catch any late destination rewrites."""
        res = super()._action_done(cancel_backorder=cancel_backorder)
        for line in self.mapped("move_line_ids"):
            line.move_id._wms_check_zone_line(line, landed=True)
        # Ici et non sur stock.picking._action_done : un mouvement validé seul
        # achève aussi le transfert correctif d'une dérogation.
        res.picking_id._wms_regularize_corrective_derogations()
        return res
