# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import json
import logging
from collections import Counter
from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.misc import format_date

_logger = logging.getLogger(__name__)

# Jeton process-local autorisant la seule opération qui touche encore un relevé
# mensuel figé : sa reprise délibérée, quand la source a été corrigée. Même
# patron que ``wms.billing.stock.basis`` — une capacité que seul le chemin
# serveur détient, jamais un groupe ni un ``sudo()``.
_REGEN_CONTEXT_KEY = "_wms_snapshot_regen_capability"
_REGEN_CAPABILITY = object()


def with_snapshot_regen_capability(records):
    return records.with_context(**{_REGEN_CONTEXT_KEY: _REGEN_CAPABILITY})


def has_snapshot_regen_capability(records):
    return records.env.context.get(_REGEN_CONTEXT_KEY) is _REGEN_CAPABILITY


# Jeton distinct pour l'acte inverse : fabriquer une pièce de facturation.
# Un seul jeton pour les deux autoriserait deux actes de nature opposée — rompre
# l'immuabilité d'un côté, la créer de l'autre — et la lecture de ``unlink()``
# cesserait d'être univoque (D-103-2). Comme le premier, il est process-local :
# poser la clé à la main dans le contexte ne donne pas la capacité, seule
# l'identité de l'objet compte.
_CREATION_CONTEXT_KEY = "_wms_snapshot_creation_capability"
_CREATION_CAPABILITY = object()


def with_snapshot_creation_capability(records):
    return records.with_context(**{_CREATION_CONTEXT_KEY: _CREATION_CAPABILITY})


def has_snapshot_creation_capability(records):
    return records.env.context.get(_CREATION_CONTEXT_KEY) is _CREATION_CAPABILITY


class WmsStockSnapshot(models.Model):
    _name = "wms.stock.snapshot"
    _description = "Stock Snapshot"
    _order = "date desc, owner_id, location_id, product_id"
    _check_company_auto = True

    # Horizon de rétention des snapshots quotidiens (TASK-019). Les lignes
    # `daily` sont reproductibles depuis l'historique des mouvements ; les
    # lignes `monthly` et `manual`, preuves de facturation, ne sont jamais
    # purgées.
    DAILY_RETENTION_DAYS = 90
    # Paramètres système de l'alerte de dépassement de seuil.
    ALERT_RECIPIENTS_PARAM = "wms_stock_snapshot.alert_recipient_ids"
    THRESHOLD_ALERT_LOG_PARAM = "wms_stock_snapshot.threshold_alert_log"
    # Destinataires de l'alerte DLC, réglés dans les paramètres d'Inventaire.
    DLC_RECIPIENTS_PARAM = "wms_stock_snapshot.dlc_recipient_ids"
    # Seuil de l'alerte DLC, en jours, réglé au même endroit.
    DLC_DAYS_PARAM = "wms_stock_snapshot.dlc_alert_days"
    DEFAULT_DLC_DAYS = 7
    # Dix ans : au-delà, le seuil n'a plus de sens et la date déborderait.
    MAX_DLC_DAYS = 3650
    # Types de relevé figés (« rapport figé […] données
    # immuables »). Les lignes `manual` restent modifiables : ce sont des
    # éditions à la demande, pas le relevé de fin de mois que la recette
    # exige immuable.
    FROZEN_SNAPSHOT_TYPES = ("monthly",)

    date = fields.Date(string="Snapshot Date", required=True, index=True)
    owner_id = fields.Many2one(
        "res.partner",
        string="Owner",
        required=True,
        index=True,
        help="Client owner of the stock (3PL multi-owner segregation).",
    )
    location_id = fields.Many2one(
        "stock.location",
        string="Location",
        required=True,
        domain=[("usage", "in", ["internal", "transit"])],
        check_company=True,
    )
    product_id = fields.Many2one(
        "product.product",
        string="Product",
        required=True,
    )
    lot_id = fields.Many2one(
        "stock.lot",
        string="Lot/Serial",
        help="Optional — set when product is tracked by lot or serial number.",
        check_company=True,
    )
    qty = fields.Float(
        string="Quantity",
        digits="Product Unit of Measure",
        help="Quantity on hand at snapshot date.",
    )
    snapshot_type = fields.Selection(
        [("monthly", "Monthly"), ("daily", "Daily"), ("manual", "Manual")],
        string="Type",
        required=True,
        default="monthly",
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
    )

    # Odoo 19 a remplacé la liste _sql_constraints par des attributs
    # models.Constraint ; la forme historique est ignorée sans erreur ni
    # avertissement, ce qui laissait cette unicité absente de la base alors que le
    # module l'annonçait (TASK-065).
    #
    # NULLS NOT DISTINCT est indispensable : lot_id est facultatif, et en unicité
    # classique NULL n'est jamais égal à NULL — deux snapshots d'un même produit
    # sans lot auraient donc coexisté, ce qui est exactement le doublon à empêcher.
    # `snapshot_type` fait partie de la clé (TASK-096, INV-149). Sans lui, le
    # relevé quotidien du dernier jour du mois prenait la place du relevé
    # mensuel : celui-ci restait vide, la facturation du mois refusait de
    # tourner sur un relevé incomplet, et le mois passait sans facture. Ce ne
    # sont pas deux écritures concurrentes de la même donnée, mais deux mesures
    # de la même journée prises pour deux usages — l'une purgée à 90 jours,
    # l'autre conservée comme preuve de facturation.
    #
    # La clé s'élargit, elle ne se resserre pas : deux relevés du **même** type
    # sur la même combinaison restent interdits, ce qui est le vrai doublon.
    _unique_snapshot_line = models.Constraint(
        "UNIQUE NULLS NOT DISTINCT "
        "(date, owner_id, location_id, product_id, lot_id, company_id, snapshot_type)",
        "A snapshot of this type already exists for this "
        "date/owner/location/product/lot combination.",
    )

    # ── Immuabilité du relevé mensuel ────────────────────────────────────

    def _wms_frozen_rows(self):
        """Les lignes de relevé que le métier veut immuables."""
        return self.filtered(
            lambda row: row.snapshot_type in self.FROZEN_SNAPSHOT_TYPES
        )

    @api.model_create_multi
    def create(self, vals_list):
        """Une pièce de facturation ne se fabrique pas à la main.

        ``write()`` et ``unlink()`` gardaient déjà le relevé mensuel ; la
        création ne l'était par rien, alors que le défaut de ``snapshot_type``
        est justement le type figé. Le chemin le plus court produisait donc la
        pièce la plus protégée : une ligne forgée devenait immuable à l'instant
        suivant, par le verrou de ``write()`` (INV-156).

        La garde est une capacité, pas un droit. C'est ce qu'exige la forme du
        module : les quatre tâches planifiées tournent en ``base.user_root``,
        donc en ``env.su``, et ni une ACL ni une règle d'enregistrement ne les
        concernent. Seul ``_create_snapshot`` détient la capacité, et il la pose
        au moment de créer.

        Le lot est refusé en entier dès qu'une seule de ses lignes est figée :
        une garde qui ne lirait que le premier dictionnaire laisserait passer
        tout le reste.
        """
        if not has_snapshot_creation_capability(self):
            # Évalué une fois pour le lot, et jamais indexé directement : un
            # module héritant qui retirerait le `default=` du champ ferait
            # autrement lever chaque création.
            #
            # Le `or` ne rattrape PAS une valeur fausse explicite du point de vue
            # d'Odoo : la clé étant présente, le défaut du champ ne s'applique
            # pas et la colonne `NOT NULL` lève. Il sert uniquement à ce que la
            # garde lise le même type que celui qui sera écrit lorsque la clé est
            # absente. Vérifié plutôt que supposé.
            fallback = self.default_get(["snapshot_type"]).get("snapshot_type")
            frozen = [
                vals
                for vals in vals_list
                if (vals.get("snapshot_type") or fallback)
                in self.FROZEN_SNAPSHOT_TYPES
            ]
            if frozen:
                raise UserError(
                    _(
                        "Un relevé mensuel ne se saisit pas : il se produit. "
                        "Lancez la tâche planifiée mensuelle, ou l'action "
                        "« Reprendre le relevé mensuel » si la source a été "
                        "corrigée. %(count)s ligne(s) refusée(s).",
                        count=len(frozen),
                    )
                )
        return super().create(vals_list)

    def write(self, vals):
        """Un relevé mensuel ne se modifie pas — pas même son type.

        Le métier demande un rapport figé aux données immuables. Aucun
        chemin légitime n'écrit sur une ligne existante : ``_create_snapshot``
        ne fait que créer, et saute les lignes déjà présentes. Toute écriture
        est donc soit une erreur, soit une retouche — et les deux falsifient
        une pièce de facturation.

        Le refus couvre ``snapshot_type`` dans les deux sens : requalifier une
        ligne mensuelle en quotidienne la rendrait effaçable, et requalifier une
        ligne quotidienne en mensuelle la rendrait définitivement immuable — de
        quoi bloquer la facturation d'un mois sans possibilité de retour.
        """
        if vals.get("snapshot_type") in self.FROZEN_SNAPSHOT_TYPES:
            raise UserError(
                _(
                    "Une ligne de relevé ne se requalifie pas en relevé "
                    "mensuel : le relevé mensuel se produit, il ne se "
                    "déclare pas."
                )
            )
        frozen = self._wms_frozen_rows()
        if frozen:
            raise UserError(
                _(
                    "Le relevé mensuel du %(date)s est figé : ses données sont "
                    "immuables (%(count)s ligne(s) concernée(s)). Si la source "
                    "a été corrigée, reprenez le relevé entier depuis l'action "
                    "« Reprendre le relevé mensuel » plutôt que de retoucher "
                    "une ligne.",
                    date=frozen[0].date,
                    count=len(frozen),
                )
            )
        return super().write(vals)

    def unlink(self):
        """Une ligne de relevé mensuel ne se supprime qu'en reprenant le relevé."""
        frozen = self._wms_frozen_rows()
        if frozen and not has_snapshot_regen_capability(self):
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise UserError(
                _(
                    "Le relevé mensuel du %(date)s est une pièce de "
                    "facturation : il ne se supprime pas ligne à ligne. "
                    "L'action « Reprendre le relevé mensuel » le refait "
                    "entièrement, et trace l'opération.",
                    date=frozen[0].date,
                )
            )
        return super().unlink()

    @api.model
    def _wms_may_regenerate_monthly_snapshot(self):
        """Vrai si l'utilisateur courant peut reprendre un relevé mensuel.

        Le gestionnaire de stock ici ; wms_3pl_billing y ajoute la facturation.
        """
        return self.env.user.has_group("stock.group_stock_manager")

    @api.model
    def _wms_regenerate_refusal_message(self):
        """Le refus nomme qui peut reprendre : il suit
        ``_wms_may_regenerate_monthly_snapshot``, que wms_3pl_billing élargit."""
        return _(
            "Seul un gestionnaire de stock peut reprendre un relevé "
            "mensuel : c'est une pièce de facturation."
        )

    @api.model
    def action_wms_regenerate_monthly_snapshot(
        self, snapshot_date=None, accept_fewer_lines=False
    ):
        """Refait le relevé mensuel d'une date après correction de la source.

        C'est la seule porte du verrou d'immuabilité, et elle est délibérée :
        réservée au gestionnaire de stock (et à la facturation, voir
        ``_wms_may_regenerate_monthly_snapshot``), elle supprime le relevé entier puis
        le recalcule depuis l'historique des mouvements. La facturation de fin
        de mois refuse de tourner sur un relevé périmé
        (``_wms_generate_and_validate_company_snapshot``) ; sans cette porte, un
        relevé faussé bloquerait définitivement le mois.

        Depuis TASK-096, elle guérit aussi le cas où le relevé quotidien du
        dernier jour du mois avait pris les clés d'unicité : le type fait
        désormais partie de la clé, si bien que la recréation produit ses
        lignes au lieu d'être sautée. Une base qui porte déjà un mois vide se
        répare donc par cette seule action.

        :param snapshot_date: date du relevé ; à défaut, celle des lignes
            passées dans ``self`` par l'action serveur.
        :return: nombre de lignes recréées
        """
        if not self.env.su:
            if not self._wms_may_regenerate_monthly_snapshot():
                raise AccessError(
                    self._wms_regenerate_refusal_message()
                )
            # Lire la société hors élévation la contrôle : en sudo, Odoo ne
            # vérifie plus qu'elle fait partie de celles de l'utilisateur, et un
            # appel forgé reprendrait les relevés d'une autre société.
            self.env.company  # noqa: B018 — lève AccessError hors périmètre
            # L'habilitation est un rôle, pas une liste de droits d'accès : la
            # facturation (wms_3pl_billing) peut reprendre sans droit
            # d'écriture sur les relevés. La reprise tourne donc élevée, comme
            # la tâche planifiée, l'utilisateur restant l'auteur des lignes
            # (sudo garde uid).
            return self.sudo().action_wms_regenerate_monthly_snapshot(
                snapshot_date, accept_fewer_lines=accept_fewer_lines
            )
        if not snapshot_date:
            raise UserError(
                _("Indiquez la date du relevé mensuel à reprendre.")
            )
        snapshot_date = fields.Date.to_date(snapshot_date)
        stale = self.search(
            [
                ("date", "=", snapshot_date),
                ("snapshot_type", "=", "monthly"),
                ("company_id", "=", self.env.company.id),
            ]
        )
        removed = len(stale)
        # La protection porte sur la preuve de chaque client, jamais sur un
        # total. Comparer deux cardinalités globales laissait passer le cas qui
        # compte : cent lignes dont soixante pour un client A peuvent devenir
        # cent une lignes dont zéro pour A — le total augmente, et la
        # facturation du mois de A part à zéro sans que rien ne le signale.
        lines_before = Counter(row.owner_id.id for row in stale)
        with_snapshot_regen_capability(stale).unlink()
        created = self._create_snapshot(snapshot_date, snapshot_type="monthly")
        # Une reprise détruit avant de reconstruire. Si la reconstruction ne
        # produit rien, valider laisserait le mois sans preuve de facturation,
        # et la seule trace serait la ligne de journal ci-dessous — c'est ce qui
        # se passait avant (INV-157). On lève, la transaction se défait, et les
        # lignes supprimées reviennent. Le même geste existe déjà dans
        # l'assistant manuel, qui refuse un relevé vide.
        #
        # La condition porte sur « supprimé sans recréer », jamais sur « rien
        # recréé » : une reprise sur une date sans relevé n'a rien détruit et
        # n'a donc rien à refuser.
        rebuilt = self.search(
            [
                ("date", "=", snapshot_date),
                ("snapshot_type", "=", "monthly"),
                ("company_id", "=", self.env.company.id),
            ]
        )
        lines_after = Counter(row.owner_id.id for row in rebuilt)
        shrunk = sorted(
            owner
            for owner, count in lines_before.items()
            if lines_after[owner] < count
        )
        if shrunk and not accept_fewer_lines:
            # INV-157 : « au moins autant de lignes qu'avant l'appel, ou la
            # transaction est défaite ». Refuser la seule perte totale ne tenait
            # pas cet invariant — une reprise qui supprimait cent lignes et en
            # recréait une validait, et quatre-vingt-dix-neuf preuves
            # disparaissaient avec pour seule trace la ligne de journal.
            #
            # `accept_fewer_lines` est la sortie d'une remise à zéro légitime,
            # quand la source corrigée porte réellement moins de stock. Elle est
            # explicite et jamais silencieuse : sans elle, le gestionnaire
            # resterait bloqué avec une preuve fausse qu'il ne peut plus
            # reprendre.
            #
            # Le message dit que TOUTE l'opération est annulée : l'action
            # serveur boucle sur plusieurs sociétés et dates dans une seule
            # transaction, si bien que les dates déjà reprises le sont aussi.
            raise UserError(
                _(
                    "La reprise du relevé mensuel du %(date)s laisse "
                    "%(clients)s client(s) avec moins de lignes qu'avant "
                    "(%(removed)s supprimée(s), %(created)s recréée(s)). "
                    "L'opération entière est annulée — y compris les autres "
                    "dates de la sélection, qui n'ont donc pas été reprises — "
                    "et les relevés sont conservés. Corrigez la source puis "
                    "reprenez ; si le stock a réellement diminué, reprenez en "
                    "acceptant explicitement un relevé plus court.",
                    date=snapshot_date,
                    removed=removed,
                    created=created,
                    clients=len(shrunk),
                )
            )
        if shrunk:
            _logger.error(
                "wms_stock_snapshot : relevé mensuel du %s repris plus court pour "
                "%d client(s) (%d supprimée(s), %d recréée(s)) sur acceptation "
                "explicite de %s.",
                snapshot_date,
                len(shrunk),
                removed,
                created,
                self.env.user.login,
            )
        # Rompre l'immuabilité est un acte rare : il se lit dans le journal du
        # serveur, avec la date, les volumes et l'auteur.
        _logger.warning(
            "wms_stock_snapshot : relevé mensuel du %s repris par %s "
            "(%d ligne(s) supprimée(s), %d recréée(s)).",
            snapshot_date,
            self.env.user.login,
            removed,
            created,
        )
        return created

    @api.model
    def _wms_snapshot_cutoff(self, snapshot_date):
        """Dernier instant (datetime naïf UTC) inclus dans le snapshot du jour.

        Frontière de jour (INV-135, TASK-085) : la fin du jour dans le fuseau
        ``_wms_snapshot_tz``, celui qui date le relevé, ramenée en UTC naïf comme
        Odoo stocke ses horodatages. Date et borne suivent ainsi un seul fuseau :
        un mouvement des premières minutes locales du lendemain n'entre pas.
        Sans fuseau nulle part, le jour se termine à 23:59:59 UTC.
        ``wms_audit_config`` remplace le fuseau, pas cette méthode.
        """
        day_tz = pytz.timezone(self._wms_snapshot_tz())
        start_of_next_day = day_tz.localize(
            datetime.combine(snapshot_date + timedelta(days=1), time.min)
        )
        last_second = start_of_next_day - timedelta(seconds=1)
        return last_second.astimezone(pytz.utc).replace(tzinfo=None)

    @api.model
    def _wms_snapshot_tz(self):
        """Fuseau du jour métier des relevés et alertes.

        Les tâches tournent sous OdooBot, souvent sans fuseau : celui du
        partenaire de la société, puis celui de l'utilisateur, puis UTC.
        Il date le relevé (``_wms_snapshot_today``) et en fixe la borne
        (``_wms_snapshot_cutoff``). Point d'extension : ``wms_audit_config`` le
        remplace par le fuseau de clôture de la société.
        """
        return self.env.company.partner_id.tz or self.env.user.tz or "UTC"

    @api.model
    def _wms_snapshot_today(self):
        """Jour local de la société : la date métier des relevés et alertes.

        ``fields.Date.today()`` rend le jour du serveur (UTC en production) :
        une tâche lancée juste après minuit dans un fuseau en avance sur UTC
        datait son travail de la veille.
        """
        tz = self._wms_snapshot_tz()
        return fields.Date.context_today(self.with_context(tz=tz))

    @api.model
    def _compute_qty_at_date(self, snapshot_date, owner_id=None, include_negative=False):
        """Return aggregated quantities from done move lines up to snapshot_date.

        Uses stock.move.line (state='done', date <= snapshot_date) to compute
        historical on-hand quantities per (location, product, lot, owner).
        Incoming to internal location: +qty. Outgoing from internal location: -qty.

        Returns a dict keyed by (owner_id, location_id, product_id, lot_id) → qty.
        By default only positive positions enter a snapshot. ``include_negative``
        retains signed nonzero positions for historical movement replay; it
        does not change the stored snapshot or its other callers.
        """
        snapshot_date = fields.Date.to_date(snapshot_date)
        dt_end = self._wms_snapshot_cutoff(snapshot_date)

        internal_locations = self.env["stock.location"].search(
            [("usage", "=", "internal"), ("company_id", "=", self.env.company.id)]
        )
        if not internal_locations:
            return {}

        loc_ids = internal_locations.ids
        domain = [
            ("state", "=", "done"),
            ("date", "<=", dt_end),
        ]
        if owner_id:
            domain.append(("owner_id", "=", owner_id))

        move_lines = self.env["stock.move.line"].search(domain)

        qty_map = {}
        for ml in move_lines:
            src_internal = ml.location_id.id in loc_ids
            dst_internal = ml.location_dest_id.id in loc_ids
            if not src_internal and not dst_internal:
                continue

            key_owner = ml.owner_id.id or False
            key_product = ml.product_id.id
            key_lot = ml.lot_id.id or False

            # Dans l'unité de l'article, comme le stock : une ligne saisie en
            # douzaines compte ses unités.
            qty = ml.quantity_product_uom

            if dst_internal:
                # Incoming to warehouse — positive
                key = (key_owner, ml.location_dest_id.id, key_product, key_lot)
                qty_map[key] = qty_map.get(key, 0.0) + qty

            if src_internal:
                # Outgoing from warehouse — negative
                key = (key_owner, ml.location_id.id, key_product, key_lot)
                qty_map[key] = qty_map.get(key, 0.0) - qty

        # Drop zero and negative quantities (already consumed), at the
        # article unit's precision: 0.1 + 0.2 - 0.3 kg is an empty position.
        products = self.env["product.product"].browse({k[2] for k in qty_map})
        uoms = {product.id: product.uom_id for product in products}
        result = {}
        for key, qty in qty_map.items():
            uom = uoms[key[2]]
            comparison = uom.compare(qty, 0.0)
            if comparison > 0 or (include_negative and comparison < 0):
                result[key] = uom.round(qty)
        return result

    @api.model
    def _create_snapshot(self, snapshot_date, snapshot_type="monthly"):
        """Populate wms.stock.snapshot for the given date.

        Idempotent **par type** : ne saute une ligne que si une ligne du même
        ``snapshot_type`` existe déjà pour (date, client, emplacement, article,
        lot, société). Le type fait partie de l'identité d'une ligne, en base
        comme ici — les deux listes de colonnes doivent rester identiques, leur
        divergence étant exactement le défaut que TASK-098 corrige. Journalise
        les compteurs créés et sautés.

        :param snapshot_date: date (fields.Date ou chaîne AAAA-MM-JJ)
        :param snapshot_type: 'monthly', 'daily' ou 'manual'
        :return: nombre de lignes réellement créées
        """
        if isinstance(snapshot_date, str):
            snapshot_date = fields.Date.from_string(snapshot_date)

        qty_map = self._compute_qty_at_date(snapshot_date)
        if not qty_map:
            _logger.info("wms_stock_snapshot: no stock found at %s", snapshot_date)
            return 0

        company_id = self.env.company.id
        created = 0
        skipped = 0

        for (owner_id, location_id, product_id, lot_id), qty in qty_map.items():
            # Skip lines without owner (not 3PL-tracked)
            if not owner_id:
                continue

            # Idempotence, type par type (INV-150). Omettre `snapshot_type`
            # faisait conclure « déjà présent » à la vue d'un relevé d'un autre
            # type : la création était sautée en silence, et la méthode
            # retournait created=0 sans rien signaler.
            existing = self.search_count(
                [
                    ("date", "=", snapshot_date),
                    ("owner_id", "=", owner_id),
                    ("location_id", "=", location_id),
                    ("product_id", "=", product_id),
                    ("lot_id", "=", lot_id or False),
                    ("company_id", "=", company_id),
                    ("snapshot_type", "=", snapshot_type),
                ]
            )
            if existing:
                skipped += 1
                continue

            with_snapshot_creation_capability(self).create(
                {
                    "date": snapshot_date,
                    "owner_id": owner_id,
                    "location_id": location_id,
                    "product_id": product_id,
                    "lot_id": lot_id or False,
                    "qty": qty,
                    "snapshot_type": snapshot_type,
                    "company_id": company_id,
                }
            )
            created += 1

        _logger.info(
            "wms_stock_snapshot: date=%s created=%d skipped=%d",
            snapshot_date,
            created,
            skipped,
        )
        return created

    @api.model
    def _wms_check_snapshot_manager(self, refus):
        """Refuser l'appel s'il ne vient ni du serveur, ni d'un gestionnaire.

        Les points d'entrée des tâches planifiées sont publics, donc
        appelables en RPC. ``refus`` porte la raison propre à chacun : le
        type d'exception ne suffit pas à distinguer cette garde d'un refus
        d'ACL, et les tests s'appuient sur le message pour le prouver.
        """
        if self.env.su or self.env.user.has_group("stock.group_stock_manager"):
            return
        raise AccessError(refus)

    @api.model
    def _wms_monthly_snapshot_date(self, today=None):
        """Dernier jour du mois **révolu** — la date que porte le relevé.

        Le relevé de fin de mois est une pièce de facturation : il doit
        porter une date dont le contenu est complet. Calculer la fin du mois
        **courant**, comme le faisait cette méthode, produisait une ligne
        estampillée du 31 octobre portant le stock du 9 — une date dans
        l'avenir par rapport à son propre contenu, et un contrôle de fin de
        mois qui échoue, donc un mois qui passe sans facture.

        Les lignes de contrat déclarent `recurring_invoicing_type` à
        ``post-paid`` : la période qui vient de se clore. Cette borne le dit
        enfin dans le code.
        """
        today = today or self._wms_snapshot_today()
        return today.replace(day=1) - timedelta(days=1)

    @api.model
    def action_run_monthly_snapshot(self):
        """Entry point for the monthly cron.

        Calcule le dernier jour du mois **révolu** (``_wms_monthly_snapshot_date``)
        et appelle ``_create_snapshot``.

        Cette méthode est publique, donc appelable en RPC, et elle détient la
        capacité de création par ``_create_snapshot``. Sans contrôle, elle
        rendait la garde de ``create()`` sans objet : il suffisait de l'appeler
        pour faire écrire des lignes ``monthly`` immuables, datées d'une fin de
        période et calculées sur le stock de l'instant. La même garde que
        la reprise s'applique donc ici — les tâches planifiées tournent en
        ``env.su`` et passent, un appel à distance non habilité est refusé.
        """
        self._wms_check_snapshot_manager(
            _(
                "Seul un gestionnaire de stock peut déclencher le relevé "
                "mensuel : il produit une pièce de facturation."
            )
        )
        for company in self._wms_snapshot_companies():
            snapshot = self.with_company(company)
            last_day = snapshot._wms_monthly_snapshot_date()
            _logger.info(
                "wms_stock_snapshot: monthly cron running for %s (%s)",
                last_day,
                company.name,
            )
            snapshot._create_snapshot(last_day, snapshot_type="monthly")

    @api.model
    def _wms_snapshot_companies(self):
        """Les sociétés à relever : celles des emplacements internes visibles.

        Une tâche planifiée tourne sans sociétés autorisées : ``env.company``
        n'y est que la société principale de son utilisateur, et les autres
        n'auraient jamais de relevé. En superutilisateur, toutes les sociétés
        qui ont un stock ; appelé par un gestionnaire, celles que ses règles
        lui laissent lire.
        """
        locations = self.env["stock.location"].search([("usage", "=", "internal")])
        return locations.company_id.sorted("id") or self.env.company

    @api.model
    def action_run_daily_snapshot(self):
        """Entry point for the daily cron (TASK-019).

        Captures today's stock-at-a-date as ``snapshot_type='daily'`` rows, then
        prunes the daily rows beyond :attr:`DAILY_RETENTION_DAYS`. Each company
        is captured under its own company and local day.
        """
        self._wms_check_snapshot_manager(
            _(
                "Seul un gestionnaire de stock peut déclencher le relevé quotidien : "
                "il écrit des lignes de relevé et purge les plus anciennes."
            )
        )
        created = 0
        for company in self._wms_snapshot_companies():
            snapshot = self.with_company(company)
            today = snapshot._wms_snapshot_today()
            company_created = snapshot._create_snapshot(today, snapshot_type="daily")
            _logger.info(
                "wms_stock_snapshot: daily cron of %s date=%s created=%d",
                company.name,
                today,
                company_created,
            )
            created += company_created
        pruned = self._prune_daily_snapshots()
        _logger.info("wms_stock_snapshot: daily cron pruned=%d", pruned)
        return created

    @api.model
    def _prune_daily_snapshots(self, retention_days=None):
        """Delete ``daily`` rows older than the retention horizon.

        Only ``snapshot_type='daily'`` rows are touched: monthly and manual
        snapshots are billing evidence and are kept forever. Daily rows are
        reproducible from the move history, hence a hard delete.

        :return: number of rows removed
        """
        if retention_days is None:
            retention_days = self.DAILY_RETENTION_DAYS
        limit = self._wms_snapshot_today() - timedelta(days=retention_days)
        stale = self.search(
            [("snapshot_type", "=", "daily"), ("date", "<", limit)]
        )
        count = len(stale)
        stale.unlink()
        _logger.info(
            "wms_stock_snapshot: pruned %d daily rows older than %s", count, limit
        )
        return count

    # Le type d'activité est une donnée, pas un libellé d'interface : créé ici,
    # il n'entre dans aucun catalogue et s'afficherait tel quel dans le fil de
    # discussion. Son nom est donc écrit directement en français. La recherche
    # accepte aussi l'ancien nom anglais pour ne pas créer un doublon sur une
    # base où le type existe déjà.
    ALERTE_DLC = "Alerte DLC"
    ALERTE_DLC_HERITE = "DLC Alert"

    @api.model
    def _dlc_alert_type(self):
        """Récupère ou crée le type d'activité « Alerte DLC »."""
        alert_type = self.env["mail.activity.type"].search(
            [("name", "in", [self.ALERTE_DLC, self.ALERTE_DLC_HERITE])], limit=1
        )
        if not alert_type:
            alert_type = self.env["mail.activity.type"].create(
                {
                    "name": self.ALERTE_DLC,
                    "summary": self.ALERTE_DLC,
                    "category": "default",
                    "res_model": "stock.lot",
                    "delay_count": 0,
                    "delay_unit": "days",
                }
            )
        return alert_type

    @api.model
    def _dlc_responsible_partner(self):
        """Warehouse responsible partner, falling back to the company partner.

        Un contact d'entrepôt partagé peut appartenir à un utilisateur d'une
        autre société : avec des utilisateurs, il ne compte que si l'un d'eux
        est autorisé sur la société courante."""
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        partner = warehouse.partner_id
        if partner and (not partner.user_ids or self._dlc_company_partners(partner)):
            return partner
        return self.env.company.partner_id

    @api.model
    def _wms_internal_partners(self, partners):
        """Les contacts d'utilisateurs internes actifs, et d'eux seuls.

        L'alerte DLC signale les lots de tous les clients : elle ne part ni à
        un contact sans utilisateur, ni à un contact du portail, ni à un
        contact qu'un utilisateur du portail partage avec un utilisateur
        interne.
        """
        # Lus en superutilisateur, et sur les seuls utilisateurs actifs quel que
        # soit le contexte : un utilisateur du portail que l'appelant ne peut
        # pas lire ne doit pas faire passer son contact pour interne.
        internal = partners.sudo().with_context(active_test=True).filtered(
            lambda partner: partner.user_ids
            and not any(user.share for user in partner.user_ids)
        )
        return partners.browse(internal.ids)

    @api.model
    def _dlc_configured_recipients(self):
        """Les destinataires réglés de l'alerte DLC, réduits aux contacts internes.

        Un contact externe trouvé dans la valeur enregistrée (posée à la main,
        ou dont l'utilisateur a changé depuis) est écarté et journalisé.
        """
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(self.DLC_RECIPIENTS_PARAM, "")
            or ""
        )
        ids = [
            int(tok)
            for tok in raw.replace(";", ",").split(",")
            if tok.strip().isdigit()
        ]
        partners = self.env["res.partner"].browse(ids).exists()
        internal = self._wms_internal_partners(partners)
        skipped = partners - internal
        if skipped:
            # En superutilisateur : le nom d'un contact d'une autre société
            # reste lisible au journal.
            _logger.warning(
                "wms_stock_snapshot: expiry alert not sent to %s, who are not "
                "contacts of internal users only",
                ", ".join(skipped.sudo().mapped("display_name")),
            )
        return internal

    @api.model
    def _dlc_company_partners(self, partners):
        """Ceux des contacts dont tous les utilisateurs actifs sont autorisés
        sur la société courante (``env.company``) : seuls à lire l'alerte de
        ses lots ; un contact partagé avec un utilisateur d'une autre société
        en est exclu. Les autres sont journalisés."""
        company = self.env.company
        allowed = partners.sudo().with_context(active_test=True).filtered(
            lambda partner: partner.user_ids
            and all(company in user.company_ids for user in partner.user_ids)
        )
        allowed = partners.browse(allowed.ids)
        if partners - allowed:
            _logger.info(
                "wms_stock_snapshot: expiry alert of %s not sent to %s, who are "
                "not allowed on this company",
                company.name,
                ", ".join((partners - allowed).sudo().mapped("display_name")),
            )
        return allowed

    @api.model
    def _dlc_alert_days(self):
        """Seuil de l'alerte DLC en jours ; illisible, nul ou au-delà de dix ans,
        le seuil livré."""
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(self.DLC_DAYS_PARAM, "")
        )
        try:
            days = int(str(raw).strip())
        except (TypeError, ValueError):
            return self.DEFAULT_DLC_DAYS
        return days if 0 < days <= self.MAX_DLC_DAYS else self.DEFAULT_DLC_DAYS

    @api.model
    def _dlc_alert_lines(self, domain=None):
        """Les lignes de lot alertées : seule sélection de l'alerte DLC.

        Lignes des palettes en stock (reçues et rangées : ni annoncées, ni
        expédiées, ni épuisées, ni annulées) dont la DLC précède strictement
        le jour J + seuil réglé, périmées comprises. La date lue
        est ``wms.pallet.lot.expiry_date``, jamais ``stock.lot.expiration_date``.
        La tâche planifiée et le rapport du tableau de bord la partagent ;
        ``domain`` restreint la sélection (le rapport la limite à un client).
        """
        horizon = self._wms_snapshot_today() + timedelta(days=self._dlc_alert_days())
        return self.env["wms.pallet.lot"].search(
            [
                ("expiry_date", "!=", False),
                ("expiry_date", "<", horizon),
                ("pallet_id.state", "=", "stored"),
                *(domain or []),
            ],
            order="expiry_date, lot_id",
        )

    @api.model
    def action_run_dlc_alert(self):
        """Entry point for the daily DLC cron.

        Alerts the lots of ``_dlc_alert_lines`` (pallets still in stock, expiry
        date within the configured threshold). For each lot without an open
        DLC Alert activity, and whose activity was not already handled for the
        same expiry date, schedules a mail.activity for the warehouse
        responsible AND emails the recipients set in the Inventory settings —
        the warehouse responsible when none is set — through the
        ``mail_template_dlc_alert`` template (TASK-019): the email leaves only
        with a new activity. Then runs the missing traceability check of
        ``wms_pallet``, whose own cron is switched off.

        A cron sees the lots of every company: each company alerts its own
        lots, to its own warehouse responsible and to the configured
        recipients allowed on it.
        """
        self._wms_check_snapshot_manager(
            _(
                "Seul un gestionnaire de stock peut déclencher l'alerte "
                "de péremption : elle écrit à des tiers et crée des activités."
            )
        )
        lines = self._dlc_alert_lines().filtered("lot_id")
        for company, company_lines in lines.grouped(
            lambda line: line.pallet_id.company_id
        ).items():
            self.with_company(company)._wms_run_company_dlc_alert(company_lines)
        self.env["wms.pallet"]._cron_missing_traceability_alert()

    @api.model
    def _wms_run_company_dlc_alert(self, lines):
        """L'alerte DLC des lignes ``lines``, toutes de la société courante.

        Un lot sans société (article partagé) peut être en stock chez
        plusieurs : la DLC alertée et l'activité ouverte se lisent pour la
        société courante (``stock.lot._wms_dlc_alert_of``), et chacune alerte
        le sien.
        """
        company = self.env.company
        # La DLC d'un lot est la plus proche de ses lignes alertées.
        expiry_by_lot = {}
        for line in lines:
            expiry_by_lot.setdefault(line.lot_id, line.expiry_date)
        alert_type = self._dlc_alert_type()
        open_activities = self.env["mail.activity"].search(
            [
                ("res_model", "=", "stock.lot"),
                ("res_id", "in", lines.lot_id.ids),
                ("activity_type_id", "=", alert_type.id),
            ]
        )
        responsible_partner = self._dlc_responsible_partner()
        responsible_user = responsible_partner.user_ids.filtered(
            lambda user: self.env.company in user.company_ids
        )[:1]
        # Le courriel part aux destinataires réglés autorisés sur la société ;
        # sans réglage valable, au responsable d'entrepôt comme avant.
        # L'activité garde ce responsable.
        recipients = (
            self._dlc_company_partners(self._dlc_configured_recipients())
            or responsible_partner
        )
        template = self.env.ref("wms_stock_snapshot.mail_template_dlc_alert")
        days = self._dlc_alert_days()

        created = 0
        skipped = 0
        for lot, expiry in expiry_by_lot.items():
            # Une activité ouverte de la société, ou déjà posée par elle pour
            # cette même DLC : rien. L'échéance de l'activité se reporte ; la
            # DLC alertée, notée sur le lot, non.
            alert = lot._wms_dlc_alert_of(company)
            open_activity = lot._wms_dlc_open_activity(company, open_activities)
            if open_activity:
                # Activité ouverte avant que la DLC alertée soit notée.
                if not alert.get("expiry") or not alert.get("activity"):
                    lot._wms_dlc_note_alert(
                        company, alert.get("expiry") or expiry, open_activity
                    )
                skipped += 1
                continue
            if alert.get("expiry") == fields.Date.to_string(expiry):
                skipped += 1
                continue

            activity = lot.activity_schedule(
                activity_type_id=alert_type.id,
                summary=_(
                    "DLC: %(lot)s expire le %(date)s",
                    lot=lot.name,
                    date=format_date(self.env, expiry),
                ),
                date_deadline=expiry,
                user_id=responsible_user.id if responsible_user else self.env.uid,
            )
            lot._wms_dlc_note_alert(company, expiry, activity)
            # Le courriel dit la DLC de l'activité, le seuil réglé et la
            # société qui alerte, pas celle de l'utilisateur de la tâche.
            template.with_context(
                wms_dlc_expiry=expiry,
                wms_dlc_days=days,
                wms_dlc_company_name=company.name,
            ).send_mail(
                lot.id,
                email_values={
                    "recipient_ids": [(4, partner.id) for partner in recipients]
                },
            )
            created += 1

        _logger.info(
            "wms_stock_snapshot: DLC cron of %s created=%d skipped=%d "
            "(already alerted)",
            self.env.company.name,
            created,
            skipped,
        )

    @api.model
    def _wms_disable_pallet_traceability_cron(self):
        """L'alerte DLC lance le contrôle de traçabilité : sa tâche propre s'arrête.

        L'enregistrement de ``wms_pallet`` est en noupdate : sa donnée ne le
        désactiverait pas sur une base existante. Appelé à chaque installation
        et mise à jour de ce module.
        """
        cron = self.env.ref(
            "wms_pallet.ir_cron_missing_traceability_alert", raise_if_not_found=False
        )
        if cron and cron.active:
            cron.active = False

    # ── Threshold alert (TASK-019) ───────────────────────────────────────

    @api.model
    def _alert_recipients(self):
        """Direction + Commercial recipients of the threshold alert.

        Resolved from the system parameter ``wms_stock_snapshot.alert_recipient_ids``
        (comma-separated ``res.partner`` ids); when unset or empty, the company
        partner receives the alert so that it is never silently dropped.

        Le réglage est commun aux sociétés : un contact dont un utilisateur
        n'est pas autorisé sur la société courante ne reçoit pas son alerte,
        qui nomme ses clients ; il est journalisé.
        """
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(self.ALERT_RECIPIENTS_PARAM, "")
            or ""
        )
        ids = [int(tok) for tok in raw.replace(";", ",").split(",") if tok.strip().isdigit()]
        partners = self.env["res.partner"].browse(ids).exists()
        company = self.env.company
        allowed = partners.sudo().with_context(active_test=True).filtered(
            lambda partner: all(company in user.company_ids for user in partner.user_ids)
        )
        allowed = partners.browse(allowed.ids)
        if partners - allowed:
            _logger.info(
                "wms_stock_snapshot: threshold alert of %s not sent to %s, who are "
                "not allowed on this company",
                company.name,
                ", ".join((partners - allowed).sudo().mapped("display_name")),
            )
        return allowed or company.partner_id

    @api.model
    def _forfait_thresholds(self):
        """Map owner → ``forfait_threshold`` for the running forfait contracts.

        Read-only, soft dependency on ``wms_3pl_billing``: when
        ``wms.tariff.config`` is not in the registry the alert is skipped.
        Only forfait tariffs with a positive threshold on a live contract of
        the current company count; an owner with several such contracts keeps
        the first one (contract order), which is logged.
        """
        if "wms.tariff.config" not in self.env:
            _logger.info(
                "wms_stock_snapshot: threshold alert skipped, "
                "wms.tariff.config is not in the registry"
            )
            return {}
        today = self._wms_snapshot_today()
        # The version in force today: a draft, or a version validated for a
        # later month, is not the contract's threshold yet.
        configs = self.env["wms.tariff.config"]._wms_in_force(
            [
                ("tariff_model", "=", "forfait"),
                ("contract_id.company_id", "=", self.env.company.id),
                "|",
                ("contract_id.date_end", "=", False),
                ("contract_id.date_end", ">=", today),
            ],
            today,
        ).filtered(lambda config: config.forfait_threshold > 0)
        thresholds = {}
        for config in configs:
            owner = config.contract_id.partner_id
            if not owner:
                continue
            if owner in thresholds:
                _logger.info(
                    "wms_stock_snapshot: owner %s has several forfait contracts, "
                    "threshold of contract %s kept",
                    owner.display_name,
                    config.contract_id.display_name,
                )
                continue
            thresholds[owner] = config.forfait_threshold
        return thresholds

    @api.model
    def _active_pallet_count(self, owner):
        """Pallets currently stored for ``owner``.

        Uses ``wms.pallet`` in state ``stored`` when the pallet module is
        installed — the same definition as ``wms_forfait_overrun`` — and falls
        back to the on-hand quantity computed from the move history otherwise.
        """
        if "wms.pallet" in self.env:
            return self.env["wms.pallet"].search_count(
                [
                    ("owner_id", "=", owner.id),
                    ("company_id", "=", self.env.company.id),
                    ("state", "=", "stored"),
                ]
            )
        qty_map = self._compute_qty_at_date(
            self._wms_snapshot_today(), owner_id=owner.id
        )
        return sum(qty_map.values())

    @api.model
    def action_run_threshold_alert(self):
        """Entry point for the daily threshold cron.

        For every owner whose stored pallets exceed the contract
        ``forfait_threshold``, email the Direction + Commercial recipients via
        ``mail_template_threshold_alert``. One alert per owner per company per
        day: the ``wms_stock_snapshot.threshold_alert_log`` parameter records
        the last alert date per ``<company>-<owner>``.

        Une tâche planifiée tourne sans sociétés autorisées : chaque société
        qui a des forfaits est passée en revue sous elle-même, avec son jour
        local, ses destinataires et son nom dans le courriel.

        :return: number of alerts sent
        """
        self._wms_check_snapshot_manager(
            _(
                "Seul un gestionnaire de stock peut déclencher l'alerte "
                "de seuil : elle écrit à la direction et au commercial."
            )
        )
        if "wms.tariff.config" not in self.env:
            self._forfait_thresholds()  # journalise le saut
            return 0
        params = self.env["ir.config_parameter"].sudo()
        try:
            log = json.loads(params.get_str(self.THRESHOLD_ALERT_LOG_PARAM, "{}") or "{}")
        except ValueError:
            log = {}
        companies = (
            self.env["wms.tariff.config"]
            .search([("tariff_model", "=", "forfait")])
            .contract_id.company_id.sorted("id")
        )
        sent = 0
        todays = set()
        for company in companies:
            alert = self.with_company(company)
            today = fields.Date.to_string(alert._wms_snapshot_today())
            todays.add(today)
            sent += alert._wms_run_company_threshold_alert(log, today)
        if not todays:
            return 0
        # Seules les alertes du jour servent encore.
        log = {key: day for key, day in log.items() if day in todays}
        params.set_str(self.THRESHOLD_ALERT_LOG_PARAM, json.dumps(log))
        _logger.info("wms_stock_snapshot: threshold alert sent=%d", sent)
        return sent

    @api.model
    def _wms_run_company_threshold_alert(self, log, today):
        """L'alerte de seuil de la société courante ; note les envois dans ``log``."""
        thresholds = self._forfait_thresholds()
        if not thresholds:
            return 0
        company = self.env.company
        template = self.env.ref("wms_stock_snapshot.mail_template_threshold_alert")
        recipient_cmds = [(4, partner.id) for partner in self._alert_recipients()]
        sent = 0
        for owner, threshold in thresholds.items():
            key = f"{company.id}-{owner.id}"
            count = self._active_pallet_count(owner)
            if count <= threshold or log.get(key) == today:
                continue
            template.with_context(
                wms_pallet_count=count, wms_threshold=threshold
            ).send_mail(owner.id, email_values={"recipient_ids": recipient_cmds})
            log[key] = today
            sent += 1
        return sent
