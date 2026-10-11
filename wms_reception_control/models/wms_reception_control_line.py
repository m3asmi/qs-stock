# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class WmsReceptionControlLine(models.Model):
    """Section B de la fiche — ligne de contrôle par palette.

    Chaque ligne porte le constat physique d'une palette : quantity, cartons,
    lot, DLC, poids, qualité, emplacement validé. La machine à états de la
    ligne (``line_status``) est imbriquée dans celle de la fiche : une ligne
    non conforme bloque la validation de toute la fiche (INV-061), tandis
    qu'un lot ou une DLC absents ne la bloquent jamais (INV-058).
    """

    _name = "wms.reception.control.line"
    _description = "Reception Control Line"
    _order = "control_id, sequence, id"
    _check_company_auto = True

    #: Nombre de propositions d'emplacement affichées à l'opérateur. Le métier
    #: en exige trois ; le moteur sait en classer davantage, c'est l'écran qui
    #: en montre trois.
    _WMS_SUGGESTION_SLOTS = 3

    control_id = fields.Many2one(
        comodel_name="wms.reception.control",
        string="Control Sheet",
        required=True,
        ondelete="cascade",
        index=True,
        check_company=True,
    )
    company_id = fields.Many2one(
        related="control_id.company_id",
        store=True,
        readonly=True,
        index=True,
    )
    sequence = fields.Integer(string="#", default=10)

    @api.depends("control_id.name", "pallet_id.name", "product_id.display_name")
    def _compute_display_name(self):
        """Le fil d'ariane affichait « wms.reception.control.line,2 ».

        Une ligne n'a pas de nom à elle : Odoo retombait donc sur le nom
        technique du modèle suivi de l'identifiant, ce qui ne dit rien à un
        magasinier qui vient d'ouvrir la ligne depuis sa fiche. Elle se
        désigne donc par la palette qu'elle contrôle, précédée de la fiche
        d'où elle vient, puisque le fil d'ariane sert précisément à dire où
        l'on est.

        Le repli sur l'article ne couvre pas un enregistrement en base —
        ``pallet_id`` y est obligatoire — mais la ligne en cours de saisie
        dans la liste éditable, qui n'a pas encore de palette et pour
        laquelle Odoo calcule déjà ce libellé.
        """
        for line in self:
            sujet = line.pallet_id.name or line.product_id.display_name
            if not sujet:
                sujet = _("Ligne sans palette ni article")
            line.display_name = (
                "%s / %s" % (line.control_id.name, sujet)
                if line.control_id.name
                else sujet
            )
    pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        string="Pallet",
        index=True,
        check_company=True,
        help="ID palette unique, généré par ``wms_pallet`` "
        "(contrôle Palette).",
        required=True,
    )
    product_id = fields.Many2one(
        comodel_name="product.product",
        string="Article",
        index=True,
        check_company=True,
        required=True,
    )
    quantity = fields.Float(
        string="Quantity", digits="Product Unit of Measure", default=0.0
    )
    uom_id = fields.Many2one(
        comodel_name="uom.uom",
        string="Unit of Measure",
        default=lambda self: (
            self.env.ref("uom.product_uom_unit", raise_if_not_found=False)
            or self.env["uom.uom"].search([], limit=1)
        ),
        required=True,
    )
    weight = fields.Float(string="Weight (kg)", digits="Stock Weight")
    unit_price_kg = fields.Float(
        string="Unit Price (kg)",
        digits="Product Price",
        help="Affiché, jamais utilisé pour un calcul de montant (la valeur "
        "déclarée et la couverture du risque sont portées ailleurs).",
    )
    carton_qty = fields.Integer(string="Cartons")
    lot_id = fields.Many2one(
        comodel_name="stock.lot",
        string="Lot / DLC",
        index=True,
        check_company=True,
    )
    pending_lot_id = fields.Many2one(
        comodel_name="stock.lot",
        string="Pending Lot",
        readonly=True,
        copy=False,
        index=True,
        check_company=True,
        help="Stable technical lot used for stock traceability until the "
        "physical lot is completed.",
    )
    expiry_date = fields.Date(string="Expiry (DLC)")
    suggested_location_id = fields.Many2one(
        comodel_name="stock.location",
        string="Suggested Location",
        check_company=True,
        help="Emplacement proposé automatiquement par le moteur ; il reste modifiable.",
    )
    # Règle métier : « Afficher les 3 meilleurs emplacements à l'opérateur avec
    # indication de capacité ». Le moteur classe déjà ses candidats ; ce sont
    # les rangs 2 et 3 de ce classement, et leur capacité restante, qui
    # manquaient à l'écran — l'opérateur ne voyait que le premier.
    suggested_location_2_id = fields.Many2one(
        comodel_name="stock.location",
        string="Suggested Location 2",
        check_company=True,
        help="Deuxième emplacement proposé par le moteur, par ordre de préférence.",
    )
    suggested_location_3_id = fields.Many2one(
        comodel_name="stock.location",
        string="Suggested Location 3",
        check_company=True,
        help="Troisième emplacement proposé par le moteur, par ordre de préférence.",
    )
    suggested_capacity = fields.Char(
        string="Suggested Capacity",
        readonly=True,
        help="Capacité restante de la première proposition, telle que "
        "l'opérateur doit la lire avant de choisir.",
    )
    suggested_capacity_2 = fields.Char(
        string="Suggested Capacity 2",
        readonly=True,
        help="Capacité restante de la deuxième proposition.",
    )
    suggested_capacity_3 = fields.Char(
        string="Suggested Capacity 3",
        readonly=True,
        help="Capacité restante de la troisième proposition.",
    )
    validated_location_id = fields.Many2one(
        comodel_name="stock.location",
        string="Validated Location",
        check_company=True,
        help="Emplacement validé au contrôle "
        "(compatibilité chambre contrôlée).",
    )
    observation = fields.Text(string="Observation")
    missing_lot = fields.Boolean(
        string="Lot à compléter",
        compute="_compute_missing_data",
        store=True,
        help="Aucun lot n'est renseigné sur la ligne. Une ligne conforme "
        "à qui le lot manque passe « À compléter ».",
    )
    missing_dlc = fields.Boolean(
        string="DLC à compléter",
        compute="_compute_missing_data",
        store=True,
        help="Aucune DLC n'est renseignée sur la ligne. Une ligne conforme "
        "à qui la DLC manque passe « À compléter ».",
    )
    line_status = fields.Selection(
        selection=[
            ("conform", "Conforme"),
            ("to_complete", "À compléter"),
            ("with_reserve", "Avec réserve"),
            ("non_conform", "Non conforme"),
        ],
        string="Line Status",
        default="conform",
        required=True,
        index=True,
    )

    _carton_qty_non_negative = models.Constraint(
        "CHECK(carton_qty >= 0)",
        "A control line cannot declare a negative carton count.",
    )
    _quantity_non_negative = models.Constraint(
        "CHECK(quantity >= 0)",
        "A control line cannot declare a negative quantity.",
    )
    _pallet_uniq = models.Constraint(
        "unique(pallet_id)",
        "A pallet can only be physically received once.",
    )

    @api.constrains("line_status", "observation")
    def _check_reserve_observation(self):
        for line in self:
            if (
                line.line_status in ("with_reserve", "non_conform")
                and not (line.observation or "").strip()
            ):
                raise ValidationError(
                    _(
                        "Une ligne avec réserve ou non conforme doit porter "
                        "une observation."
                    )
                )

    @api.constrains("product_id", "quantity", "uom_id")
    def _check_serial_quantity(self):
        for line in self.filtered(
            lambda candidate: candidate.product_id.tracking == "serial"
        ):
            quantity = line.uom_id._compute_quantity(
                line.quantity, line.product_id.uom_id, round=False
            )
            if line.product_id.uom_id.compare(quantity, 1.0):
                raise ValidationError(
                    _(
                        "A serial-tracked reception control line must contain "
                        "exactly one unit."
                    )
                )

    @api.constrains(
        "control_id", "pallet_id", "product_id", "company_id", "lot_id"
    )
    def _check_control_identity(self):
        for line in self:
            line._check_pallet_identity()
            if line.lot_id and line.lot_id.product_id != line.product_id:
                raise ValidationError(
                    _("The line lot must belong to the controlled product.")
                )
            line._check_control_locations()

    def _check_pallet_identity(self):
        self.ensure_one()
        pallet = self.pallet_id
        if self.search_count(
            [("pallet_id", "=", pallet.id), ("id", "!=", self.id)], limit=1
        ):
            raise ValidationError(
                _("A pallet can only be physically received once.")
            )
        if pallet.owner_id != self.control_id.owner_id:
            raise ValidationError(
                _("The pallet owner must match the reception control owner.")
            )
        if pallet.product_id != self.product_id:
            raise ValidationError(
                _("The line product must match the pallet product.")
            )
        if pallet.company_id != self.company_id:
            raise ValidationError(
                _("The pallet company must match the control company.")
            )
        if pallet.state != "draft":
            raise ValidationError(
                _("Only a draft pallet can be added to a reception control.")
            )
        if len(pallet.lot_line_ids) > 1:
            raise ValidationError(
                _(
                    "A multi-lot pallet requires a dedicated controlled "
                    "exception before reception."
                )
            )
        if (
            "picking_id" in pallet._fields
            and pallet.picking_id
            and pallet.picking_id != self.control_id.picking_id
        ):
            raise ValidationError(
                _("The pallet is already linked to another reception.")
            )

    def _check_control_locations(self):
        self.ensure_one()
        locations = (self.suggested_location_id, self.validated_location_id)
        for location in locations:
            if location and location.usage not in ("internal", "transit"):
                raise ValidationError(
                    _(
                        "A reception control location must be internal or "
                        "transit."
                    )
                )

    @api.depends("lot_id", "expiry_date")
    def _compute_missing_data(self):
        for line in self:
            line.missing_lot = not bool(line.lot_id)
            line.missing_dlc = not bool(line.expiry_date)

    @api.onchange("carton_qty")
    def _onchange_carton_qty(self):
        """Corriger les cartons corrige la quantité reçue.

        Convention constatée sur la base de recette : l'article se compte en cartons
        (1 unité = 1 carton). La quantité ne suit que si la ligne est dans
        l'unité de l'article ; dans une autre unité, elle reste à saisir.
        """
        for line in self:
            if line.product_id and line.uom_id == line.product_id.uom_id:
                line.quantity = line.carton_qty

    def _wms_follow_carton_qty(self):
        """Même règle que l'onchange, pour toute écriture serveur des cartons.

        Sans elle, un import ou un appel d'API qui corrige les cartons
        laisserait la quantité reçue à l'ancienne valeur, et c'est elle que
        la réception reçoit.
        """
        for line in self:
            if (
                line.product_id
                and line.uom_id == line.product_id.uom_id
                and line.quantity != line.carton_qty
            ):
                super(WmsReceptionControlLine, line).write(
                    {"quantity": line.carton_qty}
                )

    @api.onchange("pallet_id")
    def _onchange_pallet_id(self):
        """Dériver l'article de la palette choisie.

        `wms.pallet.product_id` est obligatoire : l'article est donc toujours
        connu dès que la palette l'est, et `product_id` est lui aussi
        obligatoire sur la ligne.

        L'article est dérivé **de façon autoritaire** : changer de palette,
        c'est changer d'article, puisqu'une palette n'en porte qu'un seul —
        l'import du listing rejette l'inverse. Ce n'est donc pas l'écrasement
        d'une saisie, c'est la conséquence du choix qu'on vient de faire.

        Ce qui n'est **pas** dérivé, et volontairement : les cartons, le lot
        et la DLC, constats physiques que la Section B existe pour établir —
        les pré-remplir avec la valeur annoncée reviendrait à proposer à
        l'opérateur de valider ce qu'il est censé vérifier ; et l'unité de
        mesure, qu'aucune contrainte ne rattache à l'article, si bien qu'y
        toucher se perdrait en silence.
        """
        for line in self:
            pallet = line.pallet_id
            if not pallet or not pallet.product_id:
                continue
            line.product_id = pallet.product_id

    @api.model_create_multi
    def create(self, vals_list):
        if any("pending_lot_id" in vals for vals in vals_list):
            raise AccessError(_("The pending lot identity is server-managed."))
        controls = self.env["wms.reception.control"].browse(
            [vals.get("control_id") for vals in vals_list]
        )
        controls._lock_and_refresh_state()
        if controls.filtered(lambda control: control.state == "validated"):
            raise AccessError(
                _("Lines cannot be added to a validated reception control.")
        )
        lines = super().create(vals_list)
        self.browse(
            [
                line.id
                for line, vals in zip(lines, vals_list)
                if "carton_qty" in vals and "quantity" not in vals
            ]
        )._wms_follow_carton_qty()
        lines.control_id._invalidate_tier_approvals()
        lines._ensure_pending_lots()
        lines._apply_status_rules()
        lines.control_id.action_start_checking()
        lines.control_id._sync_gap_observation()
        lines.control_id._recompute_reserves()
        lines._sync_pallet_tracking()
        lines._invalidate_pallet_tags()
        lines.filtered("validated_location_id")._wms_trace_location_choice()
        return lines

    def write(self, vals):
        self.lock_for_update()
        self.invalidate_recordset()
        old_controls = self.control_id
        old_pallets = self.pallet_id
        lines_with_pending_lots = self.filtered(
            lambda line: "lot_id" in vals
            and vals.get("lot_id")
            and line.pending_lot_id
        )
        destination = self.env["wms.reception.control"].browse(
            vals.get("control_id")
        )
        (old_controls | destination)._lock_and_refresh_state(
            allow_referencing="control_id" not in vals
        )
        if old_controls.filtered(
            lambda control: control.state == "validated"
        ) or destination.filtered(
            lambda control: control.state == "validated"
        ):
            raise AccessError(
                _("Lines of a validated reception control cannot be altered.")
            )
        if "pending_lot_id" in vals:
            raise AccessError(_("The pending lot identity is server-managed."))
        traced_before = (
            {
                line.id: (
                    line.control_id,
                    line.pallet_id,
                    line.validated_location_id,
                )
                for line in self
            }
            if {"control_id", "pallet_id", "validated_location_id"} & vals.keys()
            else {}
        )
        res = super().write(vals)
        if "carton_qty" in vals and "quantity" not in vals:
            self._wms_follow_carton_qty()
        (old_controls | self.control_id)._invalidate_tier_approvals()
        self._ensure_pending_lots()
        lines_with_pending_lots._reconcile_pending_lots()
        self._apply_status_rules()
        controls = old_controls | self.control_id
        controls._sync_gap_observation()
        controls._recompute_reserves()
        self._sync_pallet_tracking()
        (old_pallets | self.pallet_id).invalidate_recordset(
            ["wms_missing_lot", "wms_missing_dlc"]
        )
        if traced_before:
            self._wms_trace_location_changes(traced_before)
        return res

    def unlink(self):
        self.lock_for_update()
        self.invalidate_recordset()
        self.control_id._lock_and_refresh_state(allow_referencing=False)
        if self.filtered(lambda line: line.control_id.state == "validated"):
            raise AccessError(
                _("Lines of a validated reception control cannot be deleted.")
            )
        controls = self.control_id
        pallets = self.pallet_id
        controls._invalidate_tier_approvals()
        result = super().unlink()
        controls._sync_gap_observation()
        controls._recompute_reserves()
        pallets.invalidate_recordset(["wms_missing_lot", "wms_missing_dlc"])
        return result

    def _apply_status_rules(self):
        """Applique les règles d'état croisées de la ligne (INV-058/061).

        L'état visuel de la ligne résulte de ses champs : un lot ou une DLC
        manquants passent la ligne ``to_complete`` ; un constat explicitement
        non conforme passe ``non_conform``. Derrière chaque règle, les 12
        contrôles de la fiche restent explicites et finis.
        """
        incomplete = self.filtered(
            lambda line: (
                line.line_status in ("conform", "to_complete")
                and (line.missing_lot or line.missing_dlc)
            )
        )
        complete = self.filtered(
            lambda line: (
                line.line_status == "to_complete"
                and not line.missing_lot
                and not line.missing_dlc
            )
        )
        if incomplete:
            super(WmsReceptionControlLine, incomplete).write(
                {"line_status": "to_complete"}
            )
        if complete:
            super(WmsReceptionControlLine, complete).write(
                {"line_status": "conform"}
            )

    def _invalidate_pallet_tags(self):
        self.pallet_id.invalidate_recordset(
            ["wms_missing_lot", "wms_missing_dlc"]
        )

    def _ensure_pending_lots(self):
        """Assign one stable technical lot to tracked lines missing a lot.

        ``lot_id`` remains empty so the business-facing missing-lot tag stays
        true. ``pending_lot_id`` is the single traceability identity shared by
        the pallet, the stock move line, and the resulting quant.
        """
        pending_lines = self.filtered(
            lambda line: (
                line.product_id.tracking
                and not line.lot_id
                and (
                    not line.pending_lot_id
                    or line.pending_lot_id.product_id != line.product_id
                    or line.pending_lot_id.company_id != line.company_id
                )
            )
        )
        lot_model = self.env["stock.lot"]
        for line in pending_lines:
            name = "PENDING-%s" % line.pallet_id.name
            lot = lot_model.search(
                [
                    ("name", "=", name),
                    ("product_id", "=", line.product_id.id),
                    ("company_id", "=", line.company_id.id),
                ],
                limit=1,
            )
            if not lot:
                lot = lot_model.create(
                    {
                        "name": name,
                        "product_id": line.product_id.id,
                        "company_id": line.company_id.id,
                    }
                )
            super(WmsReceptionControlLine, line).write(
                {"pending_lot_id": lot.id}
            )

    def _get_pending_lot(self):
        """Return the line-owned pending lot, creating it when necessary."""
        self.ensure_one()
        self._ensure_pending_lots()
        return self.pending_lot_id

    def _reconcile_pending_lots(self):
        """Replace a technical pending lot once the physical lot is supplied.

        A pending lot is only a temporary traceability identity.  Before a
        control can be tier-authorized and validated, the real lot must become
        the identity on the control, canonical pallet, and pending stock move
        lines.  Clearing ``pending_lot_id`` makes the reconciliation permanent
        and prevents a later synchronization from restoring the placeholder.
        """
        for line in self.filtered(
            lambda candidate: candidate.lot_id and candidate.pending_lot_id
        ):
            pending_lot = line.pending_lot_id
            picking = line.control_id.picking_id
            picking._lock_stock_evidence()
            move_lines = picking.move_line_ids.filtered(
                lambda move_line: (
                    move_line.move_id.state != "cancel"
                    and move_line.product_id == line.product_id
                    and move_line.lot_id == pending_lot
                )
            )
            if move_lines:
                move_lines.write({"lot_id": line.lot_id.id})
            super(WmsReceptionControlLine, line).write(
                {"pending_lot_id": False}
            )

    def _sync_pallet_tracking(self):
        """Keep the pallet's sole lot line aligned with physical evidence."""
        for line in self:
            pallet = line.pallet_id
            values = {
                "lot_id": (line.lot_id or line.pending_lot_id).id,
                "expiry_date": line.expiry_date,
                "carton_qty": line.carton_qty,
                "residual_carton_qty": line.carton_qty,
            }
            if len(pallet.lot_line_ids) == 1:
                pallet.write(
                    {
                        "carton_qty": line.carton_qty,
                        "lot_line_ids": [(1, pallet.lot_line_ids.id, values)],
                    }
                )
            elif not pallet.lot_line_ids and (
                line.lot_id or line.pending_lot_id or line.expiry_date
            ):
                pallet.write(
                    {
                        "carton_qty": line.carton_qty,
                        "lot_line_ids": [(0, 0, values)],
                    }
                )
            elif not pallet.lot_line_ids:
                pallet.carton_qty = line.carton_qty

    def _suggest_location(self):
        """Contrôle Emplacement : proposition via le moteur optionnel.

        ``suggest_locations()`` est consommé quand ``wms_location_engine`` est
        installé, sans jamais devenir obligatoire — la fiche reste utilisable
        en configuration réduite.

        Trois propositions sont demandées, pas une : le métier veut que
        l'opérateur voie « les 3 meilleurs emplacements avec indication de
        capacité » et choisisse parmi eux. Les rangs non pourvus sont remis à
        vide plutôt que laissés en place — une proposition périmée affichée à
        côté d'une proposition fraîche enverrait l'opérateur au mauvais
        endroit.
        """
        for line in self:
            pallet = line.pallet_id
            if not pallet or "wms.location.engine" not in self.env:
                continue
            engine = self.env["wms.location.engine"].with_company(line.company_id)
            candidates = engine.suggest_locations(
                pallet, limit=self._WMS_SUGGESTION_SLOTS
            )
            if not candidates:
                continue
            line.write(self._wms_suggestion_values(engine, pallet, candidates))

    @api.model
    def _wms_suggestion_values(self, engine, pallet, candidates):
        """Valeurs d'écriture des trois rangs de proposition et de leur capacité."""
        values = {}
        for rank in range(1, self._WMS_SUGGESTION_SLOTS + 1):
            location = candidates[rank - 1] if len(candidates) >= rank else None
            values[self._wms_suggestion_field(rank)] = location.id if location else False
            values[self._wms_capacity_field(rank)] = (
                engine.wms_capacity_hint(pallet, location) if location else False
            )
        return values

    @api.model
    def _wms_suggestion_field(self, rank):
        """Champ portant la proposition de rang ``rank``.

        Le rang 1 garde le nom historique ``suggested_location_id`` : c'est
        celui que lisent la fiche, les vues et la recette existantes.
        """
        return "suggested_location_id" if rank == 1 else f"suggested_location_{rank}_id"

    @api.model
    def _wms_capacity_field(self, rank):
        """Champ portant l'indication de capacité de rang ``rank``."""
        return "suggested_capacity" if rank == 1 else f"suggested_capacity_{rank}"

    def _choose_suggestion(self, rank):
        """Retenir la proposition de rang ``rank`` comme emplacement validé.

        Un rang vide ne fait rien : le bouton reste inoffensif si le moteur
        n'a pas trouvé trois candidats.
        """
        field = self._wms_suggestion_field(rank)
        for line in self:
            location = line[field]
            if location:
                line.validated_location_id = location
        return True

    def _wms_trace_location_changes(self, before):
        """Tracer, après une écriture, les lignes dont l'emplacement retenu a
        changé, et celles qui ont changé de fiche ou de palette en gardant un
        emplacement retenu.

        ``before`` donne, par ligne, sa fiche, sa palette et son emplacement
        retenu avant l'écriture. Sans cette trace, la nouvelle fiche ou la
        nouvelle palette porterait un emplacement sans dire d'où il vient ni
        parmi quelles propositions il a été choisi. Réécrire la même valeur ne
        trace rien ; une écriture qui change plusieurs de ces champs ne laisse
        qu'un message par ligne.
        """
        for line in self:
            control, pallet, location = before[line.id]
            moved = line.control_id != control
            replaced = line.pallet_id != pallet
            chosen = line.validated_location_id != location
            if chosen or ((moved or replaced) and line.validated_location_id):
                line.control_id.message_post(
                    body=line._wms_location_trace_body(
                        chosen=chosen,
                        origin=control if moved else None,
                        previous_pallet=pallet if replaced else None,
                    )
                )

    def _wms_trace_location_choice(self):
        """Laisser au fil de la fiche la trace du choix d'emplacement.

        Décision du 9 octobre 2026 : chaque fois que l'emplacement retenu pour
        une palette est posé ou changé, l'historique de la fiche dit qui l'a
        choisi et quand — l'auteur et la date du message, posté au nom de
        l'utilisateur qui agit —, parmi quelles propositions, et lequel.

        ``create`` l'appelle pour les lignes nées avec un emplacement, et
        ``write`` passe par ``_wms_trace_location_changes`` : le bouton
        « Choisir », la saisie dans la fiche, dans le formulaire de ligne, un
        import ou un appel d'API laissent ainsi une trace chacun, et une seule.
        """
        for line in self:
            line.control_id.message_post(body=line._wms_location_trace_body())

    def _wms_location_trace_body(
        self, chosen=True, origin=None, previous_pallet=None
    ):
        """Ce qui vient de changer sur la ligne, puis les propositions affichées."""
        self.ensure_one()
        notes = self._wms_location_trace_notes(chosen, origin, previous_pallet)
        body = Markup("").join(Markup("<p>%s</p>") % note for note in notes)
        proposals = []
        for rank in range(1, self._WMS_SUGGESTION_SLOTS + 1):
            proposal = self[self._wms_suggestion_field(rank)]
            if not proposal:
                continue
            capacity = self[self._wms_capacity_field(rank)]
            if capacity:
                text = _(
                    "Proposal %(rank)s: %(location)s (%(capacity)s)",
                    rank=rank,
                    location=proposal.display_name,
                    capacity=capacity,
                )
            else:
                text = _(
                    "Proposal %(rank)s: %(location)s",
                    rank=rank,
                    location=proposal.display_name,
                )
            proposals.append(Markup("<li>%s</li>") % text)
        if not proposals:
            return body + Markup("<p>%s</p>") % _("No proposal.")
        return body + Markup("<ul>%s</ul>") % Markup("").join(proposals)

    def _wms_location_trace_notes(self, chosen, origin, previous_pallet):
        """Les phrases qui disent ce qui vient de changer sur la ligne.

        ``chosen`` : l'écriture a posé, changé ou retiré l'emplacement retenu.
        Le message est alors un choix, qui nomme au besoin la fiche d'origine
        (``origin``) et la palette remplacée (``previous_pallet``). Sinon la
        ligne a seulement changé de fiche ou de palette en gardant un
        emplacement choisi avant : les phrases le disent, sans faire passer
        l'auteur de ce changement pour celui du choix.
        """
        pallet = self.pallet_id.display_name
        location = self.validated_location_id.display_name
        if not chosen and not origin:
            return [
                _(
                    "Pallet %(pallet)s replaces pallet %(previous)s on this "
                    "line, whose location had already been chosen: %(location)s",
                    pallet=pallet,
                    previous=previous_pallet.display_name,
                    location=location,
                )
            ]
        if not chosen:
            notes = [
                _(
                    "Pallet %(pallet)s moved from control sheet %(sheet)s, where "
                    "its location had already been chosen: %(location)s",
                    pallet=pallet,
                    sheet=origin.display_name,
                    location=location,
                )
            ]
        elif self.validated_location_id:
            notes = [
                _(
                    "Location chosen for pallet %(pallet)s: %(location)s",
                    pallet=pallet,
                    location=location,
                )
            ]
        else:
            notes = [
                _("Chosen location removed for pallet %(pallet)s.", pallet=pallet)
            ]
        if chosen and origin:
            notes.append(
                _(
                    "Line moved from control sheet %(sheet)s.",
                    sheet=origin.display_name,
                )
            )
        if previous_pallet:
            notes.append(
                _(
                    "This line previously held pallet %(previous)s.",
                    previous=previous_pallet.display_name,
                )
            )
        return notes

    def action_suggest_location(self):
        """Bouton PDA/tablette du contrôle Emplacement."""
        self._suggest_location()
        return True

    def action_choose_suggestion_1(self):
        """Retenir la première proposition."""
        return self._choose_suggestion(1)

    def action_choose_suggestion_2(self):
        """Retenir la deuxième proposition."""
        return self._choose_suggestion(2)

    def action_choose_suggestion_3(self):
        """Retenir la troisième proposition."""
        return self._choose_suggestion(3)

    @api.constrains("validated_location_id", "product_id")
    def _check_location_compatibility(self):
        """Contrôle Compatibilité chambre avant validation d'emplacement.

        Un produit à catégorie sanitaire ne peut pas être validé sur un
        emplacement incompatible ; ``wms_zone_constraint`` porte la règle de
        compatibilité catégorie / zone.

        Comme le mouvement, il lit l'emplacement et la chambre qui le
        contient (``zone_location_id``) : un casier d'une chambre
        incompatible est refusé.
        """
        for line in self:
            if not line.validated_location_id or not line.product_id:
                continue
            product = line.product_id
            location = line.validated_location_id
            product_category = product.product_tmpl_id.wms_zone_category_id
            if not product_category:
                continue
            for checked in location | location.zone_location_id:
                location_category = checked.wms_zone_category_id
                if location_category and location_category.is_incompatible_with(
                    product_category
                ):
                    raise ValidationError(
                        _(
                            "L'article %(product)s (catégorie %(cat)s) n'est "
                            "pas compatible avec l'emplacement %(loc)s.",
                            product=line.product_id.display_name,
                            cat=product_category.display_name,
                            loc=checked.display_name,
                        )
                    )
