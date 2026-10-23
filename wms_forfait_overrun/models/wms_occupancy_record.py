# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import logging
import math
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.wms_3pl_billing.models.wms_billing_stock_basis import (
    WMS_PALLET_GONE_STATES,
)

_logger = logging.getLogger(__name__)


class WmsOccupancyRecord(models.Model):
    """Relevé horaire d'Occupation en positions palettes, par client.

    Chaque relevé est une observation figée dans le temps : le seuil
    contractuel (``threshold``), le dépassement calculé (``overrun_count``)
    et l'identité des palettes en surplus (``overrun_pallet_ids``,
    ``surplus_declared_value``) sont **figés au moment du relevé** et ne
    doivent jamais être recalculés après coup — c'est pourquoi ce ne sont
    pas des champs ``compute`` avec ``@api.depends`` : un tel champ se
    recalculerait dès que ``wms.tariff.config.forfait_threshold`` ou
    l'occupation réelle changent, ce qui réécrirait l'histoire (INV-024,
    INV-069). Ils sont dérivés une fois, en Python, au moment de la
    création (:meth:`create`), puis gelés par le blocage de :meth:`write`
    (INV-028).

    Exemple du problème que ce modèle résout : un client au forfait de
    1 000 palettes passant par 800 → 980 → 1 500 → 900 en cours de mois
    verrait un moteur basé sur le seul stock final conclure, à tort, à
    l'absence de tout dépassement. Cette série temporelle rend le pic de
    semaine 3 visible et exploitable par TASK-057.

    Cette tâche **observe** — elle ne facture rien. La machine à états
    24 h/48 h et la facturation du dépassement sont TASK-057.
    """

    _name = "wms.occupancy.record"
    _description = "Relevé d'Occupation forfaitaire"
    _order = "record_datetime desc, owner_id"
    _check_company_auto = True

    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client",
        required=True,
        index=True,
        readonly=True,
        help="Client (owner) dont l'occupation est mesurée.",
    )
    contract_id = fields.Many2one(
        comodel_name="contract.contract",
        check_company=True,
        string="Contrat",
        required=True,
        index=True,
        readonly=True,
        help="Contrat au forfait en vigueur au moment du relevé.",
    )
    record_datetime = fields.Datetime(
        string="Date/heure du relevé",
        required=True,
        index=True,
        readonly=True,
    )
    # Un relevé est un instantané de l'heure : une journée en compte vingt-
    # quatre, qui ne s'additionnent pas. Graphe, regroupements et tableau
    # croisé en montrent la moyenne.
    pallet_count = fields.Integer(
        string="Occupation constatée (palettes)",
        required=True,
        readonly=True,
        aggregator="avg",
        help="Nombre de positions palettes en state='stored' pour ce client au "
        "moment du relevé (l'occupation se compte en positions palettes, "
        "jamais en quantités produit).",
    )
    threshold = fields.Float(
        string="Seuil contractuel",
        digits=(10, 2),
        required=True,
        readonly=True,
        aggregator="avg",
        help="Seuil forfaitaire du contrat au moment du relevé. Figé : un "
        "avenant ultérieur au contrat ne réécrit jamais un relevé passé.",
    )
    overrun_count = fields.Integer(
        string="Dépassement (palettes)",
        readonly=True,
        aggregator="avg",
        store=True,
        index=True,
        help="Nombre de palettes au-delà du seuil forfaitaire, figé au moment "
        "du relevé.",
    )
    is_over_threshold = fields.Boolean(
        string="En dépassement",
        readonly=True,
        store=True,
        index=True,
        help="Vrai si et seulement si overrun_count > 0.",
    )
    overrun_pallet_ids = fields.Many2many(
        comodel_name="wms.pallet",
        check_company=True,
        relation="wms_occupancy_record_pallet_rel",
        column1="record_id",
        column2="pallet_id",
        ondelete="restrict",
        string="Palettes en dépassement",
        readonly=True,
        help="Les overrun_count palettes stockées de ce client dont la "
        "reception_datetime est la plus récente — ce sont celles qui ont "
        "fait franchir le seuil (table « Information à historiser »). "
        "Vide sur tout relevé sous le seuil.",
    )
    # ``ondelete='restrict'`` (au lieu de la cascade par défaut d'un
    # many2many) porte INV-068 jusqu'en base : supprimer une palette
    # référencée par un relevé en dépassement effacerait silencieusement la
    # traçabilité du surplus, alors que len(overrun_pallet_ids) doit rester
    # égal à overrun_count sur tout relevé en dépassement, et que
    # ce module se justifie par cette traçabilité même. Le pendant lisible
    # côté utilisateur est wms.pallet.unlink() (models/wms_pallet.py) ; la
    # purge d'un relevé libère à nouveau ses palettes.
    surplus_declared_value = fields.Monetary(
        string="Valeur déclarée du surplus",
        currency_field="currency_id",
        readonly=True,
        aggregator="avg",
        help="Somme des declared_value des palettes en dépassement, figée au "
        "relevé ; une valeur négative compte pour zéro. Une correction "
        "ultérieure de la valeur déclarée d'une palette ne modifie jamais "
        "un relevé passé.",
    )
    currency_id = fields.Many2one(
        comodel_name="res.currency",
        default=lambda self: self.env.company.currency_id,
        required=True,
        readonly=True,
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self.env.company,
        required=True,
        index=True,
        readonly=True,
    )

    # Odoo 19 : la forme liste de tuples de _sql_constraints est ignorée
    # silencieusement ; utiliser models.Constraint (voir CLAUDE.md).
    _owner_hour_company_uniq = models.Constraint(
        "unique(owner_id, record_datetime, company_id)",
        # Le motif technique — un cron rejoué produirait un double relevé —
        # appartient au commentaire, pas au message lu par l'utilisateur.
        "Un relevé d'occupation existe déjà pour ce client à cette heure.",
    )
    _pallet_count_non_negative = models.Constraint(
        "CHECK(pallet_count >= 0)",
        "L'occupation constatée ne peut pas être négative.",
    )
    _threshold_non_negative = models.Constraint(
        "CHECK(threshold >= 0)",
        "Le seuil contractuel ne peut pas être négatif.",
    )
    _overrun_non_negative = models.Constraint(
        "CHECK(overrun_count >= 0)",
        "Le dépassement calculé ne peut pas être négatif.",
    )

    # ── Création (le seul point d'écriture — voir write() ci-dessous) ──────

    @api.model
    def _canonicalize_contract_identity(self, vals):
        contract = (
            self.env["contract.contract"].browse(vals.get("contract_id")).exists()
        )
        if not contract:
            return
        if vals.get("owner_id") != contract.partner_id.id:
            raise ValidationError(_("Le client du relevé doit être celui du contrat."))
        company = contract.company_id or self.env.company
        if vals.get("company_id") and vals["company_id"] != company.id:
            raise ValidationError(_("La société du relevé doit être celle du contrat."))
        if vals.get("currency_id") and vals["currency_id"] != company.currency_id.id:
            raise ValidationError(
                _("La devise du relevé doit être celle de la société du contrat.")
            )
        vals["company_id"] = company.id
        vals["currency_id"] = company.currency_id.id

    @api.model
    def _derive_occupancy_values(self, vals):
        pallet_count = vals.get("pallet_count") or 0
        threshold = vals.get("threshold") or 0.0
        # Positions franchies are integral; round() would hide decimal overruns.
        overrun_count = max(0, math.ceil(pallet_count - threshold))
        vals["overrun_count"] = overrun_count
        vals["is_over_threshold"] = overrun_count > 0
        if overrun_count <= 0:
            vals["overrun_pallet_ids"] = [(5, 0, 0)]
            vals["surplus_declared_value"] = 0.0
        elif "overrun_pallet_ids" not in vals:
            pallets = self._get_owner_stored_pallets(
                vals.get("owner_id"), as_of=vals.get("record_datetime")
            )
            overrun_pallets = pallets[:overrun_count]
            vals["overrun_pallet_ids"] = [(6, 0, overrun_pallets.ids)]
            vals["surplus_declared_value"] = self._surplus_insured_value(
                overrun_pallets, vals
            )

    @api.model
    def _surplus_insured_value(self, overrun_pallets, vals):
        """Somme des valeurs déclarées du surplus, chacune planchée à zéro.

        Une palette stockée avant le contrôle de wms_pallet peut porter une
        valeur négative : elle reste dans le dépassement (compte, identité,
        heures), mais n'est jamais assurée en négatif ni ne réduit la valeur
        des autres palettes. Plancher par palette, jamais après la somme.
        """
        negative = overrun_pallets.filtered(lambda pallet: pallet.declared_value < 0)
        if negative:
            _logger.warning(
                "wms_forfait_overrun: relevé du client id=%s à %s — palettes "
                "à valeur déclarée négative comptées pour zéro dans la valeur "
                "du surplus : %s",
                vals.get("owner_id"),
                vals.get("record_datetime"),
                ", ".join(negative.mapped("name")),
            )
        return sum(
            max(pallet.declared_value, 0.0) for pallet in overrun_pallets
        )

    @api.model_create_multi
    def create(self, vals_list):
        """Canonicalize identity and derive immutable occupancy evidence."""
        for vals in vals_list:
            self._canonicalize_contract_identity(vals)
            self._derive_occupancy_values(vals)
        return super().create(vals_list)

    def write(self, vals):
        """INV-028 : un relevé n'est jamais modifié après création.

        C'est une donnée d'observation, pas un état métier — l'historique
        fait foi. Seule la purge (unlink, hors de la période de
        conservation) peut le faire disparaître.

        Une écriture à ``vals`` vide ne modifie rien : elle est laissée
        passer, sans quoi des écritures purement techniques (assistant de
        fusion de partenaires, recalcul d'un champ stocké lors d'une montée
        de version) échoueraient sur un relevé sans qu'aucune donnée ne
        soit en cause. INV-028 reste pleinement satisfaite.
        """
        if not vals:
            return super().write(vals)
        raise UserError(
            _(
                "Un relevé d'occupation est immuable après création : "
                "l'historique fait foi, aucune correction rétroactive "
                "n'est permise. Seule la purge au-delà de la période de "
                "conservation peut le supprimer.")
        )

    # ── Lecture des données sources (owner, contrat, palettes) ─────────────

    @api.model
    def _get_owner_stored_pallets(self, owner_id, as_of=None):
        """Palettes de ce client présentes dans le dépôt, triées.

        Sans ``as_of`` : les palettes en position 'stored'.

        :param as_of: si fourni, les palettes présentes à cette date-heure :
            reçues au plus tard à ``as_of`` et pas encore sorties, c'est-à-dire
            'stored', ou expédiées / épuisées après ``as_of``
            (``wms_exit_datetime``, posée par ``wms_3pl_billing`` à la sortie
            et effacée au retour en stock). Le relevé horaire comme le
            rattrapage passent par là. Une palette en brouillon ou annulée n'a
            jamais occupé de place et n'est jamais comptée.

        Le tri (reception_datetime desc, id desc) porte la règle de
        sélection du surplus : les dernières entrées sont celles qui font
        franchir le seuil. Le départage par id à seconde égale rend la
        sélection déterministe.
        """
        domain = [
            ("owner_id", "=", owner_id),
            ("company_id", "=", self.env.company.id),
        ]
        if as_of:
            domain += [
                ("reception_datetime", "<=", as_of),
                "|",
                ("state", "=", "stored"),
                "&",
                ("state", "in", WMS_PALLET_GONE_STATES),
                ("wms_exit_datetime", ">", as_of),
            ]
        else:
            domain.append(("state", "=", "stored"))
        return self.env["wms.pallet"].search(
            domain, order="reception_datetime desc, id desc"
        )

    @api.model
    def _get_forfait_threshold(self, contract, day):
        """Seuil de la version forfaitaire en vigueur le jour ``day``."""
        tariff = self.env["wms.tariff.config"]._wms_in_force(
            [("contract_id", "=", contract.id), ("tariff_model", "=", "forfait")],
            day,
        )
        return tariff.forfait_threshold if tariff else 0.0

    @api.model
    def _wms_business_day_of(self, timestamp):
        """Jour métier auquel rattacher ``timestamp`` pour la couverture contractuelle.

        Le jour métier de ``self.env.company``, celui des bornes du mois
        facturé (``wms.billing.stock.basis._wms_business_date``, fuseau
        ``wms.stock.snapshot._wms_snapshot_tz``) : en jours UTC, dans un
        fuseau en avance sur UTC, la première heure locale du premier jour
        d'un contrat n'était pas couverte et celle du lendemain de sa fin
        l'était encore.

        Point d'extension (INV-135, TASK-085) : ``wms_audit_config`` la
        surcharge pour router la coupure de jour par
        ``res.company.wms_business_day`` (fuseau de clôture, celui que
        ``_wms_snapshot_tz`` prend aussi avec ce module) — sans modifier
        aucune règle de couverture.
        """
        return self.env["wms.billing.stock.basis"]._wms_business_date(timestamp)

    @api.model
    def _contract_covers_datetime(self, contract, record_datetime):
        """Le contrat couvre-t-il l'heure de ce relevé ?

        ``active`` ne suffit pas : ``contract_termination`` écrit
        ``is_terminated = True`` **sans** désarchiver le contrat, et
        ``contract.contract.date_end`` peut être dépassée sans que
        ``active`` change. Un relevé produit hors période contractuelle
        serait facturé par TASK-057 alors qu'aucun contrat ne le couvre.

        La comparaison se fait vis-à-vis de ``record_datetime`` et non de
        « maintenant », pour que le rattrapage reste correct : il
        reconstruit des heures passées, qui doivent être acceptées si le
        contrat les couvrait à l'époque.

        Les bornes sont celles de la facturation
        (``contract.contract._wms_billing_bounds`` : ``wms_date_start`` /
        ``wms_date_end``, raccourcies par ``terminate_date``), jamais les
        dates OCA : la règle « un contrat de facturation actif à la fois »
        porte sur ces bornes, et deux contrats successifs pour elle seraient
        sinon ambigus ici.

        Un contrat résilié sans aucune date connue (ni ``terminate_date``,
        ni ``wms_date_end``) est considéré comme clos : mieux vaut ne rien
        observer que produire une base de facturation hors contrat.
        """
        if isinstance(record_datetime, str):
            record_datetime = fields.Datetime.from_string(record_datetime)
        # Le jour métier de la société du contrat, comme les bornes du mois.
        day = self.with_company(
            contract.company_id or self.env.company
        )._wms_business_day_of(record_datetime)

        date_start, date_end = self.env["contract.contract"]._wms_billing_bounds(
            contract
        )
        if date_start and day < date_start:
            return False
        if (
            date_end is None
            and "is_terminated" in contract._fields
            and contract.is_terminated
        ):
            return False
        return not (date_end and day > date_end)

    @api.model
    def _get_forfait_contracts(self, as_of=None):
        """Contrats actifs porteurs d'une configuration tarifaire au forfait.

        Un client sans contrat au forfait ne produit aucun relevé — cas
        limite explicitement attendu, pas une erreur.

        :param as_of: si fourni, ne retourne que les contrats couvrant
            cette date-heure (voir :meth:`_contract_covers_datetime`).
        """
        contracts = self.env["contract.contract"].search(
            [
                ("active", "=", True),
                # Un brouillon n'est en vigueur nulle part : sans version
                # validée, le seuil serait nul et toute palette en surplus.
                (
                    "wms_tariff_config_ids",
                    "any",
                    [
                        ("tariff_model", "=", "forfait"),
                        ("validation_state", "=", "validated"),
                    ],
                ),
            ]
        )
        if as_of is None:
            return contracts
        return contracts.filtered(lambda c: self._contract_covers_datetime(c, as_of))

    # ── Création idempotente d'un relevé ────────────────────────────────────

    @api.model
    def _check_single_forfait_contract(self, owner, company, record_datetime):
        overlapping = self._get_forfait_contracts(as_of=record_datetime).filtered(
            lambda candidate: (
                candidate.partner_id == owner
                and (candidate.company_id or self.env.company) == company
            )
        )
        if len(overlapping) > 1:
            raise UserError(
                _(
                    "Le client %(owner)s possède plusieurs contrats au forfait "
                    "actifs à %(datetime)s dans la société %(company)s : %(contracts)s. "
                    "Aucun relevé n'est créé tant que cette ambiguïté n'est pas corrigée.",
                    owner=owner.display_name,
                    datetime=record_datetime,
                    company=company.display_name,
                    contracts=", ".join(overlapping.mapped("display_name")),
                )
            )

    @api.model
    def _occupancy_reading_values(self, owner, contract, record_datetime, pallets):
        company = contract.company_id or self.env.company
        return {
            "owner_id": owner.id,
            "contract_id": contract.id,
            "record_datetime": record_datetime,
            "pallet_count": len(pallets),
            "threshold": self._get_forfait_threshold(
                contract,
                self.with_company(company)._wms_business_day_of(
                    fields.Datetime.to_datetime(record_datetime)
                ),
            ),
            "company_id": company.id,
            "currency_id": company.currency_id.id,
        }

    @api.model
    def _ensure_reading(self, owner, contract, record_datetime):
        """Create one idempotent reading while its contract covers the hour."""
        if not self._contract_covers_datetime(contract, record_datetime):
            return self.browse()
        company = contract.company_id or self.env.company
        self._check_single_forfait_contract(owner, company, record_datetime)
        # Elevation is limited to one immutable reading in the contract company.
        internal = (
            self.sudo().with_company(company).with_context(_wms_internal_occupancy=True)
        )
        existing = internal.search_count(
            [
                ("owner_id", "=", owner.id),
                ("record_datetime", "=", record_datetime),
                ("company_id", "=", company.id),
            ]
        )
        if existing:
            return self.browse()
        pallets = internal._get_owner_stored_pallets(owner.id, as_of=record_datetime)
        return internal.create(
            internal._occupancy_reading_values(
                owner, contract, record_datetime, pallets
            )
        )

    # ── Cron horaire ─────────────────────────────────────────────────────

    @api.model
    def _cron_generate_occupancy(self):
        """Point d'entrée du cron horaire ``wms_occupancy_cron``.

        Fréquence horaire justifiée par les paliers de 24 h et 48 h du
        dépassement : un relevé quotidien rendrait les deux indiscernables à un
        relevé près.

        Chaque contrat est isolé dans son propre savepoint : une exception
        sur un seul contrat annulerait sinon la transaction du cron
        entière, donc l'heure courante pour **tous** les clients — c'est le
        failure_mode n°1 de la tâche (trou dans la série → dépassement non
        détecté, donc non facturé). Le trou résiduel d'un contrat en échec
        reste détectable par :meth:`_check_series_continuity` et comblable
        par :meth:`action_backfill_occupancy`.
        """
        now = fields.Datetime.now().replace(minute=0, second=0, microsecond=0)
        contracts = self._get_forfait_contracts(as_of=now)
        created = 0
        failed = 0
        for contract in contracts:
            owner = contract.partner_id
            if not owner:
                _logger.warning(
                    "wms_forfait_overrun: contrat au forfait %s (id=%s) sans "
                    "partner_id — aucun client à observer, contrat ignoré",
                    contract.display_name,
                    contract.id,
                )
                continue
            try:
                # savepoint « flushing » : en cas d'échec, seul ce contrat
                # est annulé, cache et écritures en attente compris.
                with self.env.cr.savepoint():
                    reading = self._ensure_reading(owner, contract, now)
            except Exception:
                failed += 1
                _logger.exception(
                    "wms_forfait_overrun: échec du relevé de %s pour le "
                    "contrat %s (id=%s), client %s (id=%s) — les autres "
                    "contrats de cette heure ne sont pas affectés ; le trou "
                    "est comblable par action_backfill_occupancy",
                    now,
                    contract.display_name,
                    contract.id,
                    owner.display_name,
                    owner.id,
                )
                continue
            if reading:
                created += 1
        log = _logger.warning if failed else _logger.info
        log(
            "wms_forfait_overrun: cron horaire — %d relevé(s) créé(s), "
            "%d échec(s) sur %d contrat(s) au forfait en vigueur",
            created,
            failed,
            len(contracts),
        )
        return created

    # ── Contrôle de continuité de la série (INV-027) ─────────────────────

    @api.model
    def _check_series_continuity(
        self, owner_id, date_start, date_end, contract_id=None
    ):
        """Return covered contract hours missing from an occupancy series.

        Refuse une borne de fin dans l'avenir. Sans cette garde, la méthode
        parcourait heure par heure jusqu'à une fin non advenue et déclarait
        manquantes des heures que le relevé horaire ne pouvait pas encore
        avoir produites. L'exception remontait jusqu'au
        ``except Exception`` de la facturation, qui l'avalait en incrémentant
        un compteur d'erreurs : le client au forfait n'avait pas une facture
        fausse, il n'avait **pas de facture du tout**.

        Depuis que la facturation vise le mois révolu, le chemin normal ne
        peut plus atteindre ce cas. La garde reste, pour qu'une reprise
        manuelle ou une borne mal saisie se signale au lieu de se déguiser
        en trou de données.
        """
        if isinstance(date_start, str):
            date_start = fields.Datetime.from_string(date_start)
        if isinstance(date_end, str):
            date_end = fields.Datetime.from_string(date_end)
        start = date_start.replace(minute=0, second=0, microsecond=0)
        end = date_end.replace(minute=0, second=0, microsecond=0)
        maintenant = fields.Datetime.now().replace(
            minute=0, second=0, microsecond=0
        )
        if end > maintenant:
            raise UserError(
                _(
                    "La continuité de la série horaire ne peut pas être "
                    "vérifiée jusqu'au %(fin)s : cette heure n'est pas "
                    "advenue. Les heures à venir ne sont pas un trou de "
                    "données."
                )
                % {"fin": end}
            )

        if contract_id:
            contract = self.env["contract.contract"].browse(contract_id).exists()
            contracts = contract.filtered(lambda c: c.partner_id.id == owner_id)
        else:
            contracts = self._get_forfait_contracts().filtered(
                lambda c: c.partner_id.id == owner_id
            )
        if not contracts:
            return []

        present = set(
            self._get_occupancy_series(
                owner_id, start, end, contract_id=contract_id
            ).mapped("record_datetime")
        )
        missing = []
        hour = start
        while hour <= end:
            if hour not in present and any(
                self._contract_covers_datetime(contract, hour) for contract in contracts
            ):
                missing.append(hour)
            hour += timedelta(hours=1)
        return missing

    # ── Rattrapage ───────────────────────────────────────────────────────

    @api.model
    def action_backfill_occupancy(self, date_start, date_end, owner_ids=None):
        """Reconstruit la série horaire manquante sur [date_start, date_end].

        L'occupation à une heure H passée compte les palettes reçues au plus
        tard à H et pas encore sorties à H : 'stored', ou expédiées /
        épuisées après H d'après leur date de sortie
        (``wms_exit_datetime``), voir :meth:`_get_owner_stored_pallets`.
        Une expédition survenue entre H et le rattrapage ne fait donc pas
        disparaître la palette de l'heure H. Limite : une palette sortie puis
        revenue en stock perd sa date de sortie et compte aussi pour les
        heures de son absence. Le seuil est celui de la version tarifaire en
        vigueur le jour métier de H (:meth:`_get_forfait_threshold`).

        :param date_start: datetime (ou chaîne) de début, inclus.
        :param date_end: datetime (ou chaîne) de fin, inclus.
        :param owner_ids: liste optionnelle d'ids res.partner pour limiter
            le rattrapage à certains clients.
        :return: nombre de relevés créés.
        """
        if not self.env.su:
            raise AccessError(
                _("Seul le service système peut reconstruire les relevés d'occupation.")
            )
        if isinstance(date_start, str):
            date_start = fields.Datetime.from_string(date_start)
        if isinstance(date_end, str):
            date_end = fields.Datetime.from_string(date_end)

        start = date_start.replace(minute=0, second=0, microsecond=0)
        end = date_end.replace(minute=0, second=0, microsecond=0)

        contracts = self._get_forfait_contracts()
        if owner_ids:
            contracts = contracts.filtered(lambda c: c.partner_id.id in owner_ids)

        created = 0
        hour = start
        while hour <= end:
            for contract in contracts:
                owner = contract.partner_id
                if not owner:
                    continue
                reading = self._ensure_reading(owner, contract, hour)
                if reading:
                    created += 1
            hour += timedelta(hours=1)

        _logger.info(
            "wms_forfait_overrun: rattrapage %s → %s — %d relevé(s) créé(s)",
            start,
            end,
            created,
        )
        return created

    # ── Interface consommée par TASK-057 ────────────────────────────────

    @api.model
    def _get_occupancy_series(self, owner_id, date_start, date_end, contract_id=None):
        """Série ordonnée d'Occupation d'un client sur une période.

        C'est l'interface que TASK-057 consomme pour dérouler la machine à
        états 24 h/48 h. Contrat : recordset ``wms.occupancy.record`` trié
        par ``record_datetime`` croissant, borné inclusivement.
        """
        if isinstance(date_start, str):
            date_start = fields.Datetime.from_string(date_start)
        if isinstance(date_end, str):
            date_end = fields.Datetime.from_string(date_end)
        domain = [
            ("owner_id", "=", owner_id),
            ("record_datetime", ">=", date_start),
            ("record_datetime", "<=", date_end),
        ]
        if contract_id:
            domain.append(("contract_id", "=", contract_id))
            contract = self.env["contract.contract"].browse(contract_id)
            domain.append(("company_id", "=", contract.company_id.id))
        return self.search(domain, order="record_datetime asc")

    # ── Purge configurable ───────────────────────────────────────────────

    @api.model
    def _get_retention_months(self):
        """Durée de conservation en mois, configurable via ir.config_parameter.

        Clé ``wms_forfait_overrun.retention_months``. Défaut 24 mois, à
        confirmer avec l'exploitant (voir Open Questions de TASK-056) ; la durée est
        un paramètre pour rester ajustable sans nouvelle livraison.

        Une valeur invalide (non entière, nulle ou négative) retombe sur le
        défaut, mais jamais en silence : une purge qui ne fait pas ce que
        l'exploitant croit avoir paramétré doit laisser une trace.
        """
        default_months = 24
        icp = self.env["ir.config_parameter"].sudo()
        raw = icp.get_str(
            "wms_forfait_overrun.retention_months", default=str(default_months)
        )
        try:
            months = int(raw)
        except (TypeError, ValueError):
            _logger.warning(
                "wms_forfait_overrun: paramètre wms_forfait_overrun."
                "retention_months invalide (%r, entier attendu) — repli sur "
                "%d mois",
                raw,
                default_months,
            )
            return default_months
        if months <= 0:
            _logger.warning(
                "wms_forfait_overrun: paramètre wms_forfait_overrun."
                "retention_months invalide (%r, une durée de conservation "
                "doit être strictement positive) — repli sur %d mois",
                raw,
                default_months,
            )
            return default_months
        return months

    @api.model
    def _cron_purge_occupancy_records(self, retention_months=None):
        """Supprime les relevés antérieurs à la période de conservation.

        Un relevé dans la période de conservation n'est jamais supprimé
        (cas limite explicitement testé). C'est la seule opération
        autorisée à faire disparaître un relevé (INV-069).
        """
        months = (
            retention_months
            if retention_months is not None
            else self._get_retention_months()
        )
        cutoff = fields.Datetime.now() - relativedelta(months=months)
        # Retention is a private cron operation. Elevation is limited to the
        # immutable evidence selected by the configured cutoff.
        old = (
            self.sudo()
            .with_context(_wms_internal_occupancy=True)
            .search([("record_datetime", "<", cutoff)])
        )
        count = len(old)
        if old:
            old.unlink()
        _logger.info(
            "wms_forfait_overrun: purge — %d relevé(s) supprimé(s) "
            "(rétention %d mois, cutoff %s)",
            count,
            months,
            cutoff,
        )
        return count
