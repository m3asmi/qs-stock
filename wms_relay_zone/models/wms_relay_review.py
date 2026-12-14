# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Revue quotidienne obligatoire des zones relais.

Une fois par jour, le cron ``wms_relay_zone_daily_review`` déclenche
``wms.relay.review.action_run_daily_review`` (une revue par société et par
jour, au jour local de la société) : pour chaque zone relais, les
palettes présentes sont regroupées par propriétaire (client 3PL) ; on compte
les palettes et on relève l'âge de résidence le plus ancien — soit la palette
qui stagne le plus longtemps en attente de mise en emplacement ou d'action.

La revue matérialise aussi les zones relais vides (aucune palette) et, en
journal, signale les palettes récemment entrées ainsi que les palettes qui
stagnent (âge >= seuil), pour l'observabilité du WMS.

Le seuil de stagnation est configurable (« date_move > X jours
configurables ») et la revue qui en relève au moins une est poussée par
courriel au chef d'entrepôt : un journal ne prévient personne.
"""

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_date

_logger = logging.getLogger(__name__)

# Au-delà de cet âge (jours), une palette est considérée comme stagnante.
# C'est la valeur livrée ; le seuil réellement appliqué se lit dans le
# paramètre système et se règle dans les réglages d'inventaire.
_STAGNATION_THRESHOLD_DAYS = 2


class WmsRelayReview(models.Model):
    _name = "wms.relay.review"
    _description = "Revue quotidienne des zones relais"
    _order = "date desc, id desc"

    # Paramètres système de l'alerte de stagnation, sur le patron
    # des alertes de wms_stock_snapshot : une liste de destinataires vide fait
    # partir l'alerte au contact de la société plutôt que nulle part.
    STAGNATION_DAYS_PARAM = "wms_relay_zone.stagnation_threshold_days"
    STAGNATION_RECIPIENTS_PARAM = "wms_relay_zone.stagnation_recipient_ids"
    DEFAULT_STAGNATION_DAYS = _STAGNATION_THRESHOLD_DAYS

    date = fields.Date(
        string="Date de la revue",
        required=True,
        default=fields.Date.context_today,
        index=True,
    )
    # La revue nomme les clients propriétaires des zones relais d'une société :
    # elle n'est lue que dans cette société (règle de société, ir.access.csv).
    company_id = fields.Many2one(
        "res.company",
        string="Société",
        required=True,
        readonly=True,
        index=True,
        default=lambda self: self.env.company,
    )
    line_ids = fields.One2many(
        "wms.relay.review.line",
        "review_id",
        string="Lignes de revue",
    )
    total_pallet_count = fields.Integer(
        string="Total palettes en zones relais",
        compute="_compute_totals",
        store=True,
    )
    zone_count = fields.Integer(
        string="Zones relais passées en revue",
        compute="_compute_totals",
        store=True,
    )
    stagnation_threshold_days = fields.Integer(
        string="Seuil de stagnation (jours)",
        required=True,
        default=lambda self: self._wms_stagnation_days(),
        readonly=True,
        help="Seuil en vigueur au moment où cette revue a tourné. Il est figé "
        "sur la revue : un seuil déplacé plus tard ne doit pas réécrire ce "
        "qu'on a signalé — ou pas signalé — ce jour-là.",
    )
    notes = fields.Text(string="Observations")

    def write(self, vals):
        # La société d'une revue est celle des zones qu'elle a passées en
        # revue : la changer donnerait ses clients à lire à une autre société.
        # Seul le code serveur (la migration) la pose.
        if (
            "company_id" in vals
            and not self.env.su
            and any(review.company_id.id != vals["company_id"] for review in self)
        ):
            raise UserError(_("La société d'une revue des zones relais ne change pas."))
        return super().write(vals)

    @api.depends("date")
    @api.depends_context("lang")
    def _compute_display_name(self):
        # Sans nom propre, le titre serait « wms.relay.review,1 » (recette
        # client) : une revue par société et par jour, nommée par son jour, au
        # format de la langue du lecteur.
        for review in self:
            review.display_name = _(
                "Revue des zones relais du %(date)s",
                date=format_date(self.env, review.date),
            )

    @api.depends("line_ids")
    def _compute_totals(self):
        for review in self:
            review.total_pallet_count = sum(
                review.line_ids.mapped("pallet_count")
            )
            review.zone_count = len(review.line_ids.mapped("location_id"))

    @api.model
    def _wms_stagnation_days(self):
        """Délai au-delà duquel une palette en zone relais est dite stagnante.

        Règle : « date_move > X jours configurables ». Une valeur illisible
        ou nulle est ignorée au profit du délai livré — à zéro, toute palette
        deviendrait stagnante à la seconde où elle entre en zone relais, et
        l'alerte se noierait elle-même.
        """
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(self.STAGNATION_DAYS_PARAM, "")
        )
        try:
            days = int(str(raw).strip())
        except (TypeError, ValueError):
            return self.DEFAULT_STAGNATION_DAYS
        return days if days > 0 else self.DEFAULT_STAGNATION_DAYS

    @api.model
    def _wms_stagnation_recipient_setting(self):
        """Contacts réglés dans ``STAGNATION_RECIPIENTS_PARAM`` (ids
        ``res.partner`` séparés par des virgules), dans l'ordre du réglage."""
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(self.STAGNATION_RECIPIENTS_PARAM, "")
            or ""
        )
        ids = [
            int(tok)
            for tok in raw.replace(";", ",").split(",")
            if tok.strip().isdigit()
        ]
        return self.env["res.partner"].browse(ids).exists()

    @api.model
    def _wms_stagnation_recipients(self):
        """Destinataires de l'alerte de stagnation (le chef d'entrepôt).

        Résolus depuis ``STAGNATION_RECIPIENTS_PARAM`` ; à défaut, le contact
        de la société reçoit l'alerte, pour qu'elle ne tombe jamais dans le
        vide.
        """
        partners = self._wms_stagnation_recipient_setting()
        # La revue nomme les clients propriétaires de chaque zone relais : elle
        # ne part pas à un contact externe, qui y lirait qui d'autre entrepose
        # ici.
        internal = partners.filtered(
            lambda partner: not any(user.share for user in partner.user_ids)
        )
        rejected = partners - internal
        if rejected:
            _logger.warning(
                "wms_relay_zone : alerte de stagnation refusée à %s — un "
                "contact externe ne lit pas la revue des zones relais.",
                ", ".join(rejected.mapped("display_name")),
            )
        return self._wms_company_partners(internal) or self.env.company.partner_id

    @api.model
    def _wms_company_partners(self, partners):
        """Ceux des contacts dont tous les utilisateurs actifs sont autorisés
        sur la société courante (``env.company``) : seuls à lire sa revue. Le
        réglage est commun aux sociétés : un contact sans utilisateur n'a pas
        de société qui le borne, il est écarté ; un contact partagé avec un
        utilisateur d'une autre société aussi. Les autres sont journalisés."""
        company = self.env.company
        allowed = partners.sudo().with_context(active_test=True).filtered(
            lambda partner: partner.user_ids
            and all(company in user.company_ids for user in partner.user_ids)
        )
        allowed = partners.browse(allowed.ids)
        if partners - allowed:
            _logger.info(
                "wms_relay_zone : revue de %s non envoyée à %s, qui n'ont pas "
                "accès à cette société.",
                company.name,
                ", ".join((partners - allowed).sudo().mapped("display_name")),
            )
        return allowed

    @api.model
    def _wms_review_companies(self):
        """Les sociétés à passer en revue : celles des zones relais, et celles
        des palettes en zone relais sans société ; à défaut, la courante (la
        revue est obligatoire chaque jour). Une palette d'une société posée
        dans la zone d'une autre n'est revue par aucune : elle est
        journalisée."""
        zones = self.env["stock.location"].search([("wms_is_relay_zone", "=", True)])
        pallets = self.env["wms.pallet"].search(
            [("location_id.wms_is_relay_zone", "=", True)]
        )
        misplaced = pallets.filtered(
            lambda pallet: pallet.location_id.company_id
            and pallet.company_id != pallet.location_id.company_id
        )
        if misplaced:
            _logger.warning(
                "wms_relay_zone : palette(s) %s en zone relais d'une autre "
                "société que la leur, revue(s) par aucune société.",
                ", ".join(misplaced.mapped("name")),
            )
        shared = pallets.filtered(lambda pallet: not pallet.location_id.company_id)
        companies = zones.company_id | shared.company_id
        return companies.sorted("id") or self.env.company

    @api.model
    def action_run_daily_review(self):
        """Exécute la revue quotidienne obligatoire de toutes les zones relais.

        Point d'entrée de la tâche planifiée, livrée en ``noupdate`` qui
        l'appelle sous ce nom, et du lancement manuel ; donc appelable en RPC.
        Il ne prend aucun argument : la date d'une revue est le jour de sa
        société, jamais celle de l'appelant.
        """
        return self._wms_run_daily_review()

    @api.model
    def _wms_run_daily_review(self, date=None):
        """La revue de chaque société, datée ``date`` (par défaut, le jour
        local de chaque société).

        Une tâche planifiée voit toutes les sociétés : une revue par société,
        sous cette société, avec ses seules zones et palettes. Chaque revue a
        une ligne par couple (zone relais, propriétaire), y compris les zones
        vides. Retourne les revues du jour, créées ou déjà là (pour le cron et
        les tests).
        """
        reviews = self.browse()
        for company in self._wms_review_companies():
            reviews |= self.with_company(company)._wms_run_company_review(date)
        return reviews

    @api.model
    def _wms_company_today(self):
        """Le jour local de la société courante : au fuseau de son contact, à
        défaut à celui de l'appelant. Le planificateur n'a pas le fuseau de
        la société."""
        tz = self.env.company.partner_id.tz
        return fields.Date.context_today(self.with_context(tz=tz) if tz else self)

    @api.model
    def _wms_run_company_review(self, date=None):
        """La revue du jour de la société courante (``env.company``).

        Une seule par société et par jour : la revue déjà passée ce jour est
        rendue telle quelle, sans second courriel ni nouvelle activité.
        """
        review_date = date or self._wms_company_today()
        # Recherchée hors règles : l'unicité ne dépend pas de ce que lit
        # l'appelant.
        existing = self.sudo().search(
            [("company_id", "=", self.env.company.id), ("date", "=", review_date)],
            limit=1,
        )
        if existing:
            _logger.info(
                "Revue des zones relais du %s déjà passée pour %s : rien de plus.",
                review_date,
                self.env.company.name,
            )
            return self.browse(existing.id)
        review = self.create({"date": review_date, "company_id": self.env.company.id})
        review._populate_lines_from_pallets()
        # Prévenir ne doit jamais coûter la revue elle-même : une exception qui
        # s'échapperait d'ici ferait annuler par le planificateur la revue du
        # jour, qui est obligatoire. Le point de reprise ne suffit pas —
        # l'exception ne doit pas sortir.
        try:
            review._wms_notify_stagnation()
        except Exception:  # noqa: BLE001 — la revue prime sur son alerte
            _logger.exception(
                "wms_relay_zone : revue du %s enregistrée, mais l'alerte de "
                "stagnation n'a pas pu partir.",
                review_date,
            )
        # L'activité ne coûte ni la revue ni le courriel, déjà partis.
        try:
            review._wms_schedule_stagnation_activities()
        except Exception:  # noqa: BLE001 — la revue prime sur ses activités
            _logger.exception(
                "wms_relay_zone : revue du %s enregistrée, mais les activités "
                "de stagnation n'ont pas pu être planifiées.",
                review_date,
            )
        _logger.info(
            "Revue quotidienne des zones relais du %s : %d ligne(s), "
            "%d palette(s) en zones relais.",
            review_date,
            len(review.line_ids),
            review.total_pallet_count,
        )
        return review

    def _wms_relay_zones(self):
        """Les zones relais de la société de la revue, et celles sans société."""
        self.ensure_one()
        return self.env["stock.location"].search(
            [
                ("wms_is_relay_zone", "=", True),
                ("company_id", "in", [self.company_id.id, False]),
            ]
        )

    def _wms_relay_pallets(self):
        """Les palettes de la société de la revue en zone relais : dans ses
        zones, ou dans une zone sans société."""
        self.ensure_one()
        company = self.company_id
        return self.env["wms.pallet"].search(
            [
                ("location_id.wms_is_relay_zone", "=", True),
                ("company_id", "=", company.id),
                ("location_id.company_id", "in", [company.id, False]),
            ]
        )

    def _populate_lines_from_pallets(self):
        """Peuple ``line_ids`` depuis les palettes présentes en zones relais."""
        self.ensure_one()
        pallets = self._wms_relay_pallets()
        # Âge de résidence frais au moment de la revue.
        pallets._compute_wms_relay_since()

        grouping = {}
        for pallet in pallets:
            zone = pallet.location_id
            owner = pallet.owner_id
            key = (zone.id, owner.id)
            entry = grouping.setdefault(
                key, {"zone": zone, "owner": owner, "count": 0, "max_age": 0}
            )
            entry["count"] += 1
            entry["max_age"] = max(entry["max_age"], pallet.wms_relay_since)
            if pallet.wms_relay_since >= self.stagnation_threshold_days:
                _logger.warning(
                    "Zone relais %s : palette %s stagne depuis %d jour(s) "
                    "(propriétaire %s).",
                    zone.display_name,
                    pallet.name,
                    pallet.wms_relay_since,
                    owner.display_name,
                )

        lines = []
        for (zone_id, _owner_id), entry in grouping.items():
            lines.append(
                (
                    0,
                    0,
                    {
                        "review_id": self.id,
                        "location_id": entry["zone"].id,
                        "owner_id": entry["owner"].id,
                        "pallet_count": entry["count"],
                        "oldest_relay_since": entry["max_age"],
                    },
                )
            )

        # Zones relais vides : une ligne à zéro par zone pour les rendre
        # observables.
        relay_zones = self._wms_relay_zones()
        covered_zones = {entry["zone"].id for entry in grouping.values()}
        for zone in relay_zones:
            if zone.id not in covered_zones:
                lines.append(
                    (
                        0,
                        0,
                        {
                            "review_id": self.id,
                            "location_id": zone.id,
                            "pallet_count": 0,
                            "oldest_relay_since": 0,
                        },
                    )
                )

        if lines:
            self.write({"line_ids": lines})

    def wms_stagnating_lines(self):
        """Lignes de la revue dont la palette la plus ancienne a franchi le seuil."""
        self.ensure_one()
        return self.line_ids.filtered(
            lambda line: line.pallet_count
            and line.oldest_relay_since >= self.stagnation_threshold_days
        )

    def _wms_notify_stagnation(self):
        """Pousse la revue au chef d'entrepôt dès qu'une zone relais stagne.

        Le journal ne prévient personne : la règle nomme un destinataire.
        Une revue sans stagnation n'envoie rien — une alerte qui part tous les
        jours cesse d'être lue au bout d'une semaine.

        :return: nombre de courriels mis en file (0 si rien à signaler)
        """
        self.ensure_one()
        # Les destinataires et le modèle se lisent dans la société de la revue.
        self = self.with_company(self.company_id)
        stagnating = self.wms_stagnating_lines()
        if not stagnating:
            return 0
        template = self.env.ref(
            "wms_relay_zone.mail_template_relay_stagnation",
            raise_if_not_found=False,
        )
        if not template:
            # Le modèle de courriel est une donnée : s'il a été supprimé, la
            # revue doit rester exploitable plutôt que d'échouer le cron.
            _logger.warning(
                "wms_relay_zone : modèle d'alerte de stagnation introuvable, "
                "revue du %s non notifiée.",
                self.date,
            )
            return 0
        rows = [
            {
                "zone": line.location_id.display_name,
                "owner": line.owner_id.display_name or _("Sans propriétaire"),
                "pallets": line.pallet_count,
                "age": line.oldest_relay_since,
            }
            for line in stagnating
        ]
        recipients = self._wms_stagnation_recipients()
        template.with_context(
            wms_stagnation_days=self.stagnation_threshold_days,
            wms_stagnating_rows=rows,
        ).send_mail(
            self.id,
            email_values={"recipient_ids": [(4, partner.id) for partner in recipients]},
        )
        _logger.info(
            "wms_relay_zone : alerte de stagnation envoyée pour la revue du %s "
            "(%d zone(s) au-delà de %d jour(s)).",
            self.date,
            len(stagnating),
            self.stagnation_threshold_days,
        )
        return 1

    @api.model
    def _wms_first_internal_user(self, partners):
        """Premier utilisateur interne actif des contacts, dans leur ordre,
        autorisé sur la société courante (``env.company``)."""
        company = self.env.company
        for partner in partners.sudo().with_context(active_test=True):
            users = partner.user_ids.filtered(
                lambda user: user.active
                and not user.share
                and company in user.company_ids
            )
            if users:
                return self.env["res.users"].browse(users[:1].id)
        return self.env["res.users"]

    @api.model
    def _wms_stagnation_assignee(self):
        """Chef d'entrepôt à qui revient l'activité de stagnation.

        Le premier utilisateur interne des destinataires réglés ; à défaut,
        celui du contact de l'entrepôt, comme l'alerte DLC. Jamais un
        utilisateur du portail : la revue nomme les clients de la zone.
        """
        assignee = self._wms_first_internal_user(
            self._wms_stagnation_recipient_setting()
        )
        if assignee:
            return assignee
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        return self._wms_first_internal_user(
            warehouse.partner_id or self.env.company.partner_id
        )

    def _wms_schedule_stagnation_activities(self):
        """Une activité ouverte par palette stagnante, au chef d'entrepôt.

        Une palette qui en a déjà une ouverte n'en reçoit pas d'autre ; celle
        qui a été close à la main revient à la revue suivante tant que la
        palette reste en zone relais. La sortie de zone la clôt
        (``wms.pallet._wms_sync_relay_entered``).

        :return: nombre d'activités créées
        """
        self.ensure_one()
        # Le responsable se cherche dans la société de la revue.
        self = self.with_company(self.company_id)
        activity_type = self.env.ref(
            "wms_relay_zone.mail_activity_type_relay_stagnation",
            raise_if_not_found=False,
        )
        if not activity_type:
            _logger.warning(
                "wms_relay_zone : type d'activité de stagnation introuvable, "
                "aucune activité planifiée pour la revue du %s.",
                self.date,
            )
            return 0
        pallets = self._wms_relay_pallets()
        pallets._compute_wms_relay_since()
        stagnating = pallets.filtered(
            lambda pallet: pallet.wms_relay_since >= self.stagnation_threshold_days
        )
        if not stagnating:
            return 0
        open_ids = set(
            self.env["mail.activity"]
            .search(
                [
                    ("res_model", "=", "wms.pallet"),
                    ("res_id", "in", stagnating.ids),
                    ("activity_type_id", "=", activity_type.id),
                ]
            )
            .mapped("res_id")
        )
        to_schedule = stagnating.filtered(lambda pallet: pallet.id not in open_ids)
        if not to_schedule:
            return 0
        assignee = self._wms_stagnation_assignee()
        if not assignee:
            _logger.warning(
                "wms_relay_zone : aucun utilisateur interne parmi les "
                "destinataires de la stagnation ni pour le contact de "
                "l'entrepôt ; activité de stagnation non créée pour %s.",
                ", ".join(to_schedule.mapped("name")),
            )
            return 0
        created = 0
        for pallet in to_schedule:
            try:
                with self.env.cr.savepoint():
                    pallet.activity_schedule(
                        activity_type_id=activity_type.id,
                        date_deadline=self.date,
                        summary=_(
                            "Pallet %(pallet)s in %(zone)s for %(days)s day(s)",
                            pallet=pallet.name,
                            zone=pallet.location_id.display_name,
                            days=pallet.wms_relay_since,
                        ),
                        user_id=assignee.id,
                    )
                created += 1
            except Exception:  # noqa: BLE001 — une palette ne coûte pas les autres
                _logger.exception(
                    "wms_relay_zone : activité de stagnation non créée pour la "
                    "palette %s.",
                    pallet.name,
                )
        return created


class WmsRelayReviewLine(models.Model):
    _name = "wms.relay.review.line"
    _description = "Ligne de revue quotidienne des zones relais"
    _order = "review_id, location_id, owner_id"
    _check_company_auto = True

    review_id = fields.Many2one(
        "wms.relay.review",
        string="Revue",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(
        related="review_id.company_id",
        store=True,
        index=True,
    )
    location_id = fields.Many2one(
        "stock.location",
        string="Zone relais",
        required=True,
        index=True,
        check_company=True,
    )
    owner_id = fields.Many2one(
        "res.partner",
        string="Client (propriétaire)",
        index=True,
        help="Client 3PL propriétaire des palettes. Vide pour une ligne "
        "« zone vide ».",
    )
    pallet_count = fields.Integer(
        string="Palettes présentes",
        required=True,
        default=0,
    )
    oldest_relay_since = fields.Integer(
        string="Âge le plus ancien (j)",
        default=0,
        help="Âge de résidence maximal des palettes de ce groupe en zone "
        "relais (jours). 0 si vide.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        # Une ligne a la société de sa revue, jamais une autre posée à la main.
        if not self.env.su and any("company_id" in vals for vals in vals_list):
            reviews = (
                self.env["wms.relay.review"]
                .sudo()
                .browse([vals["review_id"] for vals in vals_list if vals.get("review_id")])
            )
            company_by_review = {review.id: review.company_id.id for review in reviews}
            if any(
                "company_id" in vals
                and vals["company_id"] != company_by_review.get(vals.get("review_id"))
                for vals in vals_list
            ):
                raise UserError(
                    _("Une ligne de revue des zones relais a la société de sa revue.")
                )
        return super().create(vals_list)

    def write(self, vals):
        # Une ligne ne passe pas dans une autre revue, ni ne prend une autre
        # société que la sienne : la règle de société la donnerait à lire à
        # celle-ci. Seul le code serveur (la migration) la range.
        if not self.env.su and (
            ("review_id" in vals and any(
                line.review_id.id != vals["review_id"] for line in self
            ))
            or ("company_id" in vals and any(
                line.company_id.id != vals["company_id"] for line in self
            ))
        ):
            raise UserError(
                _(
                    "Une ligne de revue des zones relais ne change ni de revue "
                    "ni de société."
                )
            )
        return super().write(vals)
