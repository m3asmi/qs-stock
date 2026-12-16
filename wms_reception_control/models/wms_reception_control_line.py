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
    pallet_lot_id = fields.Many2one(
        comodel_name="wms.pallet.lot",
        string="Pallet Lot",
        index="btree_not_null",
        # Un lot compté à zéro quitte la palette à la validation : sa ligne
        # de contrôle reste, et garde son identité dans ``pallet_lot_key``.
        ondelete="set null",
        copy=False,
        domain="[('pallet_id', '=', pallet_id)]",
        help="Lot of the pallet this line controls. A multi-lot pallet, "
        "accepted by the company setting, is controlled with one line per lot.",
    )
    pallet_lot_key = fields.Integer(
        string="Pallet Lot Key",
        readonly=True,
        copy=False,
        help="Server-managed identity of the controlled pallet lot, kept when "
        "a lot counted at zero leaves the pallet at validation.",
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
        # La précision du prix au kilo de la palette, déclarée par
        # wms_3pl_billing ; sans lui, la palette n'a pas de prix et Odoo
        # retombe sur deux décimales (decimal.precision.precision_get).
        digits="WMS Price per kg",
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
    # Tableau papier du contrôle à quai (tâche 69, point 3, 17 novembre 2026) :
    # une ligne par palette avec la référence de l'article, la date du
    # contrôle, la température relevée, les statuts qualité et préparation.
    product_default_code = fields.Char(
        related="product_id.default_code",
        string="Reference",
    )
    # Sans valeur pour les lignes d'avant ce champ : la migration crée la
    # colonne vide, la valeur par défaut ne sert qu'aux lignes nouvelles.
    control_date = fields.Date(
        string="Control Date",
        default=fields.Date.context_today,
        copy=False,
    )
    # Une température non relevée s'écrit 0 (Float sans vide) : pas de somme.
    temperature = fields.Float(
        string="Temperature (°C)",
        digits=(16, 1),
        aggregator=None,
        help="Temperature measured on the pallet.",
    )
    quality_status = fields.Selection(
        selection=[
            ("conform", "Compliant"),
            ("damaged_packaging", "Damaged packaging"),
            ("out_of_temperature", "Out of temperature"),
            ("other", "Other (see observation)"),
        ],
        string="Quality Status",
        default="conform",
        required=True,
        help="Any status other than Compliant requires an observation and a "
        "line With reserve or Non-compliant.",
    )
    preparation_status = fields.Selection(
        selection=[
            ("conform", "Pallet compliant"),
            ("to_redo", "To redo (wrapping, strapping, stacking)"),
        ],
        string="Preparation Status",
        default="conform",
        required=True,
        help="Compliant: the pallet is wrapped and stable. To redo requires "
        "an observation.",
    )
    oversized_pallet = fields.Boolean(
        string="Oversized Pallet",
        default=False,
        help="Physical oversized pallet observed at reception; does not block control.",
    )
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
    # Dit, dans les listes de lignes, ce qui manque à une ligne « À
    # compléter » ; les formulaires le disent déjà.
    missing_reason = fields.Char(
        string="Missing Data",
        compute="_compute_missing_reason",
    )

    _carton_qty_non_negative = models.Constraint(
        "CHECK(carton_qty >= 0)",
        "A control line cannot declare a negative carton count.",
    )
    _quantity_non_negative = models.Constraint(
        "CHECK(quantity >= 0)",
        "A control line cannot declare a negative quantity.",
    )
    # Décision du 11 octobre 2026 : une palette multi-lots se contrôle une
    # ligne par lot. La base garantit qu'une palette est reçue une fois, soit
    # entière, soit une fois par lot, jamais les deux : deux lignes d'une même
    # palette s'excluent si leurs « portées » se chevauchent. Une ligne
    # entière (sans lot de palette) couvre tous les lots, une ligne par lot
    # ne couvre que le sien. Types range natifs : aucune extension requise.
    _pallet_received_once = models.Constraint(
        "EXCLUDE USING gist ("
        "int4range(pallet_id, pallet_id, '[]') WITH &&, "
        # Un champ Integer vide est écrit 0 par l'ORM : 0 et NULL = palette
        # entière.
        "(CASE WHEN COALESCE(pallet_lot_key, 0) = 0 "
        "THEN int4range(NULL, NULL) "
        "ELSE int4range(pallet_lot_key, pallet_lot_key, '[]') END) WITH &&)",
        "A pallet can only be physically received once: as a whole, or once "
        "per lot.",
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

    @api.constrains("quality_status", "preparation_status", "observation")
    def _check_quality_observation(self):
        """Même règle que la réserve : un constat qualité ou une palette à
        refaire se motive par une observation."""
        for line in self:
            if (
                line.quality_status != "conform"
                or line.preparation_status == "to_redo"
            ) and not (line.observation or "").strip():
                raise ValidationError(
                    _(
                        "A line whose quality status is not Compliant, or "
                        "whose pallet is to redo, must carry an observation."
                    )
                )

    @api.constrains("quality_status", "line_status")
    def _check_quality_status(self):
        for line in self:
            if line.quality_status != "conform" and line.line_status not in (
                "with_reserve",
                "non_conform",
            ):
                raise ValidationError(
                    _(
                        "A line whose quality status is not Compliant must be "
                        "With reserve or Non-compliant."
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
        "control_id",
        "pallet_id",
        "pallet_lot_id",
        "product_id",
        "company_id",
        "lot_id",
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
        allocation = self.pallet_lot_id
        siblings = self.search(
            [("pallet_id", "=", pallet.id), ("id", "!=", self.id)]
        )
        if siblings and not allocation:
            raise ValidationError(
                _("A pallet can only be physically received once.")
            )
        if siblings.filtered(lambda line: not line.pallet_lot_key):
            raise ValidationError(
                _(
                    "A pallet controlled as a whole cannot also be controlled "
                    "lot by lot."
                )
            )
        if siblings.filtered(lambda line: line.pallet_lot_key == allocation.id):
            raise ValidationError(
                _("A lot of a pallet can only be physically received once.")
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
        multi_lot = len(pallet.lot_line_ids) > 1
        if multi_lot and not self.company_id.wms_accept_multi_lot_pallet:
            raise ValidationError(
                _(
                    "A multi-lot pallet requires a dedicated controlled "
                    "exception before reception."
                )
            )
        if multi_lot and not allocation:
            raise ValidationError(
                _(
                    "Each control line of a multi-lot pallet must name the "
                    "pallet lot it controls."
                )
            )
        if allocation and allocation.pallet_id != pallet:
            raise ValidationError(
                _("The controlled pallet lot must belong to the line pallet.")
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

    @api.depends("missing_lot", "missing_dlc")
    @api.depends_context("lang")
    def _compute_missing_reason(self):
        for line in self:
            reasons = []
            if line.missing_lot:
                reasons.append(_("Lot missing."))
            if line.missing_dlc:
                reasons.append(_("Expiry date missing."))
            line.missing_reason = " ".join(reasons)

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

    # pylint: disable-next=missing-return  # super() is the parent's write, past the guard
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

    @api.onchange("quality_status")
    def _onchange_quality_status(self):
        """Un constat qualité propose « Avec réserve » ; « Non conforme »
        reste au choix de l'opérateur."""
        for line in self:
            if line.quality_status != "conform" and line.line_status in (
                "conform",
                "to_complete",
            ):
                line.line_status = "with_reserve"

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
            if line.pallet_lot_id.pallet_id != pallet:
                line.pallet_lot_id = False
            if not pallet or not pallet.product_id:
                continue
            line.product_id = pallet.product_id

    @api.onchange("validated_location_id")
    def _onchange_wms_capacity_warning(self):
        """Avertir d'un emplacement retenu au-delà de sa capacité, sans bloquer.

        Décision du 11 octobre 2026. La règle est celle du moteur optionnel
        ``wms_location_engine`` : sans lui, rien n'est vérifié.
        """
        if "wms.location.engine" not in self.env:
            return None
        # La ligne elle-même ne retient pas la position contre sa palette.
        engine = self.env["wms.location.engine"].with_context(
            wms_exclude_control_line_ids=self._origin.ids
        )
        warning = engine.wms_capacity_warning(
            self.validated_location_id,
            self.product_id,
            self.uom_id._compute_quantity(
                self.quantity or self.carton_qty, self.product_id.uom_id
            )
            if self.uom_id and self.product_id
            else self.quantity or self.carton_qty,
            package=self.pallet_id.package_id,
            pallet=self.pallet_id,
        )
        return {"warning": warning} if warning else None

    @api.model
    def _wms_retaining_domain(self, location):
        """Lignes qui retiennent ``location`` pour leur palette.

        Celles d'une fiche encore ouverte : sa réception n'est ni faite — la
        palette est alors en stock, et le stock occupe la position — ni
        annulée. Une palette dont une ligne est non conforme entre entière en
        quarantaine, quel que soit l'emplacement retenu
        (``stock.picking._wms_control_destination``) : aucune de ses lignes,
        même conforme (palette multi-lots), ne retient rien. Les lignes
        ``wms_exclude_control_line_ids`` du contexte, celle qu'on saisit, ne
        comptent pas.
        """
        open_reception = ("control_id.picking_id.state", "not in", ("done", "cancel"))
        quarantined = self.search(
            [open_reception, ("line_status", "=", "non_conform")]
        ).pallet_id
        return [
            ("validated_location_id", "=", location.id),
            open_reception,
            ("pallet_id", "not in", quarantined.ids),
            (
                "id",
                "not in",
                list(self.env.context.get("wms_exclude_control_line_ids", ())),
            ),
        ]

    @api.model
    def _wms_lines_retaining(self, location):
        """Lu par ``wms_location_engine`` : une position « vide seulement »
        retenue ici est occupée pour les autres palettes."""
        return self.search(self._wms_retaining_domain(location))

    @api.model_create_multi
    def create(self, vals_list):
        if any("pending_lot_id" in vals for vals in vals_list):
            raise AccessError(_("The pending lot identity is server-managed."))
        if any("pallet_lot_key" in vals for vals in vals_list):
            raise AccessError(_("The pallet lot identity is server-managed."))
        vals_list = [
            dict(vals, pallet_lot_key=vals.get("pallet_lot_id") or False)
            for vals in vals_list
        ]
        controls = self.env["wms.reception.control"].browse(
            [vals.get("control_id") for vals in vals_list]
        )
        controls._lock_and_refresh_state()
        if controls.filtered(lambda control: control.state == "validated"):
            raise AccessError(
                _("Lines cannot be added to a validated reception control.")
            )
        controls._check_lines_editable()
        lines = super().create(vals_list)
        lines.pallet_id._wms_ensure_package()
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
        (old_controls | destination)._check_lines_editable()
        if "pending_lot_id" in vals:
            raise AccessError(_("The pending lot identity is server-managed."))
        if "pallet_lot_key" in vals:
            raise AccessError(_("The pallet lot identity is server-managed."))
        if "pallet_id" in vals:
            self._wms_check_announced_pallet_kept(vals["pallet_id"])
        if "pallet_lot_id" in vals:
            vals = dict(vals, pallet_lot_key=vals["pallet_lot_id"] or False)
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
        if set(vals) == {"oversized_pallet"}:
            # This nonblocking observation changes no stock/control evidence:
            # approved reception tiers and the line's status remain intact.
            return res
        if "pallet_id" in vals:
            self.pallet_id._wms_ensure_package()
            self._wms_drop_unused_packages(old_pallets - self.pallet_id)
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

    def _wms_check_announced_pallet_kept(self, pallet_id):
        """Les marchandises annoncées restent sur leur palette annoncée.

        Mettre une autre palette sur la ligne d'une palette annoncée par un
        listing ferait passer ses marchandises sur une palette que le listing
        ne connaît pas : l'annonce de la palette ne serait plus comptée, ni
        son écart lu. Seul un responsable de stock la remplace. Une palette
        ajoutée en plus du listing reste permise au magasinier (décision du
        17 octobre 2026) ; elle a son colis dès sa ligne et se scanne au
        rangement (décision du 12 novembre 2026).
        """
        if self.env.su or self.env.user.has_group("stock.group_stock_manager"):
            return
        leaving = self.filtered(lambda line: line.pallet_id.id != pallet_id).pallet_id
        if leaving & self._wms_announced_pallets(leaving):
            raise AccessError(
                _(
                    "The pallet of this line is announced on the listing: only "
                    "a stock manager can put the goods on another pallet."
                )
            )

    @api.model
    def _wms_announced_pallets(self, pallets):
        """Celles de ``pallets`` qu'une ligne de listing annonce.

        ``sudo`` : seul le lien listing → palette, écrit par le serveur, est lu.
        """
        return (
            self.env["wms.reception.listing.line"]
            .sudo()
            .with_context(active_test=False)
            .search([("pallet_id", "in", pallets.ids)])
            .pallet_id
        )

    def unlink(self):
        self.lock_for_update()
        self.invalidate_recordset()
        self.control_id._lock_and_refresh_state(allow_referencing=False)
        if self.filtered(lambda line: line.control_id.state == "validated"):
            # Read under the lock just taken, before the approvals go: @api.ondelete would
            # follow both.
            # pylint: disable-next=no-raise-unlink
            raise AccessError(
                _("Lines of a validated reception control cannot be deleted.")
            )
        self.control_id._check_lines_editable()
        controls = self.control_id
        pallets = self.pallet_id
        controls._invalidate_tier_approvals()
        result = super().unlink()
        self._wms_drop_unused_packages(pallets)
        controls._sync_gap_observation()
        controls._recompute_reserves()
        pallets.invalidate_recordset(["wms_missing_lot", "wms_missing_dlc"])
        return result

    @api.model
    def _wms_drop_unused_packages(self, pallets):
        """Le colis né avec la ligne part avec elle, s'il est resté vide.

        Décision de Rachid du 12 novembre 2026 : la ligne de contrôle donne
        son colis à sa palette (``wms.pallet._wms_ensure_package``). Une palette
        qui n'est plus sur aucune ligne avant la validation perd ce colis,
        supprimé, quand il porte son nom et ne tient ni stock, ni ligne de
        stock, ni autre palette. Une palette annoncée garde celui du listing ;
        une palette déjà reçue une fois garde le sien, que ses mouvements
        visent.
        """
        pallets = pallets.exists().filtered(
            lambda pallet: pallet.state == "draft"
            and pallet.package_id
            and pallet.package_id.name == pallet.name
        )
        if not pallets:
            return
        # ``sudo`` : toute ligne, même illisible pour l'utilisateur, garde le
        # colis de sa palette ; seul le lien ligne → palette est lu.
        still_controlled = (
            self.sudo().search([("pallet_id", "in", pallets.ids)]).pallet_id.ids
        )
        pallets = pallets.filtered(lambda pallet: pallet.id not in still_controlled)
        pallets -= self._wms_announced_pallets(pallets)
        packages = pallets.package_id
        if not packages:
            return
        move_lines = self.env["stock.move.line"].search(
            [
                "|",
                ("package_id", "in", packages.ids),
                ("result_package_id", "in", packages.ids),
            ]
        )
        others = (
            self.env["wms.pallet"]
            .with_context(active_test=False)
            .search([("package_id", "in", packages.ids), ("id", "not in", pallets.ids)])
        )
        unused = packages.filtered(lambda package: not package.quant_ids) - (
            move_lines.package_id | move_lines.result_package_id | others.package_id
        )
        if not unused:
            return
        pallets.filtered(lambda pallet: pallet.package_id in unused).write(
            {"package_id": False}
        )
        unused.unlink()

    # pylint: disable-next=missing-return  # super() is the parent's write, past the guard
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

    # pylint: disable-next=missing-return  # super() is the parent's write, past the guard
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
            if line.pallet_lot_id:
                # Une ligne par lot de palette : chacune son lot d'attente,
                # sinon deux lots de palette sans nom en partageraient un.
                name = "%s-%s" % (name, line.pallet_lot_id.id)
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

    # pylint: disable-next=missing-return  # super() is the parent's write, past the guard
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

    def _wms_pallet_lot_values(self):
        self.ensure_one()
        return {
            "lot_id": (self.lot_id or self.pending_lot_id).id,
            "expiry_date": self.expiry_date,
            "carton_qty": self.carton_qty,
            "residual_carton_qty": self.carton_qty,
        }

    def _sync_pallet_tracking(self):
        """Keep the pallet's lot lines aligned with physical evidence.

        A line controlling one lot of the pallet (``pallet_lot_id``) writes
        that lot only; the pallet then holds the sum of its lots, all written
        in one go so that the pallet's lot total holds at every write.

        A lot or a whole pallet counted at zero (absent, or not yet counted
        in blind reception) shows what its listing announced, even after an
        earlier count (``_wms_restore_announced_cartons``): a pallet and its
        lot lines carry at least one carton.
        """
        by_lot = self.filtered(
            lambda line: line.pallet_lot_id.pallet_id == line.pallet_id
        )
        counted = self.filtered(lambda line: line.carton_qty > 0)
        (self - counted).filtered("pallet_id")._wms_restore_announced_cartons()
        for pallet, lines in (counted & by_lot).grouped("pallet_id").items():
            cartons = {line.pallet_lot_id: line.carton_qty for line in lines}
            pallet.write(
                {
                    "carton_qty": sum(
                        cartons.get(allocation, allocation.carton_qty)
                        for allocation in pallet.lot_line_ids
                    ),
                    "lot_line_ids": [
                        (1, line.pallet_lot_id.id, line._wms_pallet_lot_values())
                        for line in lines
                    ],
                }
            )
        for line in counted - by_lot:
            pallet = line.pallet_id
            values = line._wms_pallet_lot_values()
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

    def _wms_restore_announced_cartons(self):
        """Give lines counted at zero their pallet back as the listing announced it.

        Each pallet lot these lines control takes back its own announcement
        (``announced_*``, stored by the listing confirmation): a count can
        write a lot or a technical pending lot onto it, which a reset must
        not leave behind. A pallet lot without an announcement (entered by
        hand, recreated) keeps what it holds. A pallet without lot lines
        takes back the cartons of its listing lines; with no listing line
        (unannounced reception), it keeps what it holds.
        """
        for pallet, lines in self.grouped("pallet_id").items():
            allocations = pallet.lot_line_ids
            if not allocations:
                listed = lines.control_id.listing_id.line_ids.filtered(
                    lambda listing_line, pallet=pallet: (
                        listing_line.state == "imported"
                        and listing_line.pallet_id == pallet
                    )
                )
                cartons = sum(listed.mapped("quantity"))
                if cartons > 0 and pallet.carton_qty != cartons:
                    pallet.carton_qty = cartons
                continue
            if lines.filtered(
                lambda line, pallet=pallet: line.pallet_lot_id.pallet_id != pallet
            ):
                reset = allocations if len(allocations) == 1 else allocations.browse()
            else:
                reset = lines.pallet_lot_id
            restored = {}
            for allocation in reset.filtered(lambda lot: lot.announced_carton_qty > 0):
                announced = {
                    "lot_id": allocation.announced_lot_id.id,
                    "expiry_date": allocation.announced_expiry_date,
                    "carton_qty": allocation.announced_carton_qty,
                    "residual_carton_qty": allocation.announced_carton_qty,
                }
                current = {
                    "lot_id": allocation.lot_id.id,
                    "expiry_date": allocation.expiry_date,
                    "carton_qty": allocation.carton_qty,
                    "residual_carton_qty": allocation.residual_carton_qty,
                }
                if announced != current:
                    restored[allocation] = announced
            if restored:
                pallet.write(
                    {
                        "carton_qty": sum(
                            restored[allocation]["carton_qty"]
                            if allocation in restored
                            else allocation.carton_qty
                            for allocation in allocations
                        ),
                        "lot_line_ids": [
                            (1, allocation.id, values)
                            for allocation, values in restored.items()
                        ],
                    }
                )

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
