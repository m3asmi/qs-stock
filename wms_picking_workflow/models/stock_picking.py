# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
# Vocabulaire du projet (dp-docs/domain/UBIQUITOUS_LANGUAGE.md) :
#   `Reception 3PL`, `Declared value`, `Reception control sheet`.
#
# wms_picking_workflow does NOT re-declare _inherit = ["stock.picking",
# "tier.validation"]. That mixin inheritance is already provided by the
# stock_picking_tier_validation consumer module (TASK-020). This module
# depends on that consumer and only contributes:
#   - the reception and shipping validation res.groups
#     (security/wms_picking_workflow_groups.xml) and their in-place rule below
#   - tier.definition seed records (data/tier_definition_data.xml)
#   - auditlog.rule seed record (data/auditlog_rule_data.xml)
#   - picking form view extension (views/stock_picking_views.xml)
#   - the N3 condition carried by `wms_n3_requis` below
#
# The mixin fields (need_validation, validated, review_ids, ...) and the
# button_validate gate remain inherited from stock_picking_tier_validation.
from copy import deepcopy

from markupsafe import Markup
from lxml import etree

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.orm.identifiers import NewId

from .rejection_capability import with_rejection_capability


class StockPicking(models.Model):
    """Condition du troisième niveau de validation.

    ``base_tier_validation`` compose les paliers d'une réception au moment de
    ``request_validation()``, en évaluant le ``definition_domain`` de chaque
    ``tier.definition`` avec ``filtered_domain`` — donc en Python, sur
    l'enregistrement. Un champ calculé y est lisible, et c'est ce qui permet
    d'exprimer une règle métier là où le domaine ne sait écrire qu'une
    comparaison.

    Le champ n'est **pas stocké**, par décision (D-095-2) : il est recalculé à
    chaque lecture, donc il ne traîne jamais une valeur écrite hier. Un champ
    stocké exigerait un ``@api.depends`` sur ``wms.reception.control``, modèle
    optionnel que ce module ne peut pas viser, et une colonne restée en arrière
    retirerait N3 sans que rien ne le signale.

    Cela ne suffit pourtant pas : le circuit ne se compose qu'**une fois**, à
    ``request_validation()``. Une réception dont la valeur déclarée monte après
    coup garderait les paliers composés trop tôt — d'où le contrôle de
    ``button_validate`` plus bas.
    """

    _inherit = "stock.picking"

    wms_n3_requis = fields.Boolean(
        string="Validation finale requise",
        compute="_compute_wms_n3_requis",
        help="Indique si la réception exige la validation du responsable "
        "logistique, selon le réglage de la société et la règle du cahier "
        "des charges.",
    )
    wms_n3_verrouille = fields.Boolean(
        string="Validation finale verrouillée",
        default=False,
        readonly=True,
        copy=False,
        help="Posé dès qu'un circuit a été composé alors que la validation "
        "finale était exigée. Il ne retombe jamais : une exigence née une fois "
        "ne se retire pas en abaissant la valeur ou le seuil.",
    )

    wms_n3_valeur_retenue = fields.Float(
        string="Valeur déclarée au moment du circuit",
        digits=(16, 2),
        readonly=True,
        copy=False,
        help="Valeur déclarée telle qu'elle était quand le circuit a été "
        "composé. Conservée pour que l'on puisse dire, après coup, sur quel "
        "montant l'exigence a été jugée — et non sur quel montant la réception "
        "a fini par porter.",
    )

    def write(self, vals):
        """Faire tenir la promesse du verrou, que ``readonly`` n'applique pas.

        ``readonly=True`` ne vit que dans la description envoyée au client :
        le serveur ne le vérifie nulle part à l'écriture (``_check_field_access``
        applique les groupes de champ, pas ``readonly``). Sans cette garde,
        n'importe quel profil disposant de l'écriture sur la réception pouvait
        remettre le verrou à faux — puis, ``restart_validation()`` d'OCA n'étant
        protégé par aucun groupe, recomposer un circuit sans validation finale.

        La garde porte sur l'invariant, pas sur un droit : elle vaut aussi sous
        ``sudo()``, car « une exigence née une fois ne se retire pas » est une
        règle métier, non une question d'habilitation.
        """
        if "wms_n3_verrouille" in vals and not vals["wms_n3_verrouille"]:
            verrouillees = self.filtered("wms_n3_verrouille")
            if verrouillees:
                raise UserError(
                    _(
                        "La validation finale a été exigée sur "
                        "%(picking)s : cette exigence ne se retire pas. Elle a "
                        "été inscrite quand le circuit a été composé, et la "
                        "retirer reviendrait à faire entrer la marchandise avec "
                        "une approbation de moins que ce que la règle demande.",
                        picking=", ".join(verrouillees.mapped("display_name")),
                    )
                )
        if "picking_type_id" not in vals:
            return super().write(vals)
        new_type = self.env["stock.picking.type"].browse(vals["picking_type_id"])
        new_is_reception = new_type.code == "incoming" and new_type.company_id.wms_3pl
        locked_leaving_reception = self.filtered(
            lambda picking: picking.picking_type_id != new_type
            and picking.wms_n3_verrouille
            and picking.picking_type_code == "incoming"
            and picking.company_id.wms_3pl
            and not new_is_reception
        )
        if locked_leaving_reception:
            self.check_access("write")
            raise UserError(
                _(
                    "Final reception validation is locked on this transfer; "
                    "its operation type must remain a 3PL reception."
                )
            )
        changing_receptions = self.filtered(
            lambda picking: picking.review_ids
            and picking.state in self._state_from
            and picking.picking_type_id != new_type
            and (
                new_is_reception
                or picking.picking_type_code == "incoming"
                and picking.company_id.wms_3pl
            )
        )
        if not changing_receptions:
            return super().write(vals)
        self.check_access("write")
        # OCA freezes operation fields while reviews exist. The operation
        # change makes those reviews obsolete, so remove them first and keep
        # the reset and write atomic if a later stock guard refuses the change.
        with self.env.cr.savepoint():
            for picking in changing_receptions:
                picking.restart_validation()
            return super().write(vals)

    @api.depends(
        "picking_type_code",
        "wms_valeur_declaree",
        "wms_n3_verrouille",
        "company_id.wms_3pl",
        "company_id.wms_n3_mode",
        "company_id.wms_seuil_n3",
        "company_id.wms_taux_ecart_n3",
    )
    def _compute_wms_n3_requis(self):
        # Hors société logistique 3PL, ni la règle ni un verrou posé avant ne
        # l'exigent : aucun palier ne s'y applique.
        for picking in self:
            picking.wms_n3_requis = (
                picking.wms_n3_verrouille or picking._wms_n3_is_required()
            ) and (picking.company_id or self.env.company).wms_3pl

    def _wms_n3_is_required(self):
        """La règle N3, dans l'ordre où le métier l'énonce.

        Hors réception, le palier n'a pas lieu d'être : les paliers de sortie
        ont leurs propres définitions et ne passent pas par ici. Hors société
        logistique 3PL (``res.company.wms_3pl``), aucun palier ne s'applique.
        """
        self.ensure_one()
        if self.picking_type_code != "incoming":
            return False
        company = self.company_id or self.env.company
        if not company.wms_3pl:
            return False
        # INV-146 : tant que le mode n'a pas été basculé délibérément, toute
        # réception exige N3 — le comportement d'avant cette tâche.
        if company.wms_n3_mode != "conditionnel":
            return True
        if self.wms_valeur_declaree > company.wms_seuil_n3:
            return True
        # Si l'écart n'est pas mesurable, la moitié de la règle est aveugle :
        # exiger N3 plutôt que de conclure « pas d'écart » à partir de rien.
        # Désinstaller le module de contrôle de réception affaiblirait sinon un
        # contrôle obligatoire, sans le moindre signal.
        if not self._wms_n3_gap_measurable():
            return True
        return self._wms_n3_ecart_ratio() > company.wms_taux_ecart_n3

    def _wms_n3_control_sheet(self):
        """La fiche de contrôle physique de cette réception, s'il y en a une.

        Une réception n'en porte qu'une : `wms.reception.control` pose une
        contrainte d'unicité sur `picking_id`.
        """
        self.ensure_one()
        if "wms.reception.control" not in self.env:
            return None
        if isinstance(self.id, NewId):
            return None
        # sudo : la lecture ne sert qu'à mesurer un écart sur la réception
        # courante, et le circuit se compose parfois pour un profil dont la
        # règle société ne couvre pas la fiche.
        return (
            self.env["wms.reception.control"]
            .sudo()
            .search([("picking_id", "=", self.id)], limit=1)
        )

    def _wms_n3_gap_measurable(self):
        """L'écart est-il mesurable, ou la règle est-elle aveugle de ce côté ?"""
        self.ensure_one()
        return bool(self._wms_n3_control_sheet())

    def _wms_n3_ecart_ratio(self):
        """Écart entre palettes annoncées et reçues, en pourcentage.

        C'est le seul écart que le système calcule : la valeur déclarée est un
        agrégat des palettes **reçues**, et aucune valeur annoncée n'existe à
        laquelle la comparer. Point d'extension unique et déclaré (D-095-3) :
        si l'entrepôt mesure son écart autrement, cette méthode est la seule à changer.

        Retourne ``0.0`` — jamais une exception — quand la fiche de contrôle
        n'existe pas, quand le module optionnel qui la porte n'est pas
        installé, ou quand rien n'a été annoncé : une réception sans annonce
        n'a pas d'écart, elle a une absence de référence.
        """
        self.ensure_one()
        control = self._wms_n3_control_sheet()
        if not control:
            return 0.0
        if not control.announced_pallet_qty:
            # Rien d'annoncé et rien reçu : pas d'écart. Rien d'annoncé mais des
            # palettes sur le quai : c'est l'écart maximal, pas son absence — le
            # rapporter à zéro laisserait passer l'anomalie la plus grave.
            # `inf` et non 100 : le taux autorisé peut valoir 100, et
            # `100.0 > 100.0` est faux — la borne rendait alors muette
            # l'anomalie que ce branchement existe précisément pour attraper.
            return 0.0 if not control.received_pallet_qty else float("inf")
        return abs(control.gap_pallet_qty) / control.announced_pallet_qty * 100.0

    def request_validation(self):
        """Verrouiller l'exigence à l'instant où le circuit se compose.

        `restart_validation()` d'OCA n'est protégé par aucun groupe : sans ce
        verrou, quiconque peut écrire sur la réception ramènerait la valeur
        déclarée sous le seuil — le recalcul d'un champ stocké ne bute pas sur
        le verrou d'écriture d'OCA —, relancerait la validation et obtiendrait
        un circuit sans validation finale. Une exigence née une fois ne se
        retire donc plus : elle est inscrite sur la réception, et le domaine du
        palier la relit telle quelle.

        Bouton public : seul qui peut écrire sur les transferts demande leur
        validation, N3 ou non ; le verrou ne s'écrit (en sudo) que là où OCA
        compose le circuit.
        """
        self.check_access("write")
        for picking in self:
            if (
                not picking.wms_n3_verrouille
                and picking._check_state_from_condition()
                and picking._wms_n3_is_required()
            ):
                picking.sudo().write(
                    {
                        "wms_n3_verrouille": True,
                        "wms_n3_valeur_retenue": picking.wms_valeur_declaree,
                    }
                )
        return super().request_validation()

    # ------------------------------------------------------------------
    # À la place — décisions de l'exploitant du 2026-09-23, du 2026-10-08 et
    # du 2026-10-15
    # ------------------------------------------------------------------
    # Écart assumé à la règle N3 : le titulaire de la validation finale peut
    # approuver seul une réception, à la place de la validation de la
    # réception encore ouverte. Rien d'autre ne s'approuve à la place de
    # quiconque : rien n'est au-dessus de la validation finale, un groupe de
    # réception n'agit jamais sur un palier de sortie, et l'expédition n'a
    # qu'une validation (une approbation par flux, 2026-10-15).
    # Ces approbations restent visibles : chaque palier remplacé porte le
    # titulaire en done_by et un commentaire qui le dit.
    # « Porter » un palier s'entend comme ``base_tier_validation`` lit les
    # approbateurs : membres directs ou hérités du groupe
    # (``all_user_ids`` en Odoo 20).
    # Les groupes de chaque opération, du premier palier au dernier ; une
    # opération d'un seul palier n'a rien à remplacer et n'y figure pas.
    _WMS_STEP_GROUPS = (
        (
            "wms_picking_workflow.group_n2_chef_entrepot",
            "wms_picking_workflow.group_n3_resp_logistique",
        ),
    )

    def _wms_lower_level_reviews(self, reviews, user):
        """Paliers ouverts que ``user`` approuve à la place de leur titulaire :
        ceux d'un groupe placé plus bas, dans la même opération, qu'un groupe
        dont il est membre, et dont il n'est pas lui-même approbateur."""
        lower = []
        for xmlids in self._WMS_STEP_GROUPS:
            steps = [self.env.ref(xmlid) for xmlid in xmlids]
            held = [rank for rank, step in enumerate(steps) if step in user.all_group_ids]
            if held:
                lower += steps[: max(held)]
        replaced = self.env["res.groups"].union(lower)
        return reviews.filtered(
            lambda review: review.status in ("waiting", "pending")
            and review.definition_id.reviewer_group_id in replaced
            and user not in review.reviewer_ids
        )

    def _get_sequences_to_approve(self, user):
        sequences = super()._get_sequences_to_approve(user)
        open_reviews = self.review_ids.filtered(
            lambda review: review.status in ("waiting", "pending")
        )
        in_place = self._wms_lower_level_reviews(open_reviews, user)
        if not in_place:
            return sequences
        # Un palier supérieur agit à tout moment : les paliers qu'il remplace
        # et le sien propre (s'il figure au circuit) lui sont ouverts ensemble.
        own = open_reviews.filtered(lambda review: user in review.reviewer_ids)
        return sorted(set(sequences) | set((in_place | own).mapped("sequence")))

    def _add_tier_validation_label(self, node, params):
        label = super()._add_tier_validation_label(node, params)
        approval = label.xpath(".//button[@name='validate_tier']")
        if approval:
            approval_allowed = etree.Element("field")
            approval_allowed.set("name", "wms_reception_approval_allowed")
            approval_allowed.set("invisible", "1")
            label.insert(0, approval_allowed)
            button = approval[0]
            reception_button = deepcopy(button)
            button.set("invisible", "not can_review or picking_type_code == 'incoming'")
            reception_button.set("string", "Approuver la réception")
            reception_button.set(
                "invisible",
                "not can_review or picking_type_code != 'incoming' or "
                "not wms_reception_approval_allowed",
            )
            button.addnext(reception_button)
        return label

    wms_reception_approval_allowed = fields.Boolean(
        compute="_compute_wms_reception_approval_allowed"
    )

    @api.depends("create_uid", "picking_type_code", "company_id.wms_3pl")
    @api.depends_context("uid")
    def _compute_wms_reception_approval_allowed(self):
        for picking in self:
            picking.wms_reception_approval_allowed = not (
                picking._wms_is_reception_creator_approver(self.env.user)
            )

    def _wms_is_reception_creator_approver(self, user):
        self.ensure_one()
        return (
            self.env.uid != SUPERUSER_ID
            and user != self.env.ref("base.user_admin")
            and self.picking_type_code == "incoming"
            and self.company_id.wms_3pl
            and self.create_uid == user
        )

    def _wms_check_reception_creator_approval(self):
        self.ensure_one()
        if self._wms_is_reception_creator_approver(self.env.user):
            raise UserError(
                _(
                    "The user who created this reception cannot approve its "
                    "validation. Ask another authorized approver."
                )
            )

    def _wms_check_reception_admin_approval_access(self, tiers=False):
        """The process privilege never overrides a picking write restriction."""
        self.ensure_one()
        if tiers and any(
            review.model != self._name or review.res_id != self.id
            for review in tiers
        ):
            raise AccessError(_("The review does not belong to this picking."))
        administrator = (
            self.picking_type_code == "incoming"
            and self.company_id.wms_3pl
            and self.env.user.has_group("wms_picking_workflow.group_reception_admin")
        )
        if administrator:
            self.check_access("write")
        return administrator

    def _wms_reception_admin_reviews(self, decision):
        """Derive the active tiers from the same sequence rule as OCA's buttons."""
        self.ensure_one()
        sequences = self._get_sequences_to_approve(self.env.user)
        reviews = self.review_ids.filtered(
            lambda review: review.status in ("waiting", "pending")
            and (
                review.sequence in sequences
                or decision == "validate" and review.approve_sequence_bypass
            )
        )
        own = reviews.filtered(lambda review: self.env.user in review.reviewer_ids)
        if decision == "reject":
            return own.sorted("sequence", reverse=True)
        in_place = self._wms_lower_level_reviews(reviews, self.env.user)
        return (in_place | own).sorted("sequence", reverse=True)

    def _validate_tier(self, tiers=False):
        self.ensure_one()
        self._wms_check_shipment_tier_action(tiers)
        if self._wms_check_reception_admin_approval_access(tiers):
            tiers = self._wms_reception_admin_reviews("validate")
        self._wms_check_reception_creator_approval()
        user = self.env.user
        in_place = self._wms_lower_level_reviews(tiers or self.review_ids, user)
        if in_place:
            levels = ", ".join(in_place.definition_id.reviewer_group_id.mapped("name"))
            note = _(
                "Approuvé par %(user)s à la place de %(levels)s.",
                user=user.name,
                levels=levels,
            )
            # sudo : le palier supérieur n'a pas l'écriture sur un palier dont il n'est
            # pas approbateur ; la décision est tracée ci-dessous.
            in_place.sudo().write(
                {
                    "status": "approved",
                    "done_by": user.id,
                    "reviewed_date": fields.Datetime.now(),
                    "comment": note,
                }
            )
            self.sudo().message_post(body=note)
        return super()._validate_tier(tiers)

    def validate_tier(self):
        self.ensure_one()
        # Refuse before OCA can open a comment wizard for this approval.
        self._wms_check_reception_creator_approval()
        return super().validate_tier()

    def reject_tier(self):
        """Ask for a reason only when rejecting a 3PL reception or shipment."""
        self.ensure_one()
        if not self.company_id.wms_3pl or self.picking_type_code not in (
            "incoming",
            "outgoing",
        ):
            return super().reject_tier()
        sequences = self._get_sequences_to_approve(self.env.user)
        reviews = self.review_ids.filtered(lambda review: review.sequence in sequences)
        self._wms_check_shipment_tier_action(reviews)
        self._wms_check_reception_admin_approval_access(reviews)
        return self._add_comment("reject", reviews)

    def _rejected_tier(self, tiers=False, reason=None):
        self.ensure_one()
        self._wms_check_shipment_tier_action(tiers)
        if self._wms_check_reception_admin_approval_access(tiers):
            tiers = self._wms_reception_admin_reviews("reject")
        if not self.company_id.wms_3pl or self.picking_type_code not in (
            "incoming",
            "outgoing",
        ):
            return super()._rejected_tier(tiers)
        if not isinstance(reason, str) or not reason.strip():
            raise UserError(_("Enter a reason before rejecting this validation."))
        reason = reason.strip()
        reviews = (tiers or self.review_ids).filtered(
            lambda review: review.status in ("waiting", "pending")
            and self.env.user in review.reviewer_ids
        )
        # OCA builds the rejection notice inside _rejected_tier, from the
        # review's current comment. Keep the comment and decision atomic if
        # a caller catches an error and commits its outer transaction.
        with self.env.cr.savepoint():
            reviews.write({"comment": reason})
            result = super()._rejected_tier(
                with_rejection_capability(tiers or self.review_ids)
            )
            rejected = reviews.filtered(lambda review: review.status == "rejected")
            if rejected:
                self.message_post(
                    body=Markup("<p>%s: %s</p>") % (_("Validation rejected"), reason)
                )
        return result

    def _wms_check_shipment_tier_action(self, tiers=False):
        """Bind reviews to this picking; outgoing administrators also need write access."""
        self.ensure_one()
        if tiers and tiers - self.review_ids:
            raise AccessError(_("Reviews must belong to this transfer."))
        if self.picking_type_code != "outgoing" or not self.company_id.wms_3pl:
            return
        if self.env.user.has_group("wms_security.group_shipment_administrator"):
            self.check_access("write")

    def button_validate(self):
        """Refuser une réception dont le circuit a été composé avant la règle.

        ``base_tier_validation`` ne compose les paliers qu'une fois, à
        ``request_validation()``, et ne les recompose jamais seul. En mode
        conditionnel, une réception dont la valeur déclarée était encore sous le
        seuil au moment de la demande garde donc un circuit sans validation
        finale — et se validerait avec une approbation quand bien même la
        valeur a depuis largement dépassé le seuil. C'est exactement le
        contournement que la règle N3 vise.
        """
        self._wms_check_n3_tier_present()
        return super().button_validate()

    def _wms_check_n3_tier_present(self):
        """Le palier N3 doit figurer au circuit de toute réception qui l'exige.

        La présence se juge sur le **groupe de validation**, pas sur l'identité
        de l'enregistrement : une définition de palier se copie légitimement
        par société, et comparer les enregistrements ferait alors crier ce
        contrôle sur un circuit pourtant complet.
        """
        reference = self.env.ref(
            "wms_picking_workflow.tier_def_incoming_n3", raise_if_not_found=False
        )
        group = self.env.ref(
            "wms_picking_workflow.group_n3_resp_logistique",
            raise_if_not_found=False,
        )
        if not reference and not group:
            return
        for picking in self:
            # Sans circuit demandé, il n'y a rien de périmé : le mixin le
            # composera à la règle du moment.
            if not picking.review_ids or not picking.wms_n3_requis:
                continue
            definitions = picking.review_ids.definition_id
            # Le palier se reconnaît à son **groupe** de validation : une
            # définition se copie légitimement par société, et juger sur la
            # seule identité ferait crier ce contrôle sur un circuit pourtant
            # complet. Le repli sur le rang a été retiré : `tier.definition`
            # donne 30 par défaut à toute définition, si bien que n'importe quel
            # palier ajouté satisfaisait la garde — y compris un palier confié à
            # un relecteur nommé, qui ne porte aucun groupe. Une garde toujours
            # vraie ne garde rien.
            if group and group in definitions.reviewer_group_id:
                continue
            raise UserError(
                _(
                    "La réception %(picking)s exige désormais la validation du "
                    "responsable logistique, mais son circuit a été demandé "
                    "avant que ce soit le cas. Relancez la validation pour "
                    "recomposer les paliers, puis faites approuver la "
                    "validation de la réception et la validation finale.",
                    picking=picking.display_name,
                )
            )
