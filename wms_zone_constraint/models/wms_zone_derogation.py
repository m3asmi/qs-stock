# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import logging

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import format_date

_logger = logging.getLogger(__name__)

# Marque des écritures internes (action_confirm, action_cancel, régularisation).
# Un objet Python et non un booléen : le contexte d'un appel RPC est du JSON, un
# appelant peut y poser True mais jamais cet objet (revue du 2026-10-03).
_INTERNAL_WRITE = object()

# Nom de l'activité posée par le cron d'alerte, sur le patron
# de wms_stock_snapshot.action_run_dlc_alert().
_ALERT_ACTIVITY_NAME = "Dérogation sanitaire"


class ResCompany(models.Model):
    _inherit = "res.company"

    wms_derogation_two_hands = fields.Boolean(
        string="Dérogation sanitaire à deux mains",
        default=False,
        help="Désactivé (défaut, régime nominal) : un utilisateur habilité à "
        "autoriser déroge seul — c'est l'acte simple prévu par défaut ; "
        "celui qui ne peut que demander dépose un brouillon qu'un autre "
        "utilisateur habilité confirme. "
        "Activé (régime renforcé, optionnel) : la dérogation passe par un "
        "brouillon créé par un utilisateur habilité à demander, puis "
        "confirmé par un autre, habilité à autoriser. Ce réglage "
        "n'affaiblit jamais le régime : justification, identité et "
        "horodatage restent obligatoires dans les deux cas — il ajoute "
        "une étape, il n'en retire aucune.",
    )


class WmsZoneDerogation(models.Model):
    """Dérogation sanitaire tracée — un objet de premier rang, pas un
    droit qui contournerait la contrainte à lui seul (shared_design_concept
    de TASK-054).

    Consultée par ``stock.move._wms_check_zone_pair`` : en l'absence de
    dérogation ``active`` pour le couple concerné, le refus sanitaire reste
    strictement identique à celui d'avant cette tâche (INV-014, testé en
    premier dans tests/test_zone_derogation.py).

    ────────────────────────────────────────────────────────────────────
    DÉCISION D'ARCHITECTURE — À LIRE AVANT DE MODIFIER pallet_ref
    ────────────────────────────────────────────────────────────────────
    Le module_map de TASK-054 prévoyait un ``pallet_id`` ``Many2one`` vers
    ``wms.pallet`` et deux colonnes neuves sur ``wms.pallet``
    (``is_exceptional_placement``, ``derogation_id``). C'est impossible tel
    quel dans l'architecture actuelle : ``wms_pallet`` dépend déjà de
    ``wms_zone_constraint`` (TASK-051, pour
    ``sanitary_category_id``). Faire dépendre ``wms_zone_constraint`` de
    ``wms_pallet`` en retour crée un cycle de manifestes.

    Vérifié empiriquement pendant l'exécution de TASK-054 (ajout temporaire
    de "wms_pallet" aux depends, `-i wms_zone_constraint --stop-after-init`
    sur une base neuve) : Odoo lève
    ``odoo.exceptions.UserError: Recursion error in modules dependencies!``
    au chargement du registre — ce n'est pas une préférence de style, c'est
    un blocage dur qui casse l'installation des deux modules. Le périmètre
    de TASK-054 (``scope_paths``) interdit par ailleurs de toucher
    ``wms_pallet/**`` pour inverser la dépendance depuis l'autre côté.

    Résolution retenue, dans les clous du Test Requirement n°7 de TASK-054
    (« wms_zone_constraint doit rester installable sans wms_pallet si le tag
    est optionnel — sinon déclarer la dépendance franchement ») : la
    dépendance franche est impossible (cycle), donc le tag reste optionnel.
    ``pallet_ref`` est un ``fields.Reference`` — une relation molle, stockée
    comme la chaîne ``"wms.pallet,<id>"``, dont Odoo ne valide jamais
    l'existence du modèle cible au chargement du registre (contrairement à
    un ``Many2one``). Le module reste installable seul, sans ``wms_pallet``.

    Conséquence assumée : le tag « Affectation exceptionnelle » n'existe pas
    comme colonne stockée sur ``wms.pallet`` — il vit ici, comme filtre sur
    ``wms.zone.derogation`` (``state = 'active'``, ou le champ calculé
    ``is_flagged`` qui reste vrai jusqu'à la validation du transfert
    correctif, FLOW-012). C'est un écart assumé par rapport au libellé
    littéral de la tâche (« 2 colonnes sur wms_pallet »,
    ``affected_interfaces``), à trancher par le conseil : soit ce compromis
    est accepté, soit un correctif ultérieur fait porter les 2 champs par
    ``wms_pallet`` lui-même (qui peut légitimement dépendre de
    ``wms_zone_constraint``, lui). Voir dp-reviews/TASK-054-exec.md.
    """

    _name = "wms.zone.derogation"
    _check_company_auto = True
    _description = "Dérogation sanitaire"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "derogation_datetime desc"

    pallet_ref = fields.Reference(
        selection=[("wms.pallet", "Palette")],
        string="Palette",
        index=True,
        tracking=True,
        help="Référence molle vers wms.pallet — voir le docstring du modèle "
        "pour la décision d'architecture. Renseignée lorsque la dérogation "
        "porte sur une palette précise.",
    )
    product_id = fields.Many2one(
        comodel_name="product.product",
        string="Article",
        index=True,
        tracking=True,
        help="Renseigné uniquement lorsque la dérogation ne porte pas sur une "
        "palette précise (mouvement sans palette — stock propre de l'entrepôt).",
    )
    location_id = fields.Many2one(
        comodel_name="stock.location",
        check_company=True,
        string="Emplacement",
        required=True,
        index=True,
        tracking=True,
    )
    justification = fields.Text(required=True)
    user_id = fields.Many2one(
        comodel_name="res.users",
        string="Demandeur",
        required=True,
        readonly=True,
        copy=False,
    )
    derogation_datetime = fields.Datetime(
        string="Horodatage",
        required=True,
        readonly=True,
        copy=False,
    )
    confirmed_by_id = fields.Many2one(
        comodel_name="res.users",
        string="Confirmée par",
        readonly=True,
        copy=False,
        help="Renseigné uniquement en régime à deux mains : le porteur de "
        "group_derogation_authorize qui a confirmé — jamais identique au "
        "demandeur.",
    )
    confirmed_datetime = fields.Datetime(readonly=True, copy=False)
    state = fields.Selection(
        selection=[
            ("draft", "Brouillon (régime à deux mains)"),
            ("active", "Active"),
            ("regularized", "Régularisée"),
            ("cancelled", "Annulée"),
        ],
        default="active",
        required=True,
        index=True,
        copy=False,
        tracking=True,
    )
    is_flagged = fields.Boolean(
        string="Affectation exceptionnelle en cours",
        compute="_compute_is_flagged",
        help="Vrai tant que le signalement doit rester visible : dérogation "
        "active, ou régularisée mais dont le transfert correctif n'est "
        "pas encore validé (le tag ne disparaît qu'à la validation, pas à "
        "la seule planification).",
    )
    corrective_move_id = fields.Many2one(
        comodel_name="stock.move",
        string="Transfert correctif",
        readonly=True,
        copy=False,
    )
    corrective_dest_location_id = fields.Many2one(
        comodel_name="stock.location",
        check_company=True,
        string="Chambre corrective visée",
        help="Destination du transfert correctif. Doit être "
        "compatible : le transfert ferme l'anomalie, il ne la déplace pas "
        "vers une autre incompatibilité.",
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self.env.company,
        required=True,
        index=True,
    )
    can_cancel = fields.Boolean(
        string="Can Cancel",
        compute="_compute_can_cancel",
        help="Whether the current user may cancel this derogation.",
    )

    _check_couple = models.Constraint(
        "CHECK ((pallet_ref IS NOT NULL AND product_id IS NULL) "
        "OR (pallet_ref IS NULL AND product_id IS NOT NULL))",
        "Une dérogation sanitaire porte sur une palette OU un article, "
        "jamais les deux ni aucun des deux (INV-017).",
    )

    @api.depends("state", "corrective_move_id.state")
    def _compute_is_flagged(self):
        for derog in self:
            derog.is_flagged = derog.state == "active" or (
                derog.state == "regularized"
                and bool(derog.corrective_move_id)
                and derog.corrective_move_id.state != "done"
            )

    @api.depends("pallet_ref", "product_id", "location_id", "derogation_datetime")
    @api.depends_context("tz", "uid", "lang")
    def _compute_display_name(self):
        # Sans nom propre, le titre serait « wms.zone.derogation,5 » (recette
        # MKZ) : la palette ou l'article, l'emplacement, le jour.
        for derog in self:
            subject = (
                derog.pallet_ref.exists() if derog.pallet_ref else derog.product_id
            )
            parts = [subject.display_name or _("Dérogation sanitaire")]
            if derog.location_id:
                parts.append(derog.location_id.display_name)
            if derog.derogation_datetime:
                local = fields.Datetime.context_timestamp(
                    derog, derog.derogation_datetime
                )
                # Le jour au format de la langue du lecteur, pas en ISO.
                parts.append(format_date(self.env, local.date()))
            derog.display_name = " — ".join(parts)

    @api.depends("state", "user_id", "company_id.wms_derogation_two_hands")
    @api.depends_context("uid")
    def _compute_can_cancel(self):
        for derog in self:
            derog.can_cancel = derog.state in ("draft", "active") and not (
                derog._wms_cancel_refusal()
            )

    @api.constrains("justification")
    def _check_justification_not_blank(self):
        """Ceinture et bretelles au-delà de required=True (failure_mode 2 du
        Design Governance) : une chaîne d'espaces passerait le NOT NULL sans
        porter la moindre substance."""
        for derog in self:
            if not (derog.justification or "").strip():
                raise ValidationError(
                    _(
                        "Une dérogation sanitaire exige une justification "
                        "non vide."
                    )
                )

    @api.model_create_multi
    def create(self, vals_list):
        user = self.env.user
        has_request = user.has_group("wms_security.group_derogation_request")
        has_authorize = user.has_group("wms_security.group_derogation_authorize")
        two_hands = self.env.company.wms_derogation_two_hands
        for vals in vals_list:
            # failure_mode 3 (escalade de privilèges) : l'ACL seule ne
            # suffit pas, cette vérification explicite est la seconde ligne.
            if not self.env.su and not (has_request or has_authorize):
                raise AccessError(
                    _(
                        "Seul un porteur de "
                        "wms_security.group_derogation_request ou "
                        "group_derogation_authorize peut créer une "
                        "dérogation sanitaire.")
                )
            justification = (vals.get("justification") or "").strip()
            if not justification:
                raise ValidationError(
                    _(
                        "Une dérogation sanitaire exige une justification "
                        "non vide."
                    )
                )
            # Nominative et horodatée dès la création, jamais reprises du
            # payload appelant (INV-016) : sans quoi un appel ORM direct
            # pourrait usurper l'identité ou la date.
            vals["user_id"] = user.id
            vals["derogation_datetime"] = fields.Datetime.now()
            vals.setdefault("company_id", self.env.company.id)
            if two_hands or not (self.env.su or has_authorize):
                # INV-084 : le réglage ajoute une étape, il n'en retire
                # aucune — même un porteur d'autorisation passe par draft.
                # Hors réglage, celui qui ne peut que demander (l'Opérateur,
                # décision du 2026-10-03) dépose une demande en brouillon,
                # confirmée par un autre porteur de l'autorisation
                # (action_confirm) : il n'est plus refusé.
                vals["state"] = "draft"
            else:
                vals["state"] = "active"
        derogations = super().create(vals_list)
        derogations.filtered(lambda d: d.state == "active")._wms_notify_active()
        return derogations

    def write(self, vals):
        # La société se fixe à la création, comme l'emplacement qu'elle couvre :
        # la règle des sociétés ne filtre qu'avant l'écriture, et une dérogation
        # active passée à une autre société sortait l'alerte sanitaire de la
        # sienne. Aucun flux du serveur ne la change ; le superutilisateur garde
        # la main.
        if (
            "company_id" in vals
            and not self.env.su
            and self.filtered(lambda d: d.company_id.id != vals["company_id"])
        ):
            raise ValidationError(
                _(
                    "The company of a sanitary derogation is set at its creation "
                    "and never changes: create a new derogation in the right company."
                )
            )
        internal = self.env.context.get("wms_zone_derogation_internal_write")
        if internal is not _INTERNAL_WRITE:
            for frozen_field in ("user_id", "derogation_datetime"):
                if frozen_field in vals:
                    raise ValidationError(
                        _(
                            "%s est nominatif et horodaté à la création : "
                            "il ne se modifie jamais après coup.",
                            frozen_field,
                        )
                    )
            # Fix cycle 1 (F-1/F-2, dp-reviews/TASK-054-fix-request.md) : la
            # même garde doit couvrir les champs de transition d'état, sous
            # peine de laisser un write() ORM/RPC direct court-circuiter le
            # contrôle métier (groupe authorize + identité distincte) qui
            # n'existait jusqu'ici que dans action_confirm(), ainsi que le
            # signalement (is_flagged) qui ne doit retomber qu'en passant
            # par action_plan_corrective_transfer(). Les transitions d'état
            # restent atteignables uniquement via action_confirm(),
            # action_cancel(), action_plan_corrective_transfer() et
            # create() — chacune pose ce contexte interne avant d'écrire.
            # corrective_move_id en est : le vider faisait tomber is_flagged
            # d'une dérogation régularisée sans transfert validé (sonde des
            # droits du 2026-10-21).
            for guarded_field in (
                "state",
                "confirmed_by_id",
                "confirmed_datetime",
                "corrective_move_id",
            ):
                if guarded_field in vals:
                    raise ValidationError(
                        _(
                            "%s ne se modifie jamais par écriture directe "
                            ": passez par action_confirm, action_cancel "
                            "ou action_plan_corrective_transfer.",
                            guarded_field,
                        )
                    )
            # Fix cycle 2 (F-3, dp-reviews/TASK-054-fix-request.md) : ces
            # trois champs *définissent le couple* que la dérogation
            # protège (INV-017). Sans cette garde, n'importe quel porteur
            # de group_derogation_request OU group_derogation_authorize
            # (write=1 pour les deux, aucune ir.rule de propriété — voir
            # security/wms_zone_security.xml) peut détourner une
            # dérogation active créée par un tiers en la retargetant vers
            # un couple jamais examiné ni justifié, sans jamais passer par
            # create() (qui, lui, refuse déjà à un request-only seul
            # d'activer une dérogation). Fixé à la création uniquement,
            # jamais modifiable ensuite, active ou non — INV-017 s'applique
            # pour toute la durée de vie de l'objet.
            for guarded_field in ("product_id", "location_id", "pallet_ref"):
                if guarded_field in vals:
                    raise ValidationError(
                        _(
                            "%s définit le couple protégé par la "
                            "dérogation sanitaire : il est fixé à la "
                            "création et ne se modifie plus jamais "
                            "ensuite. Créez une nouvelle dérogation, "
                            "justifiée pour ce nouveau couple, plutôt que "
                            "de réécrire celle-ci.",
                            guarded_field,
                        )
                    )
            # La justification est ce qu'un coordinateur a examiné et
            # confirmé : le demandeur la précise tant que la demande est en
            # brouillon, plus après la décision.
            if "justification" in vals and self.filtered(
                lambda d: d.state != "draft"
            ):
                raise ValidationError(
                    _(
                        "La justification d'une dérogation sanitaire se fige "
                        "à sa confirmation : créez une nouvelle dérogation "
                        "plutôt que de réécrire celle-ci."
                    )
                )
        return super().write(vals)

    def unlink(self):
        """L'historique ne s'efface pas (failure_mode 5) :
        ``cancelled`` est le seul chemin sanctionné, quel que soit le rôle
        de l'appelant — y compris un manager, pour ne jamais dépendre d'une
        exception de groupe qui viendrait rouvrir la suppression."""
        raise ValidationError(
            _(
                "Une dérogation sanitaire ne se supprime jamais : utilisez "
                "l'action Annuler pour la tracer comme annulée."
            )
        )

    def action_confirm(self):
        """Confirmation à deux mains (INV-083) : réservée à
        group_derogation_authorize, et l'identité doit différer de celle du
        demandeur — le contrôle porte sur l'acte, jamais sur le profil."""
        user = self.env.user
        for derog in self:
            if derog.state != "draft":
                raise ValidationError(
                    _("Seule une dérogation en brouillon peut être confirmée.")
                )
            if not self.env.su and not user.has_group(
                "wms_security.group_derogation_authorize"
            ):
                raise AccessError(
                    _(
                        "Seul un porteur de "
                        "wms_security.group_derogation_authorize peut "
                        "confirmer une dérogation."
                    )
                )
            if derog.user_id.id == user.id:
                raise ValidationError(
                    _(
                        "le confirmateur doit être distinct du demandeur "
                        "(%s). Un même utilisateur ne peut pas "
                        "s'auto-confirmer, même s'il cumule les deux "
                        "droits.",
                        derog.user_id.display_name,
                    )
                )
            derog.with_context(wms_zone_derogation_internal_write=_INTERNAL_WRITE).write(
                {
                    "state": "active",
                    "confirmed_by_id": user.id,
                    "confirmed_datetime": fields.Datetime.now(),
                }
            )
        self.filtered(lambda d: d.state == "active")._wms_notify_active()

    def action_cancel(self):
        for derog in self:
            if derog.state not in ("draft", "active"):
                raise ValidationError(
                    _(
                        "Seule une dérogation en brouillon ou active peut "
                        "être annulée."
                    )
                )
            refusal = derog._wms_cancel_refusal()
            if refusal:
                raise AccessError(refusal)
        self.with_context(wms_zone_derogation_internal_write=_INTERNAL_WRITE).write(
            {"state": "cancelled"}
        )

    def action_plan_corrective_transfer(self):
        """Planifie un mouvement interne vers une chambre
        compatible et régularise la dérogation dès la planification — c'est
        la lecture littérale du Scope/Inclus de TASK-054 (« créant un
        mouvement interne ... et passant la dérogation en regularized »).
        Le tag (``is_flagged``), lui, ne retombe qu'à la validation du
        mouvement (FLOW-012), via la dépendance de calcul sur
        ``corrective_move_id.state``."""
        self.ensure_one()
        if self.state != "active":
            raise ValidationError(
                _("Seule une dérogation active peut être régularisée.")
            )
        if not self.corrective_dest_location_id:
            raise ValidationError(
                _(
                    "Choisissez la chambre de destination du transfert "
                    "correctif avant de le planifier."
                )
            )
        product = self._wms_couple_product()
        source = self._wms_couple_location()
        dest = self.corrective_dest_location_id
        # Défensif : un transfert correctif vers une chambre elle-même
        # incompatible déplacerait l'anomalie au lieu de la clore.
        # ignore_derogation=True : la dérogation qu'on est en train de
        # régulariser couvre justement ce couple et ne doit pas laisser
        # passer un transfert qui reste sur la même chambre incompatible.
        self.env["stock.move"]._wms_check_zone_pair(
            product, dest, pallet_ref=self.pallet_ref or False, ignore_derogation=True
        )
        move_vals = {
            # Odoo 19 removed stock.move.name (19.0 migration hazard,
            # verified in TASK-051) — passing it raises ValueError.
            "product_id": product.id,
            "product_uom_qty": self._wms_couple_qty(),
            "uom_id": product.uom_id.id,
            "location_id": source.id,
            "location_dest_id": dest.id,
            "company_id": self.company_id.id,
        }
        move = self.env["stock.move"].create(move_vals)
        self.with_context(wms_zone_derogation_internal_write=_INTERNAL_WRITE).write(
            {"state": "regularized", "corrective_move_id": move.id}
        )
        return {
            "type": "ir.actions.act_window",
            "res_model": "stock.move",
            "view_mode": "form",
            "res_id": move.id,
            "target": "current",
        }

    def _wms_cancel_refusal(self):
        """Why the current user may not cancel this derogation, or False.

        Cancelling an active derogation drops its flag and its daily alert
        while the product stays in the incompatible zone: it is an act of the
        authorisation, held to the same group and, when the company runs the
        two-hands regime, to a user other than the requester. A requester
        still withdraws his own draft."""
        self.ensure_one()
        user = self.env.user
        if self.env.su or (self.state == "draft" and self.user_id == user):
            return False
        if not user.has_group("wms_security.group_derogation_authorize"):
            return _(
                "Only a user allowed to authorise sanitary derogations can "
                "cancel this derogation; a requester can cancel only his own "
                "draft."
            )
        if (
            self.state == "active"
            and self.company_id.wms_derogation_two_hands
            and self.user_id == user
        ):
            return _(
                "Under the two-hands regime, the requester (%s) cannot cancel "
                "the derogation he requested: another user allowed to "
                "authorise derogations must do it.",
                self.user_id.display_name,
            )
        return False

    def _wms_couple_product(self):
        self.ensure_one()
        if self.pallet_ref:
            return self.pallet_ref.product_id
        return self.product_id

    def _wms_couple_location(self):
        self.ensure_one()
        if self.pallet_ref:
            return self.pallet_ref.location_id
        return self.location_id

    def _wms_couple_qty(self):
        self.ensure_one()
        if self.pallet_ref and "residual_carton_qty" in self.pallet_ref._fields:
            return self.pallet_ref.residual_carton_qty or 1.0
        return 1.0

    def _wms_notify_active(self):
        """Trace lisible au chatter dès l'activation. N'ajoute aucun
        logging applicatif (observability_impact: none, TASK-054) : c'est
        une donnée métier consultable, pas un journal technique —
        ``auditlog`` (data/auditlog_data.xml) couvre l'historique complet
        exigé de la dérogation."""
        for derog in self:
            derog.message_post(
                body=_(
                    "Dérogation sanitaire activée par %(user)s pour "
                    "%(couple)s → %(location)s.",
                    user=derog.user_id.display_name,
                    couple=(
                        derog.pallet_ref.display_name
                        if derog.pallet_ref
                        else derog.product_id.display_name
                    ),
                    location=derog.location_id.display_name,
                )
            )

    @api.model
    def action_run_derogation_alert(self):
        """Cron quotidien, sur le patron de
        wms_stock_snapshot.action_run_dlc_alert() : une mail.activity par
        dérogation active sans alerte déjà posée."""
        derogations = self.search([("state", "=", "active")])
        if not derogations:
            _logger.info("wms_zone_constraint: no active derogation to alert")
            return
        alert_type = self.env["mail.activity.type"].search(
            [("name", "=", _ALERT_ACTIVITY_NAME)], limit=1
        )
        if not alert_type:
            alert_type = self.env["mail.activity.type"].create(
                {
                    "name": _ALERT_ACTIVITY_NAME,
                    "summary": _ALERT_ACTIVITY_NAME,
                    "category": "default",
                    "res_model": "wms.zone.derogation",
                    "delay_count": 0,
                    "delay_unit": "days",
                }
            )
        created = 0
        skipped = 0
        for derog in derogations:
            existing = self.env["mail.activity"].search_count(
                [
                    ("res_model", "=", "wms.zone.derogation"),
                    ("res_id", "=", derog.id),
                    ("activity_type_id", "=", alert_type.id),
                ]
            )
            if existing:
                skipped += 1
                continue
            derog.activity_schedule(
                activity_type_id=alert_type.id,
                summary=_("Dérogation sanitaire active depuis le %(date)s")
                % {"date": fields.Date.to_string(derog.derogation_datetime.date())},
                date_deadline=fields.Date.context_today(self),
                user_id=derog.user_id.id,
            )
            created += 1
        _logger.info(
            "wms_zone_constraint: derogation alert created=%d skipped=%d",
            created,
            skipped,
        )
