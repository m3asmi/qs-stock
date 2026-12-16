# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

import logging

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import float_compare, float_round

_logger = logging.getLogger(__name__)


class StockPicking(models.Model):
    _inherit = "stock.picking"

    wms_pallet_ids = fields.One2many(
        comodel_name="wms.pallet",
        inverse_name="picking_id",
        string="Palettes",
        help="Palettes entrées par cette réception.",
    )
    wms_pallet_count = fields.Integer(
        string="Pallet Count",
        compute="_compute_wms_pallet_count",
    )

    # TASK-055 : `wms_valeur_declaree` devient un agrégat calculé des
    # palettes de la réception (une réception mélange des palettes à
    # des valeurs différentes, une saisie globale ne peut pas être juste).
    # L'inverse ne fait rien de plus que lever le readonly implicite d'un
    # champ calculé : la valeur assignée est déjà persistée par l'écriture
    # standard d'un champ stocké. Elle reste ainsi modifiable à la main tant
    # qu'aucune palette n'est liée — c'est exactement le cas des réceptions
    # historiques migrées (aucune perte de donnée ; la migration, retirée au
    # renommage des modules, est consultable dans l'historique).
    wms_valeur_declaree = fields.Float(
        string="Valeur déclarée",
        digits=(16, 2),
        compute="_compute_wms_valeur_declaree",
        inverse="_inverse_wms_valeur_declaree",
        store=True,
        init_storage="_init_wms_valeur_declaree",
        tracking=True,
        help="Somme des valeurs déclarées des palettes de la réception. Sans "
        "palette liée, conserve la valeur historique saisie (reprise de "
        "l'historique).",
    )
    # Décision du 8 octobre 2026 (« Le reste exact ») : la valeur écrite pour
    # le camion, à la main, par import ou RPC, est gardée à part de la somme
    # des palettes, qui ne la remplace jamais. Le reliquat d'une réception
    # comptée court en part (``_wms_backorder_value``).
    wms_valeur_saisie = fields.Float(
        string="Typed Value",
        digits=(16, 2),
        copy=False,
        help="Declared value written for the truck, by hand, import or RPC, "
        "kept apart from the pallet total. The backorder of a reception "
        "counted short starts from it.",
    )
    # Devise d'affichage des deux montants ci-dessus : celle de la société.
    # Non stocké, les montants restent des Float ; seul l'affichage change.
    wms_currency_id = fields.Many2one(
        related="company_id.currency_id",
        string="Devise de l'entrepôt",
    )
    wms_montant_assurance = fields.Float(
        string="Assurance estimée",
        digits=(16, 2),
        compute="_compute_wms_montant_assurance",
        store=True,
        help="Somme des couvertures du risque des palettes de la réception "
        "quand wms_3pl_billing est installé; à défaut, valeur déclarée × "
        "taux société, comme auparavant.",
    )

    @staticmethod
    def _wms_valeur_declaree_error(picking):
        # Recette client (WH/IN/00003) : le refus dit où la valeur se saisit.
        # Avec des palettes, celle de la réception est leur somme, en lecture
        # seule dans l'onglet (même condition que la vue).
        if picking.wms_pallet_ids:
            return _(
                "La valeur déclarée doit être positive pour la réception '%s'. "
                "Elle est la somme de ses palettes : ouvrez le bouton "
                "« Palettes » de la réception et saisissez la valeur déclarée "
                "de chaque palette.",
                picking.name,
            )
        return _(
            "La valeur déclarée doit être positive pour la réception '%s'. "
            "Saisissez-la dans l'onglet « Valeur & Assurance » de la réception.",
            picking.name,
        )

    # `state` a été retiré des déclencheurs : la règle porte sur la *sortie* du
    # brouillon, pas sur chaque recalcul d'état ultérieur. Le surveiller
    # rejouait la règle sur les réceptions déjà confirmées, si bien qu'une
    # réception héritée sans valeur déclarée (colonne restée NULL : le champ
    # est devenu calculé en 19.0.2.0.0 sans backfill des lignes existantes)
    # redevenait une erreur à chaque recalcul d'état. Comme le planificateur de
    # stock recalcule l'état de tous les mouvements dans une seule transaction
    # (`_action_assign` → `_recompute_state`), une seule de ces lignes
    # interrompait le planificateur pour la base entière. Le passage
    # brouillon → confirmé est donc gardé explicitement dans `action_confirm()`.
    def _wms_requires_declared_value(self):
        """Une réception d'une société logistique 3PL porte une valeur déclarée ;
        celle d'une autre société de la base reçoit comme dans Odoo."""
        self.ensure_one()
        return self.picking_type_id.code == "incoming" and self.company_id.wms_3pl

    @api.constrains("wms_valeur_declaree", "picking_type_id", "company_id")
    def _check_wms_valeur_declaree(self):
        for picking in self:
            if (
                picking._wms_requires_declared_value()
                and picking.state not in ("draft", "cancel")
                and picking.wms_valeur_declaree <= 0
            ):
                raise ValidationError(self._wms_valeur_declaree_error(picking))

    def action_confirm(self):
        # Garde-fou de la valeur déclarée au passage brouillon → confirmé (voir la note sur
        # `_check_wms_valeur_declaree`). Restreint aux réceptions encore en
        # brouillon : reconfirmer une réception héritée déjà sortie du
        # brouillon ne doit pas rouvrir une erreur que l'écran ne peut plus
        # corriger sans saisir la valeur.
        for picking in self:
            # Palette par palette d'abord : le refus nomme celles sans valeur,
            # même quand leur total est nul.
            if picking._wms_requires_declared_value() and picking.state == "draft":
                picking._wms_check_each_pallet_valued(ValidationError)
            if (
                picking._wms_requires_declared_value()
                and picking.state == "draft"
                and picking.wms_valeur_declaree <= 0
            ):
                raise ValidationError(self._wms_valeur_declaree_error(picking))
        return super().action_confirm()

    def _wms_check_each_pallet_valued(self, error_class):
        """Décision de Rachid du 4 novembre 2026 : une valeur déclarée
        nulle est refusée sur chaque palette, pas seulement sur leur total ;
        1000 + 0 ne passe plus. Mêmes moments et mêmes conditions que la règle
        du total ; le zéro reste permis en brouillon."""
        self.ensure_one()
        empty = self._wms_valued_pallets().filtered(
            lambda pallet: pallet.declared_value <= 0
        )
        if empty:
            raise error_class(
                _(
                    "La valeur déclarée doit être positive sur chaque palette de "
                    "la réception '%(picking)s' ; sans valeur : %(pallets)s. "
                    "Ouvrez le bouton « Palettes » de la réception et saisissez "
                    "la valeur déclarée de chaque palette.",
                    picking=self.name,
                    pallets=", ".join(empty.mapped("name")),
                )
            )

    @api.depends("wms_pallet_ids")
    def _compute_wms_pallet_count(self):
        for picking in self:
            picking.wms_pallet_count = len(picking.wms_pallet_ids)

    def action_view_wms_pallets(self):
        """Bouton intelligent « Palettes » : les palettes de cette réception."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Pallets"),
            "res_model": "wms.pallet",
            "view_mode": "list,form",
            "domain": [("picking_id", "=", self.id)],
            "context": {"default_picking_id": self.id},
        }

    def _wms_valued_pallets(self):
        """Les palettes qui font la valeur de la réception : toutes, sauf les
        annulées, annoncées et jamais reçues (réception close sans elles ou
        annulée), qui gardent pourtant leur lien vers elle. Lues en sudo,
        comme le calcul de la valeur : une palette qu'une règle d'accès cache à
        l'utilisateur compte quand même dans la garde."""
        self.ensure_one()
        return self.sudo().wms_pallet_ids.filtered(
            lambda pallet: pallet.state != "cancelled"
        )

    def _init_wms_valeur_declaree(self):
        """À la création de la colonne, l'installation ne calcule rien.

        Sans cela, Odoo calcule le champ sur toutes les réceptions existantes
        et vérifie la contrainte ci-dessus après le calcul : une réception
        validée avant l'installation, sans valeur déclarée, fait échouer
        l'installation. Le calcul ne donnerait d'ailleurs que la valeur
        actuelle, vide : aucune palette n'est encore liée, le lien naît avec
        ce module. Les réceptions existantes restent sans valeur, comme les
        réceptions héritées décrites plus haut.
        """
        return False

    @api.depends("wms_pallet_ids.declared_value", "wms_pallet_ids.state")
    def _compute_wms_valeur_declaree(self):
        for picking in self:
            pallets = picking._wms_valued_pallets()
            if pallets:
                picking.wms_valeur_declaree = sum(pallets.mapped("declared_value"))
            else:
                # Aucune palette liée : préserver la valeur actuelle plutôt
                # que de la remettre à zéro — réceptions historiques
                # (migration, TASK-055) et flux non palettisés.
                picking.wms_valeur_declaree = picking.wms_valeur_declaree

    def _inverse_wms_valeur_declaree(self):
        """Autorise la saisie manuelle et garde la valeur écrite à part.

        La valeur assignée est persistée par l'écriture standard du champ
        stocké (compatibilité ascendante, TASK-055). Elle devient aussi la
        valeur saisie : la somme des palettes, calculée et jamais écrite, ne
        passe pas par ici et ne la remplace donc jamais.
        """
        for value, pickings in self.grouped("wms_valeur_declaree").items():
            pickings.wms_valeur_saisie = value

    @api.depends(
        "wms_valeur_declaree",
        "wms_pallet_ids.declared_value",
        "wms_pallet_ids.state",
        "company_id.wms_taux_assurance",
    )
    def _compute_wms_montant_assurance(self):
        for picking in self:
            pallets = picking._wms_valued_pallets()
            if pallets and "risk_coverage_amount" in pallets._fields:
                # wms_3pl_billing installé : agrégat exact des couvertures
                # par palette (taux résolu contrat → société → 0,17 %).
                picking.wms_montant_assurance = sum(
                    pallets.mapped("risk_coverage_amount")
                )
            else:
                # Sans le calcul par palette (wms_3pl_billing absent, ou
                # réception sans palette) : même formule qu'avant TASK-055,
                # appliquée à l'agrégat.
                picking.wms_montant_assurance = (
                    picking.wms_valeur_declaree
                    * picking.company_id.wms_taux_assurance
                    / 100.0
                )

    def button_validate(self):
        for picking in self:
            if picking._wms_requires_declared_value():
                picking._wms_check_each_pallet_valued(UserError)
            if (
                picking._wms_requires_declared_value()
                and picking.wms_valeur_declaree <= 0
            ):
                raise UserError(
                    _(
                        "Vous devez saisir la valeur déclarée avant de valider "
                        "la réception '%s'.",
                        picking.name,
                    )
                )
        return super().button_validate()

    def _wms_check_valeur_declaree_write_allowed(self, vals):
        """Écart 13, corollaire réception : même porte que sur la palette.

        La porte vaut pour **toute** réception validée, avec ou sans palette
        liée. Avec des palettes, le champ n'est pas pour autant un simple
        agrégat de lecture : il est stocké et son inverse ne recopie rien
        (voir ``_inverse_wms_valeur_declaree``), si bien qu'une écriture
        directe — RPC, import — est persistée telle quelle et n'est reprise
        qu'au prochain recalcul, qu'aucune palette inchangée ne déclenche.
        Jusque-là la réception affiche, et la couverture du risque facture,
        une valeur qui ne vient d'aucune palette.
        """
        if "wms_valeur_declaree" not in vals or self.env.su:
            return
        value = vals["wms_valeur_declaree"]
        if not self.env.user.has_group(
            "wms_security.group_declared_value_after_validation"
        ):
            # Réécrire la somme de ses palettes ne change rien : permis.
            locked = self.filtered(
                lambda picking: picking.state == "done"
                and not (
                    picking._wms_valued_pallets()
                    and not picking._wms_differs_from_pallets(value)
                )
            )
            if locked:
                raise UserError(
                    _(
                        "La réception %(picking)s est déjà validée : la valeur "
                        "déclarée ne peut plus être modifiée que par un profil "
                        "habilité (Valeur déclarée après validation).",
                        picking=", ".join(locked.mapped("name")),
                    )
                )
        self._wms_check_pallet_aggregate_write(value)

    def _wms_differs_from_pallets(self, value):
        """``value`` s'écarte-t-elle de la somme des palettes valorisées ?"""
        self.ensure_one()
        total = sum(self._wms_valued_pallets().mapped("declared_value"))
        return bool(float_compare(value or 0.0, total, precision_digits=2))

    def _wms_check_pallet_aggregate_write(self, value=None):
        """Avec des palettes liées, la valeur est leur somme (le formulaire la
        montre en lecture seule). Une écriture directe, RPC ou import, qui s'en
        écarte resterait jusqu'au prochain changement d'une palette, et
        ramènerait la réception sous le seuil de la validation finale.
        Réécrire la somme elle-même ne change rien et reste permis. Sans
        ``value``, la valeur enregistrée est comparée aux palettes telles que
        l'écriture les a laissées : une même écriture qui change la valeur et
        une palette ne passe pas.
        """
        forged = self.filtered(
            lambda picking: picking._wms_valued_pallets()
            and picking._wms_differs_from_pallets(
                picking.wms_valeur_declaree if value is None else value
            )
        )
        if forged:
            raise UserError(
                _(
                    "La valeur déclarée de la réception %(picking)s est la somme "
                    "de ses palettes : elle se corrige sur les palettes.",
                    picking=", ".join(forged.mapped("name")),
                )
            )

    @api.model_create_multi
    def create(self, vals_list):
        pickings = super().create(vals_list)
        if not self.env.su:
            # Une réception créée avec une valeur, fournie ou par défaut du
            # contexte, et des palettes garde cette valeur : elle doit être
            # leur somme, comme à l'écriture.
            pickings._wms_check_pallet_aggregate_write()
        return pickings

    def write(self, vals):
        if "wms_valeur_declaree" in vals:
            # Réécrire la somme des palettes ne change rien : l'inverse ne
            # remplace pas la valeur saisie du camion. Réception par réception,
            # pour qu'un lot mêlé ne l'écrase pas sur celles qui ont la somme.
            same = self.filtered(
                lambda picking: picking._wms_valued_pallets()
                and not picking._wms_differs_from_pallets(vals["wms_valeur_declaree"])
            )
            if same and same != self:
                same.write(vals)
                return (self - same).write(vals)
            if same:
                vals = dict(vals)
                del vals["wms_valeur_declaree"]
        self._wms_check_valeur_declaree_write_allowed(vals)
        result = super().write(vals)
        if "wms_valeur_declaree" in vals and not self.env.su:
            self._wms_check_pallet_aggregate_write()
        return result

    @api.ondelete(at_uninstall=False)
    def _unlink_except_reception_with_pallets(self):
        """Supprimer une réception vide le lien de ses palettes.

        La clé étrangère (ON DELETE SET NULL) le fait en SQL, hors de la garde
        d'écriture de ``wms.pallet.picking_id`` : les palettes libérées
        pourraient ensuite rejoindre une autre réception. La suppression d'une
        réception qui porte des palettes demande donc le même droit que le
        changement du lien.

        Décision du 18 octobre 2026 : seul un responsable du stock peut
        supprimer une réception qui porte des palettes ; une réception sans
        palette reste supprimable par un magasinier. Les palettes sont cherchées
        en superutilisateur : une palette que l'utilisateur ne voit pas perd son
        lien tout autant.
        """
        Pallet = self.env["wms.pallet"]
        if Pallet._wms_may_change_reception_link():
            return
        pallets = Pallet.sudo().with_context(active_test=False)
        if pallets.search_count([("picking_id", "in", self.ids)], limit=1):
            raise AccessError(
                self.env._(
                    "Only a stock manager can delete a reception that carries pallets."
                )
            )

    # ── Reliquat d'une réception comptée court (8 octobre 2026) ──────────
    # ── et scission avant validation, « Séparer » (9 octobre 2026) ───────
    def _create_backorder_picking(self):
        """La nouvelle réception part de sa part de la valeur du camion.

        La valeur est posée tant qu'elle est un brouillon : Odoo y range ensuite
        les mouvements qui la suivent, et la valeur positive est exigée dès
        qu'elle en sort. Une partie qui porte des palettes vaut leur somme :
        rien ne s'écrit sur celle qui en porte déjà, et celles que
        ``wms_reception_control`` y range après coup remplacent la valeur posée
        par le calcul (les deux modules ne dépendent pas l'un de l'autre).

        Le reliquat d'une réception validée court, dont Odoo a déjà passé les
        mouvements reçus à « fait », prend le reste de la valeur
        (``_wms_backorder_value``). Une scission avant validation, dont les
        mouvements détachés arrivent par le contexte (``_create_backorder``),
        partage la valeur (``_wms_share_split_value``).
        """
        backorder = super()._create_backorder_picking()
        if self.picking_type_code != "incoming":
            return backorder
        # « Séparer » emporte aussi les lignes annulées, de quantité nulle :
        # elles ne comptent pas plus dans la part détachée que dans le total.
        detached = (
            self.env["stock.move"]
            .browse(self.env.context.get("wms_detached_move_ids", []))
            .filtered(
                lambda move: move.picking_id == self and move.state != "cancel"
            )
        )
        if detached:
            self._wms_share_split_value(backorder, detached)
        elif (
            self.move_ids.filtered(lambda move: move.state == "done")
            and not backorder.wms_pallet_ids
        ):
            backorder.wms_valeur_declaree = self._wms_backorder_value()
        return backorder

    def _create_backorder(self, backorder_moves=None, from_manual_backorder=False):
        """Le reliquat créé repart de sa propre valeur pour un second comptage.

        « Séparer » désigne les mouvements détachés, qui ne sont pas encore
        dans la nouvelle réception quand elle est créée : ils lui parviennent
        par le contexte.
        """
        pickings = self
        if from_manual_backorder and backorder_moves:
            pickings = self.with_context(wms_detached_move_ids=backorder_moves.ids)
        backorders = super(StockPicking, pickings)._create_backorder(
            backorder_moves=backorder_moves,
            from_manual_backorder=from_manual_backorder,
        )
        for backorder in backorders.filtered(
            lambda picking: picking.picking_type_code == "incoming"
        ):
            backorder.wms_valeur_saisie = backorder.wms_valeur_declaree
        return backorders

    def _wms_backorder_value(self):
        """Le reste exact de la valeur du camion, pour son reliquat.

        Valeur saisie moins valeur reçue (la somme des palettes reçues) : la
        réception et son reliquat totalisent la valeur saisie au centime, ni
        comptée deux fois ni perdue. Si les palettes reçues l'atteignent déjà,
        le prorata des quantités manquantes, comptées dans les unités de la
        réception (celles de ses mouvements, des cartons chez un client 3PL), jamais
        moins d'un centime : la valeur d'une réception confirmée doit être
        positive. Le reliquat se corrige à la main avant sa validation.
        """
        self.ensure_one()
        typed = self.wms_valeur_saisie or self.wms_valeur_declaree
        rest = float_round(typed - self.wms_valeur_declaree, precision_digits=2)
        if rest > 0:
            return rest
        missing = sum(self._get_moves_to_backorder().mapped("product_uom_qty"))
        received = sum(
            self.move_ids.filtered(lambda move: move.state == "done").mapped(
                "product_uom_qty"
            )
        )
        if not missing + received:
            return 0.0
        share = float_round(
            typed * missing / (missing + received), precision_digits=2
        )
        return max(share, 0.01)

    def _wms_share_split_value(self, detached_part, detached_moves):
        """« Séparer » avant validation : chaque partie prend sa part (9 octobre 2026).

        La partie détachée vaut la valeur saisie au prorata des quantités
        détachées, comptées dans les unités de la réception, au centime et
        jamais sous un centime ; la réception garde le reste. Les deux
        totalisent la valeur saisie, et chacune devient la valeur saisie de sa
        partie. La réception ne se réécrit que si aucune des deux parties ne
        porte de palette : une partie qui en porte vaut leur somme. Sous deux
        centimes, la réception tomberait à zéro et la règle de valeur positive
        refuse la scission, comme avant.
        """
        self.ensure_one()
        total = sum(
            self.move_ids.filtered(lambda move: move.state != "cancel").mapped(
                "product_uom_qty"
            )
        )
        if not total:
            return
        typed = self.wms_valeur_saisie or self.wms_valeur_declaree
        detached = sum(detached_moves.mapped("product_uom_qty"))
        share = max(
            float_round(typed * detached / total, precision_digits=2), 0.01
        )
        if not (self.wms_pallet_ids or detached_part.wms_pallet_ids):
            self.wms_valeur_declaree = float_round(typed - share, precision_digits=2)
        if not detached_part.wms_pallet_ids:
            detached_part.wms_valeur_declaree = share

    # ── Relevé quotidien des réceptions bloquées ────────────────────────
    # Le blocage à la confirmation n'informe que l'opérateur qui le heurte :
    # le relevé informe le responsable. Il porte sur l'état des pièces, pas
    # sur les tentatives, qu'aucune trace ne survit à leur annulation.
    _WMS_MISSING_VALUE_DIGEST_GROUP = "wms_security.group_responsable_logistique"
    # Destinataires réglés dans les paramètres d'Inventaire (ids res.partner
    # séparés par des virgules) ; vide, le groupe ci-dessus reçoit le relevé.
    _WMS_MISSING_VALUE_RECIPIENTS_PARAM = (
        "wms_reception_valuation.missing_value_recipient_ids"
    )

    @api.model
    def _wms_missing_value_pickings(self):
        """Réceptions en brouillon, sans valeur déclarée, attendues avant ce
        jour, des sociétés logistiques 3PL."""
        return self.search(
            [
                ("picking_type_code", "=", "incoming"),
                ("company_id.wms_3pl", "=", True),
                ("state", "=", "draft"),
                ("wms_valeur_declaree", "<=", 0),
                ("scheduled_date", "<", fields.Datetime.now()),
            ],
            order="scheduled_date, id",
        )

    @api.model
    def _wms_missing_value_internal_partners(self, partners):
        """Les contacts d'utilisateurs internes actifs, et d'eux seuls.

        Le relevé nomme les réceptions de tous les clients : il ne part ni à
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
    def _wms_missing_value_configured_recipients(self):
        """Les destinataires réglés du relevé, réduits aux contacts internes.

        Un contact externe trouvé dans la valeur enregistrée (posée à la main,
        ou dont l'utilisateur a changé depuis) est écarté et journalisé.
        """
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(self._WMS_MISSING_VALUE_RECIPIENTS_PARAM, "")
            or ""
        )
        ids = [
            int(tok)
            for tok in raw.replace(";", ",").split(",")
            if tok.strip().isdigit()
        ]
        partners = self.env["res.partner"].browse(ids).exists()
        internal = self._wms_missing_value_internal_partners(partners)
        skipped = partners - internal
        if skipped:
            # En superutilisateur : le nom d'un contact d'une autre société
            # reste lisible au journal.
            _logger.warning(
                "wms_reception_valuation: digest of receptions without a declared "
                "value not sent to %s, who are not contacts of internal users only",
                ", ".join(skipped.sudo().mapped("display_name")),
            )
        return internal

    @api.model
    def _wms_missing_value_company_partners(self, partners):
        """Ceux des contacts dont tous les utilisateurs actifs sont autorisés
        sur la société courante (``env.company``) : seuls à lire son relevé ;
        un contact partagé avec un utilisateur d'une autre société en est
        exclu."""
        company = self.env.company
        allowed = partners.sudo().with_context(active_test=True).filtered(
            lambda partner: partner.user_ids
            and all(company in user.company_ids for user in partner.user_ids)
        )
        return partners.browse(allowed.ids)

    @api.model
    def _wms_missing_value_recipients(self):
        """Les destinataires réglés ; sans réglage valable, les membres du
        groupe dotés d'une adresse ; à défaut, la société. Les uns et les
        autres autorisés sur la société courante."""
        configured = self._wms_missing_value_configured_recipients()
        allowed = self._wms_missing_value_company_partners(configured)
        if configured - allowed:
            _logger.info(
                "wms_reception_valuation: digest of %s not sent to %s, who are "
                "not allowed on this company",
                self.env.company.name,
                ", ".join((configured - allowed).sudo().mapped("display_name")),
            )
        if allowed:
            return allowed
        group = self.env.ref(
            self._WMS_MISSING_VALUE_DIGEST_GROUP, raise_if_not_found=False
        )
        company = self.env.company
        partners = self.env["res.partner"]
        if group:
            partners = group.sudo().user_ids.filtered(
                lambda user: user.active and company in user.company_ids
            ).partner_id.filtered("email")
            # Un contact partagé avec un utilisateur d'une autre société, non.
            partners = self._wms_missing_value_company_partners(partners)
        return partners or company.partner_id

    @api.model
    def _cron_wms_missing_value_digest(self):
        """Un relevé par société : une tâche planifiée voit les réceptions de
        toutes, et chacune ne s'adresse qu'aux siens."""
        mails = self.env["mail.mail"]
        pickings_by_company = self._wms_missing_value_pickings().grouped("company_id")
        for company, pickings in pickings_by_company.items():
            mails |= self.with_company(company)._wms_missing_value_digest(pickings)
        return mails

    @api.model
    def _wms_missing_value_digest(self, pickings):
        """Le relevé des réceptions ``pickings``, d'une seule société."""
        rows = Markup("").join(
            Markup("<li>%s — %s — %s</li>")
            % (
                picking.name,
                picking.partner_id.display_name or "",
                fields.Datetime.to_string(picking.scheduled_date),
            )
            for picking in pickings
        )
        return self.env["mail.mail"].sudo().create(
            {
                "subject": _(
                    "Réceptions bloquées sans valeur déclarée : %s", len(pickings)
                ),
                "body_html": Markup("<p>%s</p><ul>%s</ul>")
                % (
                    _(
                        "Ces réceptions attendues ne peuvent pas être confirmées "
                        "tant que leur valeur déclarée n'est pas saisie :"
                    ),
                    rows,
                ),
                "recipient_ids": [(6, 0, self._wms_missing_value_recipients().ids)],
                "auto_delete": False,
            }
        )
