# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'écart de chargement — un objet, pas un message d'erreur.

Le contrôle au chargement est un point critique, et sa règle se ferme
sur « en cas d'écart, le BL définitif ne devrait pas être validé sans
traitement de l'anomalie ». Deux mots portent tout le calibrage :
*traitement*, et non interdiction. Un écart n'est donc pas un mur — c'est
une exigence de décision explicite, tracée.

D'où un modèle de premier rang plutôt qu'une exception levée à la volée :
une exception ne garde ni qui a décidé, ni pourquoi, ni ce que la demande
disait. Un BL qui part à 9 palettes au lieu de 10 doit pouvoir être justifié
des mois plus tard, quand le client contestera.

INV-130 — le BL n'est validable qu'à zéro écart ouvert. Chaque écart est
soit corrigé (il disparaît au recalcul, l'enregistrement passe
``resolved``), soit accepté avec un motif et un auteur.

Le droit d'acceptation est restreint : le réceptionniste a la
« Validation sortie » mais pas la dérogation, il constate donc l'écart sans
pouvoir l'accepter. La forme de l'acceptation reprend celle de la
dérogation sanitaire (``wms.zone.derogation``) : justification
obligatoire, identité, horodatage, aucun des trois modifiable après coup.
"""

import logging

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

_logger = logging.getLogger(__name__)

# Les six dimensions du contrôle au chargement.
DIMENSIONS = [
    ("product", "Article"),
    ("quantity", "Quantité"),
    ("lot", "Lot"),
    ("expiry", "DLC"),
    ("carton", "Cartons"),
    ("pallet", "Palettes"),
]

# Le groupe habilité à accepter un écart (coordinateur logistique et
# au-dessus). Déclaré par ce module, conféré aux trois profils concernés
# dans security/wms_scan_enforce_groups.xml.
ACCEPT_GROUP = "wms_scan_enforce.group_loading_discrepancy_accept"

# Champs posés par le moteur de comparaison ou par les actions d'acceptation.
# Une écriture directe les contournerait — c'est-à-dire contournerait le
# contrôle de droit, le motif obligatoire et l'horodatage.
_SERVER_FIELDS = {
    "state",
    "accepted_by_id",
    "accepted_datetime",
    "resolved_datetime",
    "dimension",
    "requested_value",
    "loaded_value",
    "picking_id",
    "request_id",
    "request_line_id",
    "move_id",
    "product_id",
}
_INTERNAL_WRITE_KEY = "wms_loading_discrepancy_internal_write"
# Capacité serveur d'écrire ces champs : un objet, qu'un contexte venu du RPC
# (JSON : ``True``, ``1``, ``"1"``…) ne peut pas forger. Seul
# ``_wms_internal`` la donne, au moteur de comparaison et aux actions.
_INTERNAL_WRITE_CAPABILITY = object()

# Sous-ensemble de `_SERVER_FIELDS` qui consigne la *décision* prise sur
# l'écart, par opposition au constat lui-même. Le constat est un acte du
# moteur ; la décision engage l'entrepôt sur un BL divergent de la demande
# du client, et relève du droit d'acceptation quel que soit le chemin d'écriture.
_DECISION_FIELDS = {"state", "accepted_by_id", "accepted_datetime"}


class WmsLoadingDiscrepancy(models.Model):
    _name = "wms.loading.discrepancy"
    _inherit = ["mail.thread"]
    _description = "Loading Discrepancy"
    _order = "picking_id, request_line_id, dimension, id"

    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Bon de sortie",
        required=True,
        ondelete="cascade",
        index=True,
    )
    request_id = fields.Many2one(
        comodel_name="wms.outbound.request",
        string="Demande client",
        readonly=True,
        index=True,
    )
    request_line_id = fields.Many2one(
        comodel_name="wms.outbound.request.line",
        string="Ligne demandée",
        readonly=True,
        ondelete="cascade",
        index=True,
    )
    move_id = fields.Many2one(
        comodel_name="stock.move",
        string="Mouvement chargé",
        readonly=True,
        ondelete="cascade",
    )
    product_id = fields.Many2one(
        comodel_name="product.product", string="Article", readonly=True
    )
    dimension = fields.Selection(
        selection=DIMENSIONS,
        required=True,
        readonly=True,
        index=True,
        help="La dimension sur laquelle la demande et le chargement divergent.",
    )
    requested_value = fields.Char(
        string="Demandé",
        readonly=True,
        help="Ce que la demande client porte sur cette dimension.",
    )
    loaded_value = fields.Char(
        string="Chargé",
        readonly=True,
        help="Ce que le chargement physique porte sur cette dimension.",
    )
    # Lecture seule, non stockée : la valeur enregistrée, une DLC au format de
    # la langue de l'utilisateur.
    requested_display = fields.Char(
        string="Valeur demandée",
        compute="_compute_value_display",
    )
    loaded_display = fields.Char(
        string="Valeur chargée",
        compute="_compute_value_display",
    )
    state = fields.Selection(
        selection=[
            ("open", "À traiter"),
            ("accepted", "Accepté"),
            ("resolved", "Corrigé"),
        ],
        default="open",
        required=True,
        readonly=True,
        index=True,
        tracking=True,
    )
    acceptance_reason = fields.Text(
        string="Motif d'acceptation",
        help="Obligatoire pour accepter : c'est la seule pièce qui justifiera "
        "a posteriori un BL divergent de la demande.",
    )
    accepted_by_id = fields.Many2one(
        comodel_name="res.users", string="Accepté par", readonly=True, copy=False
    )
    accepted_datetime = fields.Datetime(
        string="Accepté le", readonly=True, copy=False
    )
    resolved_datetime = fields.Datetime(
        string="Corrigé le", readonly=True, copy=False
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        related="picking_id.company_id",
        store=True,
        index=True,
        readonly=True,
    )

    # INV-130 en base, pas seulement en Python : un écart accepté sans motif
    # ni auteur est un BL injustifiable. `_sql_constraints` en liste de
    # tuples est silencieusement ignoré sur Odoo 19 — d'où models.Constraint.
    _accepted_is_justified = models.Constraint(
        "CHECK (state <> 'accepted' OR (accepted_by_id IS NOT NULL "
        "AND acceptance_reason IS NOT NULL AND btrim(acceptance_reason) <> ''))",
        "Un écart accepté porte toujours un motif et un auteur (INV-130).",
    )

    # ------------------------------------------------------------------
    # Frontière d'écriture
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        """Un écart est constaté par le moteur de comparaison, jamais saisi.

        Le contrôle ne s'appuie pas sur l'ACL seule : un porteur de droits
        stock pourrait sinon fabriquer — ou, à l'inverse, ne jamais voir —
        un écart. Un écart fabriqué ne bloquerait que son auteur, mais il
        salirait la trace opposable au client.
        """
        if not self._wms_is_internal():
            raise AccessError(
                _(
                    "Un écart de chargement est constaté par la "
                    "comparaison, il ne se saisit pas à la main.")
            )
        return super().create(vals_list)

    def write(self, vals):
        decision = _DECISION_FIELDS.intersection(vals)
        if decision and not (
            self.env.su or self.env.user.has_group(ACCEPT_GROUP)
        ):
            # Le drapeau interne vit dans le contexte, et le contexte est
            # fourni par l'appelant : un client RPC peut le poser lui-même.
            # S'il suffisait, le cariste qui a chargé accepterait son propre
            # écart et se délivrerait le BL. Ce droit se vérifie donc
            # ici aussi, et pas seulement dans `action_accept` : la garde de
            # l'action protège le bouton, celle-ci protège le champ.
            raise AccessError(
                _(
                    "%(fields)s consignent la décision prise sur un écart de "
                    "chargement : seuls le coordinateur logistique, le "
                    "responsable logistique et la direction générale peuvent "
                    "les poser.",
                    fields=", ".join(sorted(decision)),
                )
            )
        forbidden = _SERVER_FIELDS.intersection(vals)
        if forbidden and not self._wms_is_internal():
            raise UserError(
                _(
                    "%(fields)s décrivent l'écart constaté et sa décision : ils "
                    "ne se réécrivent jamais directement. Passez par "
                    "« Accepter l'écart » ou corrigez le chargement.",
                    fields=", ".join(sorted(forbidden)),
                )
            )
        if "acceptance_reason" in vals and not self._wms_is_internal():
            frozen = self.filtered(lambda gap: gap.state != "open")
            if frozen:
                raise UserError(
                    _(
                        "Le motif d'un écart déjà traité est figé : il est la "
                        "justification enregistrée de la décision."
                    )
                )
        return super().write(vals)

    def _wms_is_internal(self):
        """La capacité interne, et elle seule — jamais ``env.su``.

        Se contenter de ``env.su`` laisserait un appel administrateur poser
        un écart « accepté » sans motif ni auteur, et rendrait la garde
        invérifiable en test, où l'environnement est justement superutilisateur.
        Une valeur vraie quelconque ne suffit pas non plus : le contexte vient
        de l'appelant, et un cariste qui y poserait ``True`` en RPC réécrirait
        la valeur chargée d'un écart accepté — une acceptation couvrirait alors
        n'importe quel écart.
        """
        return self.env.context.get(_INTERNAL_WRITE_KEY) is _INTERNAL_WRITE_CAPABILITY

    def _wms_internal(self):
        return self.with_context(**{_INTERNAL_WRITE_KEY: _INTERNAL_WRITE_CAPABILITY})

    # ------------------------------------------------------------------
    # Lecture
    # ------------------------------------------------------------------
    @api.depends("dimension", "requested_value", "loaded_value")
    @api.depends_context("lang")
    def _compute_display_name(self):
        labels = dict(DIMENSIONS)
        for gap in self:
            gap.display_name = _(
                "%(dimension)s : demandé %(requested)s, chargé %(loaded)s",
                dimension=labels.get(gap.dimension, gap.dimension or ""),
                requested=gap.requested_display,
                loaded=gap.loaded_display,
            )

    @api.depends("dimension", "requested_value", "loaded_value")
    @api.depends_context("lang")
    def _compute_value_display(self):
        """Les valeurs enregistrées restent ISO (clé de rapprochement) ; on les
        lit au format de la langue, comme le message de validation."""
        pickings = self.env["stock.picking"]
        for gap in self:
            gap.requested_display = pickings._wms_gap_display_value(
                gap.dimension, gap.requested_value
            )
            gap.loaded_display = pickings._wms_gap_display_value(
                gap.dimension, gap.loaded_value
            )

    def _wms_match_key(self):
        """Identité métier d'un écart, indépendante de son id.

        Elle inclut les deux valeurs : une acceptation ne couvre que l'écart
        exact qui a été présenté au coordinateur. Accepter 9 cartons sur 10
        n'autorise pas à en charger 5 — la clé change, l'ancien
        enregistrement devient obsolète et un nouvel écart ouvert apparaît.
        """
        self.ensure_one()
        return self._wms_key_of(
            {
                "dimension": self.dimension,
                "request_line_id": self.request_line_id.id,
                "move_id": self.move_id.id,
                "requested_value": self.requested_value,
                "loaded_value": self.loaded_value,
            }
        )

    @api.model
    def _wms_key_of(self, vals):
        """La même identité, lue sur les valeurs d'un écart attendu
        (``stock.picking._wms_compare_loading``) : une acceptation se
        retrouve par cette clé."""
        return (
            vals["dimension"],
            vals.get("request_line_id") or False,
            vals.get("move_id") or False,
            vals.get("requested_value") or "",
            vals.get("loaded_value") or "",
        )

    # ------------------------------------------------------------------
    # Traitement de l'anomalie
    # ------------------------------------------------------------------
    def action_accept(self):
        """Accepter l'écart : motif, identité, horodatage (forme de la dérogation)."""
        user = self.env.user
        allowed = self.env.su or user.has_group(ACCEPT_GROUP)
        for gap in self:
            if gap.state != "open":
                raise UserError(
                    _("Seul un écart à traiter peut être accepté (%s).", gap.display_name)
                )
            if not allowed:
                # Le réceptionniste constate, le coordinateur décide.
                raise AccessError(
                    _(
                        "Accepter un écart de chargement engage l'entrepôt sur un BL "
                        "divergent de la demande du client : seuls le "
                        "coordinateur logistique, le responsable logistique et "
                        "la direction générale en ont le droit."
                    )
                )
            reason = (gap.acceptance_reason or "").strip()
            if not reason:
                raise UserError(
                    _(
                        "Un écart ne s'accepte pas sans motif : indiquez ce qui "
                        "justifie le départ de la marchandise malgré l'écart "
                        "%s.",
                        gap.display_name,
                    )
                )
            gap._wms_internal().write(
                {
                    "state": "accepted",
                    "acceptance_reason": reason,
                    "accepted_by_id": user.id,
                    "accepted_datetime": fields.Datetime.now(),
                }
            )
            # Jamais silencieux : c'est cette trace qui justifie a posteriori
            # un BL divergent de la demande (Observability Impact TASK-083).
            _logger.warning(
                "loading discrepancy accepted on %s: %s | requested=%s loaded=%s "
                "| by=%s reason=%s",
                gap.picking_id.name,
                gap.dimension,
                gap.requested_value,
                gap.loaded_value,
                user.login,
                reason,
            )
            gap.picking_id.message_post(
                body=_(
                    "Écart de chargement accepté par %(user)s — "
                    "%(gap)s. Motif : %(reason)s",
                    user=user.display_name,
                    gap=gap.display_name,
                    reason=reason,
                )
            )
        return True

    def action_revoke_acceptance(self):
        """Revenir sur une acceptation : le blocage doit réapparaître."""
        user = self.env.user
        allowed = self.env.su or user.has_group(ACCEPT_GROUP)
        for gap in self:
            if gap.state != "accepted":
                raise UserError(
                    _("Seul un écart accepté peut voir son acceptation annulée.")
                )
            if not allowed:
                raise AccessError(
                    _(
                        "Annuler l'acceptation d'un écart relève du même droit "
                        "que l'accepter."
                    )
                )
            if gap.picking_id.state == "done":
                raise UserError(
                    _(
                        "Le bon de sortie %s est validé : l'acceptation qui l'a "
                        "permis fait partie de la trace du document et ne "
                        "s'annule plus.",
                        gap.picking_id.name,
                    )
                )
            previous = gap.accepted_by_id
            gap._wms_internal().write(
                {
                    "state": "open",
                    "accepted_by_id": False,
                    "accepted_datetime": False,
                }
            )
            _logger.warning(
                "loading discrepancy acceptance revoked on %s: %s (was accepted "
                "by %s), validation blocked again",
                gap.picking_id.name,
                gap.dimension,
                previous.login or "?",
            )
            gap.picking_id.message_post(
                body=_(
                    "Acceptation de l'écart « %(gap)s » annulée par %(user)s : "
                    "la validation du bon de sortie est de nouveau bloquée.",
                    gap=gap.display_name,
                    user=user.display_name,
                )
            )
        return True

    def _wms_mark_resolved(self):
        """L'écart ne se constate plus : le chargement a été corrigé."""
        for gap in self:
            _logger.info(
                "loading discrepancy resolved on %s: %s | requested=%s loaded=%s",
                gap.picking_id.name,
                gap.dimension,
                gap.requested_value,
                gap.loaded_value,
            )
        return self._wms_internal().write(
            {"state": "resolved", "resolved_datetime": fields.Datetime.now()}
        )
