# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Plan de réorganisation — TASK-080.

Un plan matérialise l'écart entre le rangement actuel et le rangement que le
``Location proposal engine`` (``wms_location_engine``, TASK-059/060)
proposerait aujourd'hui, sous forme de transferts internes ordonnés
(``wms.reorg.plan.line``).

Trois origines produisent un plan :

* le cron quotidien (``action_run_daily_consolidation``) — consolidation de
  rayon : un rayon dont l'occupation tombe sous le seuil paramétrable
  devient candidat à l'évacuation ;
* le cron hebdomadaire (``action_run_weekly_client_grouping``) — regroupement
  d'un client dispersé sur plusieurs rayons ;
* l'assistant « libérer une chambre » (``wms.reorg.release.room.wizard``)
  — évacuation ciblée d'une chambre entière, à la demande.

INV-122 : un plan est toujours proposé, jamais exécuté automatiquement —
aucune des trois origines ci-dessus ne fait progresser l'état au-delà de
``proposed``. INV-123 : toute destination retenue vient de
``wms.location.engine.suggest_locations()`` ; ce module ne réécrit jamais le
classement (TASK-060), il le consomme. INV-124 : l'exécution ne produit que
des transferts internes (``stock.picking`` de type ``internal``) — aucun
effet de facturation.
"""
import logging

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Passage d'état accordé à une seule écriture, posé par ``_wms_write_state``.
# Il vit dans le cache du curseur, sous un objet qu'aucun appel RPC ne peut
# nommer, et non dans le contexte : base_automation lance ses actions après
# l'écriture, avec le contexte de l'appelant, qui le leur transmettrait.
_STATE_GRANT = object()

# États où un plan peut encore être supprimé : rien n'a bougé, ou il est abandonné.
_UNLINKABLE_STATES = ("proposed", "cancelled")


class WmsReorgPlan(models.Model):
    _name = "wms.reorg.plan"
    _inherit = ["mail.thread"]
    _check_company_auto = True
    _description = "Plan de réorganisation"
    _order = "date desc, id desc"

    # Plafond de lignes par plan (failure_modes (c) du dossier) : le cron
    # parcourt le stock complet mais la boucle Python doit rester bornée,
    # quelle que soit la taille de l'entrepôt.
    _WMS_MAX_LINES_PER_PLAN = 200

    # Fenêtre de suggestions demandée au moteur à chaque palette. Aucun
    # mouvement physique n'a encore eu lieu pendant la génération d'un plan
    # (INV-122) : sans fenêtre large, deux palettes du même plan se
    # verraient proposer le même bac encore « libre » aux yeux du moteur.
    # ``_wms_build_lines`` écarte donc localement les destinations déjà
    # retenues plus tôt dans le même plan, ce qui suppose une fenêtre au
    # moins aussi large que le plafond de lignes du plan.
    _WMS_SUGGESTION_LIMIT = _WMS_MAX_LINES_PER_PLAN

    name = fields.Char(
        required=True,
        copy=False,
        readonly=True,
        default=lambda self: _("New"),
    )
    date = fields.Date(
        string="Date du plan",
        required=True,
        default=fields.Date.context_today,
        index=True,
    )
    plan_type = fields.Selection(
        selection=[
            ("daily", "Consolidation quotidienne (rayon)"),
            ("weekly", "Regroupement client (hebdomadaire)"),
            ("release_room", "Libération de chambre"),
        ],
        required=True,
        index=True,
    )
    state = fields.Selection(
        selection=[
            ("proposed", "Proposé"),
            ("accepted", "Accepté"),
            ("in_progress", "En cours"),
            ("done", "Terminé"),
            ("cancelled", "Abandonné"),
        ],
        required=True,
        default="proposed",
        copy=False,
        index=True,
        tracking=True,
        help="un plan naît toujours 'proposed'. Aucun cron ne le fait "
        "progresser lui-même — seul un utilisateur habilité "
        "(action_accept / action_execute / action_mark_done) le fait "
        "avancer.",
    )
    room_id = fields.Many2one(
        comodel_name="stock.location",
        check_company=True,
        domain="[('wms_is_chamber', '=', True)]",
        string="Chambre à libérer",
        help="Renseigné uniquement pour un plan de type 'release_room' : la "
        "chambre que le plan cherche à vider.",
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    line_ids = fields.One2many(
        comodel_name="wms.reorg.plan.line",
        inverse_name="plan_id",
        string="Lignes de transfert",
        copy=True,
    )
    line_count = fields.Integer(compute="_compute_line_counts")
    unresolved_line_count = fields.Integer(
        compute="_compute_line_counts",
        help="Lignes sans destination : le plan reste partiel plutôt que "
        "d'inventer une destination.",
    )
    note = fields.Text(
        string="Observations",
        help="Utilisé notamment quand le plafond de lignes tronque le "
        "plan : le troncage doit être visible, jamais silencieux "
        "(Observability Impact).",
    )

    @api.constrains("company_id")
    def _check_lines_company(self):
        # The lines take the plan's company: their locations follow it.
        self.line_ids._check_company()

    @api.depends("line_ids.dest_location_id")
    def _compute_line_counts(self):
        for plan in self:
            plan.line_count = len(plan.line_ids)
            plan.unresolved_line_count = len(
                plan.line_ids.filtered(lambda line: not line.dest_location_id)
            )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("name") or vals["name"] == _("New"):
                vals["name"] = self.env["ir.sequence"].next_by_code(
                    "wms.reorg.plan"
                ) or _("New")
            # A plan is always born proposed: only action_accept,
            # action_execute, action_mark_done and the cancel action move it.
            vals["state"] = "proposed"
        return super().create(vals_list)

    def write(self, vals):
        if "state" in vals:
            # Who may not write at all is refused as such, first.
            self.check_access("write")
            # Consumed here, before super(): an automated action run after
            # this write finds no grant left.
            grant = self.env.cr.cache.pop(_STATE_GRANT, None)
            if grant != (frozenset(self.ids), vals["state"]):
                raise UserError(
                    _(
                        "L'état d'un plan de réorganisation ne change que par "
                        "ses actions (accepter, exécuter, terminer, abandonner)."
                    )
                )
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_engaged(self):
        engaged = self.filtered(lambda plan: plan.state not in _UNLINKABLE_STATES)
        if engaged:
            raise UserError(
                _(
                    "Un plan accepté, en cours ou terminé ne se supprime pas : "
                    "abandonnez-le d'abord (%(names)s).",
                    names=", ".join(engaged.mapped("name")),
                )
            )

    def _wms_write_state(self, state):
        """Seule voie d'un changement d'état : les actions du plan."""
        self.env.cr.cache[_STATE_GRANT] = (frozenset(self.ids), state)
        try:
            return self.write({"state": state})
        finally:
            self.env.cr.cache.pop(_STATE_GRANT, None)

    # ------------------------------------------------------------------
    # Cycle de vie du plan (proposé / accepté / en cours / terminé / abandonné)
    # ------------------------------------------------------------------

    def action_accept(self):
        for plan in self:
            if plan.state != "proposed":
                raise UserError(
                    _(
                        "Seul un plan à l'état 'Proposé' peut être accepté "
                        "(plan %(name)s : %(state)s).",
                        name=plan.name,
                        state=plan.state,
                    )
                )
        self._wms_write_state("accepted")

    def action_execute(self):
        """Génère les transferts internes des lignes résolues.

        INV-124 : seuls des ``stock.picking`` de type ``internal`` sont
        créés ici — aucune commande, aucune facture. La validation
        (scan palette → scan destination → validation) reste l'affaire du
        cariste sur le transfert créé ; ce module ne l'automatise pas
        (le système propose, l'utilisateur autorisé dispose).
        """
        self.ensure_one()
        if self.state != "accepted":
            raise UserError(
                _(
                    "Seul un plan à l'état 'Accepté' peut être exécuté "
                    "(plan %(name)s : %(state)s).",
                    name=self.name,
                    state=self.state,
                )
            )
        lines = self.line_ids.filtered(
            lambda line: line.dest_location_id and not line.move_id
        )
        if not lines:
            raise UserError(
                _(
                    "Le plan %(name)s ne contient aucune ligne exécutable : "
                    "toutes ses lignes sont sans destination.",
                    name=self.name,
                )
            )
        picking = self._wms_create_transfer_picking(lines)
        self._wms_write_state("in_progress")
        return picking

    def action_mark_done(self):
        """Clôture un plan une fois tous ses transferts scannés/validés."""
        self.ensure_one()
        if self.state != "in_progress":
            raise UserError(
                _(
                    "Seul un plan 'En cours' peut être marqué terminé "
                    "(plan %(name)s : %(state)s).",
                    name=self.name,
                    state=self.state,
                )
            )
        resolved = self.line_ids.filtered(lambda line: line.dest_location_id)
        pending = resolved.filtered(lambda line: line.state != "done")
        if pending:
            raise UserError(
                _(
                    "%(count)d transfert(s) du plan %(name)s ne sont pas "
                    "encore validés.",
                    count=len(pending),
                    name=self.name,
                )
            )
        self._wms_write_state("done")

    def action_cancel(self):
        for plan in self:
            if plan.state in ("done", "cancelled"):
                continue
            pickings = plan.line_ids.move_id.picking_id.filtered(
                lambda p: p.state not in ("done", "cancel")
            )
            if pickings:
                pickings.action_cancel()
            plan._wms_write_state("cancelled")

    # ------------------------------------------------------------------
    # Points d'entrée des crons — INV-122 : ne font jamais que proposer.
    # ------------------------------------------------------------------

    @api.model
    def action_run_daily_consolidation(self):
        """Cron quotidien : un plan de consolidation par société.

        Une tâche planifiée tourne sans sociétés autorisées : ``env.company``
        n'y est que la société principale de son utilisateur. Chaque société
        qui a des bacs de stockage est donc passée en revue sous elle-même.
        Retourne les plans créés.
        """
        plans = self.browse()
        for company in self._wms_reorg_companies():
            plans |= self._wms_company_only(company)._wms_run_daily_consolidation()
        return plans

    @api.model
    def action_run_weekly_client_grouping(self):
        """Cron hebdomadaire : un plan de regroupement client par société."""
        plans = self.browse()
        for company in self._wms_reorg_companies():
            plans |= self._wms_company_only(company)._wms_run_weekly_client_grouping()
        return plans

    @api.model
    def _wms_company_only(self, company):
        """Sous ``company`` seule : ``with_company`` garde les autres sociétés
        de ``env.companies``, dont le moteur d'emplacement tirerait des bacs
        de destination."""
        return self.with_context(allowed_company_ids=company.ids).with_company(
            company
        )

    @api.model
    def _wms_reorg_companies(self):
        """Les sociétés des bacs de stockage visibles ; à défaut, la courante."""
        bins = self.env["stock.location"].search(
            [
                ("wms_chamber_id.wms_chamber_type", "=", "storage"),
                ("location_kind", "=", "bin"),
            ]
        )
        return bins.company_id.sorted("id") or self.env.company

    @api.model
    def _wms_run_daily_consolidation(self):
        """Consolidation de rayon de la société courante.

        Pour chaque catégorie sanitaire compatible (les seules destinations
        que le moteur retiendrait de toute façon, INV-123), le rayon
        (``zone_location_id``) déjà le plus rempli devient le rayon
        d'ancrage — celui que le critère C9 (continuité de rayon, TASK-060)
        privilégie déjà. Les autres rayons de la même catégorie dont le
        taux d'occupation tombe sous le seuil paramétrable par société lui
        cèdent leurs palettes mobilisables, jamais l'inverse : sans cette
        règle, une palette du rayon d'ancrage se verrait proposer un bac
        vide de son propre rayon — un déplacement sans consolidation
        réelle. Ce module ne réimplémente pas le classement lui-même, il
        l'utilise (Resolved Decisions).
        """
        start = fields.Datetime.now()
        company = self.env.company
        threshold = company.wms_reorg_consolidation_threshold or 50.0

        bins = self._wms_storage_bins(company)
        candidate_pallets = self.env["wms.pallet"]
        examined = 0
        for category in bins.mapped("wms_effective_zone_category_id"):
            category_bins = bins.filtered(
                lambda location, cat=category: location.wms_effective_zone_category_id
                == cat
            )
            zones = category_bins.mapped("zone_location_id")
            if len(zones) < 2:
                continue  # un seul rayon compatible : rien à consolider

            rates = {}
            occupants = {}
            for zone in zones:
                zone_bins = category_bins.filtered(
                    lambda location, z=zone: location.zone_location_id == z
                )
                occupied = self.env["wms.pallet"].search(
                    [("location_id", "in", zone_bins.ids)]
                )
                examined += len(occupied)
                occupants[zone.id] = occupied
                rates[zone.id] = (
                    (len(occupied) / len(zone_bins)) * 100.0 if zone_bins else 0.0
                )
            anchor_zone_id = max(rates, key=rates.get)
            for zone_id, rate in rates.items():
                if zone_id == anchor_zone_id or rate >= threshold:
                    continue
                candidate_pallets |= occupants[zone_id].filtered(
                    self._wms_pallet_is_movable
                )

        lines, truncated = self._wms_build_lines(
            candidate_pallets,
            reason=_(
                "Consolidation quotidienne : rayon sous le seuil "
                "d'occupation de %(pct)s%%.",
                pct=threshold,
            ),
        )
        duration = (fields.Datetime.now() - start).total_seconds()
        _logger.info(
            "wms_optimizer: consolidation quotidienne — %d palettes "
            "examinées, %d lignes produites en %.2fs",
            examined,
            len(lines),
            duration,
        )
        return self._wms_create_cron_plan("daily", lines, truncated, company)

    @api.model
    def _wms_run_weekly_client_grouping(self):
        """Regroupement d'un client dispersé, dans la société courante.

        Un client dont les palettes sont réparties sur plusieurs rayons est
        recentré sur son rayon principal (celui qui héberge déjà le plus de
        ses palettes) — périmètre distinct et plus coûteux que la
        consolidation quotidienne, d'où la fréquence hebdomadaire
        (Assumptions).
        """
        start = fields.Datetime.now()
        company = self.env.company
        bins = self._wms_storage_bins(company)
        pallets = self.env["wms.pallet"].search(
            [("location_id", "in", bins.ids), ("owner_id", "!=", False)]
        )
        examined = len(pallets)
        candidate_pallets = self.env["wms.pallet"]
        for owner in pallets.mapped("owner_id"):
            owner_pallets = pallets.filtered(
                lambda pallet, o=owner: pallet.owner_id == o
            )
            counts = {}
            for pallet in owner_pallets:
                zone = pallet.location_id.zone_location_id
                counts[zone.id] = counts.get(zone.id, 0) + 1
            if len(counts) < 2:
                continue  # déjà regroupé sur un seul rayon
            anchor_zone_id = max(counts, key=counts.get)
            scattered = owner_pallets.filtered(
                lambda pallet, aid=anchor_zone_id: pallet.location_id.zone_location_id.id
                != aid
            )
            candidate_pallets |= scattered.filtered(self._wms_pallet_is_movable)

        lines, truncated = self._wms_build_lines(
            candidate_pallets,
            reason=_(
                "Regroupement hebdomadaire client : palette dispersée hors "
                "du rayon principal du client."
            ),
        )
        duration = (fields.Datetime.now() - start).total_seconds()
        _logger.info(
            "wms_optimizer: regroupement hebdomadaire — %d palettes "
            "examinées, %d lignes produites en %.2fs",
            examined,
            len(lines),
            duration,
        )
        return self._wms_create_cron_plan("weekly", lines, truncated, company)

    # ------------------------------------------------------------------
    # Helpers partagés — crons et assistant de libération de chambre
    # ------------------------------------------------------------------

    @api.model
    def _wms_storage_bins(self, company):
        """Bacs des chambres de stockage (exclut préparation/relais).

        « Chambre 6 (préparation) » est une zone de travail, jamais un
        candidat à la consolidation (cas limite). Une chambre 'relay' est
        déjà couverte par le cycle de vie de TASK-070, hors périmètre ici.
        """
        return self.env["stock.location"].search(
            [
                ("wms_chamber_id.wms_chamber_type", "=", "storage"),
                ("location_kind", "=", "bin"),
                ("company_id", "in", [company.id, False]),
            ]
        )

    @api.model
    def _wms_pallet_is_movable(self, pallet):
        """Écarte une palette sans colis ou réservée par un mouvement en
        cours (cas limite : « palette réservée par une préparation en
        cours » — on ne déplace pas ce qui va sortir).
        """
        if not pallet.package_id:
            return False
        return not any(
            pallet.package_id.quant_ids.mapped("reserved_quantity")
        )

    @api.model
    def _wms_conflict_reason(self, pallet):
        """Détecte un second plan actif sur la même palette (cas limite).

        « Deux plans concurrents sur la même palette : le second détecte le
        conflit et l'affiche » — la ligne reste sans destination plutôt que
        de proposer un second mouvement sur une palette déjà engagée.
        """
        conflicting = self.env["wms.reorg.plan.line"].search(
            [
                ("pallet_id", "=", pallet.id),
                ("plan_id.state", "not in", ["done", "cancelled"]),
            ],
            limit=1,
        )
        if not conflicting:
            return False
        return _(
            "Conflit : la palette %(pallet)s est déjà engagée dans le plan "
            "concurrent %(plan)s.",
            pallet=pallet.display_name,
            plan=conflicting.plan_id.name,
        )

    @api.model
    def _wms_build_lines(
        self, pallets, reason, exclude_chamber=None, report_unresolved=False
    ):
        """Calcule les lignes d'un plan pour une liste de palettes.

        Point d'appel unique au moteur de proposition (INV-123) : chaque
        destination retenue vient de
        ``wms.location.engine.suggest_locations()``, jamais inventée.

        :param exclude_chamber: écarte les suggestions internes à cette
            chambre (mode « libérer une chambre » : la chambre visée ne
            peut pas se proposer elle-même comme destination).
        :param report_unresolved: si vrai, l'absence de destination produit
            une ligne explicite sans destination (FLOW-084, chemin
            d'erreur) au lieu d'être silencieusement ignorée (utilisé
            uniquement en libération de chambre : là, chaque palette DOIT
            sortir ; en consolidation d'optimisation, l'absence
            d'amélioration n'est pas une anomalie à signaler).
        :return: (line_vals_list, truncated)
        """
        engine = self.env["wms.location.engine"]
        lines = []
        truncated = False
        sequence = 10
        # Aucun mouvement physique n'a encore eu lieu pendant la génération
        # (INV-122) : sans ce suivi, deux palettes du même plan se
        # verraient proposer le même bac, encore « libre » aux yeux du
        # moteur puisque rien n'a bougé pour de vrai entre les deux appels.
        claimed_location_ids = set()
        for pallet in pallets:
            if len(lines) >= self._WMS_MAX_LINES_PER_PLAN:
                truncated = True
                break
            source = pallet.location_id
            conflict = self._wms_conflict_reason(pallet)
            if conflict:
                lines.append(
                    {
                        "sequence": sequence,
                        "pallet_id": pallet.id,
                        "source_location_id": source.id,
                        "dest_location_id": False,
                        "reason": conflict,
                    }
                )
                sequence += 10
                continue

            # Une réorganisation reste dans l'entrepôt de la palette.
            suggestions = engine.with_context(
                wms_warehouse_id=source.warehouse_id.id
            ).suggest_locations(pallet, limit=self._WMS_SUGGESTION_LIMIT)
            if exclude_chamber:
                suggestions = suggestions.filtered(
                    lambda location, chamber=exclude_chamber: location.wms_chamber_id
                    != chamber
                )
            suggestions = suggestions.filtered(
                lambda location: location.id not in claimed_location_ids
            )
            dest = suggestions[:1]

            if dest and dest.id != source.id:
                claimed_location_ids.add(dest.id)
                lines.append(
                    {
                        "sequence": sequence,
                        "pallet_id": pallet.id,
                        "source_location_id": source.id,
                        "dest_location_id": dest.id,
                        "reason": reason,
                    }
                )
                sequence += 10
            elif report_unresolved:
                lines.append(
                    {
                        "sequence": sequence,
                        "pallet_id": pallet.id,
                        "source_location_id": source.id,
                        "dest_location_id": False,
                        "reason": _(
                            "Aucune destination compatible et disponible "
                            "trouvée par le Location proposal engine."
                        ),
                    }
                )
                sequence += 10
            # Sinon : optimisation seule, aucune amélioration trouvée — la
            # palette reste en place, sans ligne (rien à signaler).
        return lines, truncated

    @api.model
    def _wms_create_cron_plan(self, plan_type, lines, truncated, company):
        """Plan d'un cron, seulement s'il propose au moins un mouvement.

        Des lignes toutes sans destination ne sont que des conflits avec un
        plan encore ouvert : un plan de plus à annuler, rien à exécuter. La
        libération de chambre, où chaque palette doit sortir, n'y passe pas.
        """
        if not any(line["dest_location_id"] for line in lines):
            if lines:
                _logger.info(
                    "wms_optimizer: plan '%s' non créé — ses %d lignes sont "
                    "toutes en conflit avec un plan ouvert",
                    plan_type,
                    len(lines),
                )
            return self.browse()
        return self._wms_create_plan(plan_type, lines, truncated, company)

    @api.model
    def _wms_create_plan(self, plan_type, lines, truncated, company, room=None):
        note = False
        if truncated:
            note = _(
                "Plan tronqué au plafond de %(cap)d lignes : des palettes "
                "supplémentaires nécessitent un nouveau plan.",
                cap=self._WMS_MAX_LINES_PER_PLAN,
            )
            _logger.warning(
                "wms_optimizer: plan '%s' tronqué au plafond de %d "
                "lignes — génération explicite d'un second plan requise",
                plan_type,
                self._WMS_MAX_LINES_PER_PLAN,
            )
        vals = {
            "plan_type": plan_type,
            "company_id": company.id,
            "note": note,
            "line_ids": [Command.create(line) for line in lines],
        }
        if room:
            vals["room_id"] = room.id
        return self.create(vals)

    # ------------------------------------------------------------------
    # Exécution — transferts internes scannés
    # ------------------------------------------------------------------

    def _wms_source_warehouse(self, location):
        """Entrepôt dont le type interne porte un mouvement parti de ``location``."""
        return location.warehouse_id or self.env["stock.warehouse"].search(
            [("company_id", "=", self.company_id.id)], limit=1
        )

    def _wms_create_transfer_picking(self, lines):
        """Un transfert interne par entrepôt source, une ligne par palette.

        Un plan est propre à une société : ses lignes peuvent couvrir
        plusieurs entrepôts, et chaque mouvement passe par le type interne
        de l'entrepôt de son emplacement source.
        """
        self.ensure_one()
        by_warehouse = {}
        for line in lines:
            warehouse = self._wms_source_warehouse(line.source_location_id)
            by_warehouse[warehouse] = by_warehouse.get(warehouse, line.browse()) | line
        pickings = self.env["stock.picking"]
        for warehouse, warehouse_lines in by_warehouse.items():
            pickings |= self._wms_create_warehouse_picking(
                warehouse, warehouse_lines
            )
        return pickings

    def _wms_create_warehouse_picking(self, warehouse, lines):
        """Crée un transfert interne unique portant une ligne par palette.

        INV-124 : type ``internal`` exclusivement — jamais un mouvement
        sortant, jamais de facturation. Le colis (``stock.package``) est
        préservé d'un bout à l'autre du transfert : c'est la palette entière
        qui change d'emplacement, pas son contenu.

        Chaque mouvement porte ses lignes, tirées des quants du colis à
        l'emplacement source (lot, propriétaire, colis) : aucune réservation
        libre, qui prendrait le lot le plus ancien ou le stock d'un autre
        client rangé dans le même emplacement.
        """
        self.ensure_one()
        source = lines[0].source_location_id
        picking_type = warehouse.int_type_id
        if not picking_type:
            raise UserError(
                _(
                    "Aucun type d'opération interne pour l'entrepôt de "
                    "%(location)s (plan %(name)s).",
                    location=source.display_name,
                    name=self.name,
                )
            )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": lines[0].source_location_id.id,
                "location_dest_id": lines[0].dest_location_id.id,
                "origin": self.name,
                "company_id": self.company_id.id,
            }
        )
        for line in lines:
            pallet = line.pallet_id
            quants = pallet.package_id.quant_ids.filtered(
                lambda q, line=line: q.location_id == line.source_location_id
                and q.product_id == pallet.product_id
                and q.quantity > 0
            )
            if not quants:
                raise UserError(
                    _(
                        "La palette %(pallet)s n'est plus en %(location)s : "
                        "le plan %(name)s est périmé, générez-en un nouveau.",
                        pallet=pallet.display_name,
                        location=line.source_location_id.display_name,
                        name=self.name,
                    )
                )
            # Les lignes créées réservent le quant entier sans contrôler la
            # disponibilité : une palette déjà réservée en partie par un
            # autre transfert serait réservée deux fois.
            if any(
                pallet.product_id.uom_id.compare(quant.reserved_quantity, 0) > 0
                for quant in quants
            ):
                raise UserError(
                    _(
                        "La palette %(pallet)s est déjà réservée par un autre "
                        "transfert : le plan %(name)s ne peut pas la déplacer.",
                        pallet=pallet.display_name,
                        name=self.name,
                    )
                )
            move = self.env["stock.move"].create(
                {
                    "picking_id": picking.id,
                    "product_id": pallet.product_id.id,
                    "uom_id": pallet.product_id.uom_id.id,
                    "product_uom_qty": sum(quants.mapped("quantity")),
                    "location_id": line.source_location_id.id,
                    "location_dest_id": line.dest_location_id.id,
                    "company_id": self.company_id.id,
                    # Le colis reste le même en source et en destination :
                    # ce transfert relocalise la palette, il ne la dépaquète
                    # pas (contrairement à une sortie qui vide le colis, cf.
                    # wms_pallet).
                    "move_line_ids": [
                        Command.create(
                            {
                                "picking_id": picking.id,
                                "quant_id": quant.id,
                                "quantity": quant.quantity,
                                "location_dest_id": line.dest_location_id.id,
                                "result_package_id": pallet.package_id.id,
                            }
                        )
                        for quant in quants
                    ],
                }
            )
            line.move_id = move.id
        picking.action_confirm()
        # Les lignes réservent déjà tout : rien de plus n'est pris, l'appel
        # ne fait que confirmer l'état « prêt » des mouvements.
        picking.action_assign()
        return picking
