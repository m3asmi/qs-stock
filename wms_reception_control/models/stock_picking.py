# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import _, api, fields, models
from odoo.exceptions import (
    AccessDenied,
    AccessError,
    LockError,
    MissingError,
    UserError,
    ValidationError,
)

from odoo.addons.wms_pallet.models.stock_quant import QUARANTINE_PACKAGES_KEY

from .reception_control_interface import has_server_guard
from .wms_reception_control import PICKING_MIRROR_FIELDS, mirror_differs


class StockPicking(models.Model):
    """Composition avec la validation de réception (TASK-062).

    ``button_validate()`` est déjà surchargé par ``wms_reception_valuation``
    (TASK-038 : contrôle de la valeur déclarée) et par le mixin
    ``tier.validation`` porté par ``wms_picking_workflow`` (TASK-021 :
    validation hiérarchique). Cette surcharge **compose**, elle ne remplace
    jamais : elle ajoute le contrôle de non-conformité (INV-061) puis appelle
    ``super()`` pour préserver les deux surcharges existantes (INV-062).

    Aucun second workflow n'est créé : la validation par le responsable
    habilité (INV-057) reste celle livrée par ``wms_picking_workflow``.
    """

    _inherit = "stock.picking"

    wms_reception_control_ids = fields.One2many(
        comodel_name="wms.reception.control",
        inverse_name="picking_id",
        string="Reception Controls",
    )
    oversize_digest_date = fields.Date(
        string="Oversized Pallet Digest Date",
        default=False,
        copy=False,
        readonly=True,
        help="Server-managed: this reception has already appeared in an oversized pallet digest.",
    )
    wms_reception_control_count = fields.Integer(
        string="Control Sheets",
        compute="_compute_wms_reception_guidance",
    )
    wms_reception_listing_id = fields.Many2one(
        comodel_name="wms.reception.listing",
        string="Client Listing",
        compute="_compute_wms_reception_guidance",
    )
    wms_reception_next_step = fields.Selection(
        selection=[
            ("control", "Control the reception"),
            ("make_ready", "Open the reception to scanning"),
            ("finish_control", "Finish the control sheet"),
            ("await_approval", "Await the approval"),
            ("validate", "Validate the reception"),
        ],
        string="Next Step",
        compute="_compute_wms_reception_guidance",
    )
    # Ce qui manque encore pour sortir la réception du brouillon (recette client
    # du 29 octobre 2026) : le refus de la confirmation, dit avant le clic.
    wms_reception_ready_blocker = fields.Char(
        string="Missing Before Scanning",
        compute="_compute_wms_reception_ready_blocker",
    )
    # Étape métier (spec R2, invariant 6) : ce que la réception attend, dans
    # les mots de l'exploitation, à la place de Brouillon / Prêt / Fait.
    wms_reception_stage = fields.Selection(
        selection=[
            ("announced", "Announced"),
            ("at_dock", "At Dock"),
            ("to_approve", "To Approve"),
            ("received", "Received"),
            ("cancelled", "Cancelled"),
        ],
        string="Reception Stage",
        compute="_compute_wms_reception_stage",
    )

    @api.depends(
        lambda self: [
            name
            for name in (
                "state",
                "picking_type_code",
                "wms_reception_control_ids",
                # Le circuit vient de wms_picking_workflow, optionnel.
                "review_ids.status",
                "validation_status",
            )
            if name.split(".")[0] in self._fields
        ]
    )
    def _compute_wms_reception_stage(self):
        """Annoncée → à quai → à approuver → reçue ; annulée à part.

        À quai : l'arrivée est enregistrée, donc la fiche de contrôle existe.
        À approuver : l'approbation de la réception est demandée ou en cours.
        Une approbation refusée ramène la réception à quai : la fiche est à
        reprendre avant une nouvelle demande. Non stocké : l'étape se lit de
        l'état de la réception, de ses fiches et de son circuit, qui vient
        d'un module optionnel.
        """
        for picking in self:
            if picking.picking_type_code != "incoming":
                picking.wms_reception_stage = False
            elif picking.state == "cancel":
                picking.wms_reception_stage = "cancelled"
            elif picking.state == "done":
                picking.wms_reception_stage = "received"
            elif not picking.wms_reception_control_ids:
                picking.wms_reception_stage = "announced"
            elif (
                "review_ids" in picking._fields
                and picking.review_ids
                and picking.validation_status != "rejected"
            ):
                picking.wms_reception_stage = "to_approve"
            else:
                picking.wms_reception_stage = "at_dock"

    @api.depends(
        "state",
        "picking_type_code",
        "wms_reception_control_ids",
        "backorder_id",
        "wms_reception_stage",
        "move_ids",
    )
    def _compute_wms_reception_guidance(self):
        """Ce que la réception attend, pour le dire sur la fiche.

        Une réception entrante ne se valide qu'après une fiche de contrôle
        physique (``button_validate``) : sans elle, « Valider » est refusé et
        rien à l'écran ne disait par où passer.
        """
        # Un reliquat (livraison en plusieurs fois) relève du listing de la
        # réception d'origine : le camion suivant est pré-rempli et aligné
        # comme le premier.
        origins = {}
        for picking in self:
            origin = picking
            while origin.backorder_id:
                origin = origin.backorder_id
            origins[picking] = origin
        listings = self.env["wms.reception.listing"].search(
            [("picking_id", "in", [origin.id for origin in origins.values() if origin.id])]
        )
        for picking in self:
            controls = picking.wms_reception_control_ids
            picking.wms_reception_control_count = len(controls)
            picking.wms_reception_listing_id = listings.filtered(
                lambda listing, p=origins[picking]: listing.picking_id == p
            )[:1]
            stage = picking.wms_reception_stage
            if stage == "announced":
                picking.wms_reception_next_step = "control"
            elif stage == "at_dock":
                # Une réception à quai restée en brouillon n'ouvre pas le
                # scan : « Marquer comme à faire » d'abord. Sans ligne, les
                # lignes naissent de la fiche à la validation.
                picking.wms_reception_next_step = (
                    "make_ready"
                    if picking.state == "draft" and picking.move_ids
                    else "finish_control"
                )
            elif stage == "to_approve":
                # Le bandeau suit le circuit (recette client du 24 octobre
                # 2026) : approbation attendue, puis la réception à valider.
                picking.wms_reception_next_step = (
                    "validate"
                    if picking.validation_status == "validated"
                    else "await_approval"
                )
            else:
                picking.wms_reception_next_step = False

    @api.depends(
        lambda self: [
            name
            for name in (
                "state",
                "move_ids",
                "picking_type_id",
                "company_id",
                # La valeur déclarée vient de wms_reception_valuation, optionnel.
                "wms_valeur_declaree",
                "wms_pallet_ids",
                "wms_pallet_ids.declared_value",
                "wms_pallet_ids.state",
            )
            if name.split(".")[0] in self._fields
        ]
    )
    # Le motif est le refus traduit : il suit la langue du lecteur.
    @api.depends_context("lang")
    def _compute_wms_reception_ready_blocker(self):
        for picking in self:
            picking.wms_reception_ready_blocker = picking._wms_ready_to_scan_blocker()

    def _wms_ready_to_scan_blocker(self):
        """Le refus que « Marquer comme à faire » opposerait, ou False.

        Seule la valeur déclarée de ``wms_reception_valuation`` est connue
        d'avance ; son message est celui du refus, qui dit où la saisir.
        """
        self.ensure_one()
        if (
            self.state == "draft"
            and "wms_valeur_declaree" in self._fields
            and self._wms_requires_declared_value()
        ):
            try:
                self._wms_check_each_pallet_valued(UserError)
            except UserError as refusal:
                return str(refusal.args[0])
            if self.wms_valeur_declaree <= 0:
                return self._wms_valeur_declaree_error(self)
        return False

    def action_wms_control_reception(self):
        """Ouvrir la fiche de contrôle de la réception, ou en ouvrir une neuve.

        La fiche neuve arrive rattachée (réception, client, heure d'arrivée) ;
        l'onchange de la réception y pose le listing et une ligne par palette
        annoncée. Il ne reste à saisir que l'immatriculation et les écarts.
        """
        self.ensure_one()
        action = {
            "type": "ir.actions.act_window",
            "name": _("Reception Control"),
            "res_model": "wms.reception.control",
            "view_mode": "form",
        }
        control = self.wms_reception_control_ids[:1]
        if control:
            action["res_id"] = control.id
            return action
        owner = self.owner_id if "owner_id" in self._fields else False
        action["context"] = {
            "default_picking_id": self.id,
            "default_owner_id": (owner or self.partner_id).id,
            "default_arrival_datetime": fields.Datetime.now(),
        }
        return action

    def action_wms_register_arrival(self):
        """« Enregistrer l'arrivée » : immatriculation et heure, au portail.

        L'arrivée s'enregistre au début, pas au déchargement (spec R2,
        invariant 7). Elle crée la fiche de contrôle ; si elle existe déjà,
        le bouton la rouvre au lieu d'en créer une seconde.
        """
        self.ensure_one()
        if self.wms_reception_control_ids:
            return self.action_wms_control_reception()
        return {
            "type": "ir.actions.act_window",
            "name": _("Register Arrival"),
            "res_model": "wms.reception.arrival",
            "view_mode": "form",
            "target": "new",
            "context": {"default_picking_id": self.id},
        }

    def _wms_confirm_at_arrival(self):
        """Rendre la réception prête au scan à l'arrivée du camion.

        Une réception annoncée par listing reste en brouillon, et le scan
        (stock_barcodes) ne s'ouvre que sur une réception confirmée. Une
        confirmation refusée (la valeur déclarée de
        ``wms_reception_valuation``) n'annule pas l'arrivée : rien de la
        confirmation n'est gardé, et la raison est rendue pour être dite.
        Accès, enregistrement disparu et verrou ne sont pas des refus
        métier : ils remontent.
        """
        self.ensure_one()
        if self.state != "draft":
            return False
        if not self.move_ids:
            # Une réception non annoncée sans ligne : rien à confirmer, et ce
            # manque passe avant tout autre refus (valeur déclarée…).
            return _("The reception has no line yet: add its lines.")
        try:
            with self.env.cr.savepoint():
                self.action_confirm()
        except (AccessDenied, AccessError, LockError, MissingError):
            raise
        except UserError as refusal:
            return str(refusal.args[0])
        if self.state == "draft":
            # Odoo rend l'assistant « demande nulle » sans confirmer quand une
            # ligne est à quantité zéro : la réception reste en brouillon.
            return _("A line of the reception has no quantity.")
        return False

    def action_wms_open_reception_controls(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Control Sheets"),
            "res_model": "wms.reception.control",
            "view_mode": "list,form",
            "domain": [("picking_id", "=", self.id)],
        }

    def action_wms_open_reception_listing(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Client Listing"),
            "res_model": "wms.reception.listing",
            "view_mode": "form",
            "res_id": self.wms_reception_listing_id.id,
        }

    def button_validate(self):
        quarantine_packages = self.env["stock.package"]
        for picking in self:
            picking.lock_for_update()
            picking.invalidate_recordset()
            # Fiche de contrôle et circuit : la réception d'une société
            # logistique 3PL seulement ; les autres reçoivent comme dans Odoo.
            if (
                picking.picking_type_id.code != "incoming"
                or not picking.company_id.wms_3pl
            ):
                continue
            controls = picking.wms_reception_control_ids
            if not controls:
                raise UserError(
                    _(
                        "Une fiche de contrôle physique est obligatoire avant "
                        "de valider une réception, même sans listing client."
                    )
                )
            picking._lock_reception_evidence(controls)
            controls._check_reception_identity()
            picking._check_reception_control_state(controls)
            picking._check_reception_tier_authorization()
            controls._sync_gap_observation()
            picking._materialize_reception_control_moves()
            picking._check_reception_control_quantities()
            picking._sync_reception_pallet_tracking()
            quarantine_packages |= picking._wms_quarantine_pallets().package_id
        # Odoo relance la réservation des sorties en attente dans la
        # validation, avant que la palette ne soit marquée : ses colis en sont
        # écartés dès maintenant (cf. wms_pallet, stock.quant).
        pickings = self._wms_backorder_context().with_context(
            **{QUARANTINE_PACKAGES_KEY: quarantine_packages.ids}
        )
        result = super(StockPicking, pickings).button_validate()
        done = self.filtered(lambda picking: picking.state == "done")
        done.mapped("wms_reception_control_ids")._mark_validated()
        done._wms_release_absent_lots()
        done._wms_store_received_pallets()
        done._wms_quarantine_received_pallets()
        done._wms_cancel_absent_pallets()
        return result

    def _wms_cancel_absent_pallets(self):
        """Close sans reliquat, la réception n'attend plus ses palettes absentes.

        Décision du 11 octobre 2026 : une palette annoncée absente de la fiche
        de contrôle est annulée, avec une note sur le listing. Livraison en
        plusieurs fois, elle a déjà suivi le reliquat (``_create_backorder_picking``) :
        il ne reste rien à annuler ici.
        """
        for picking in self.filtered("wms_reception_listing_id"):
            # Le valideur clôt la réception ; le listing et ses palettes en
            # suivent l'issue, posée par le serveur (cf. wms_reception_listing).
            picking.wms_reception_listing_id.sudo()._wms_reception_closed_without(
                picking, picking._wms_pending_pallets().sudo()
            )

    def _wms_release_absent_lots(self):
        """Un lot compté à zéro n'est pas arrivé : il quitte sa palette.

        Décision du 11 octobre 2026. À la validation, le lot de palette d'une
        ligne comptée à zéro est retiré et la palette ne compte plus que ses
        lots reçus ; la ligne de contrôle reste, avec son identité
        (``pallet_lot_key``). Une palette dont aucun lot n'est arrivé reste
        annoncée, comme une palette comptée à zéro. Avant la validation, un
        lot à zéro reste annoncé (comptage à l'aveugle en cours).
        """
        lines = self.wms_reception_control_ids.line_ids.filtered("pallet_lot_id")
        for pallet, pallet_lines in lines.grouped("pallet_id").items():
            absent = pallet_lines.filtered(lambda line: line.carton_qty <= 0)
            if not absent or absent == pallet_lines:
                continue
            gone = absent.pallet_lot_id
            pallet.write(
                {
                    "carton_qty": sum((pallet.lot_line_ids - gone).mapped("carton_qty")),
                    "lot_line_ids": [fields.Command.delete(lot.id) for lot in gone],
                }
            )
        lines.invalidate_recordset(["pallet_lot_id"])

    def _wms_store_received_pallets(self):
        """Une palette reçue dans son colis est rangée, datée de sa réception.

        Son emplacement suit celui de son colis ; son état passe de
        « brouillon » (annoncée) à « rangée » dès que le colis porte du stock.
        Sa date de réception devient alors l'heure de validation de sa
        réception (``date_done``) : le listing crée ses palettes avant le
        camion, et la facturation part de l'arrivée, pas de l'annonce. Une
        palette contrôlée dont le colis ne porte rien (comptée à zéro) reste
        en l'état, date comprise.
        """
        for date_done, pickings in self.grouped("date_done").items():
            pallets = pickings.wms_reception_control_ids.line_ids.pallet_id.filtered(
                lambda pallet: pallet.state == "draft" and pallet.package_id.quant_ids
            )
            pallets._wms_store_received(date_done, pickings=pickings)

    def _check_reception_control_state(self, controls):
        self.ensure_one()
        for control in controls:
            if not control.line_ids:
                raise UserError(
                    _(
                        "Une fiche de contrôle physique doit contenir au "
                        "moins une ligne avant de valider la réception."
                    )
                )
        if self._wms_quarantine_pallets() and not self._wms_quarantine_zone():
            raise UserError(
                _(
                    "Reception %(picking)s has non-conforming pallets, which are "
                    "received into the quarantine relay zone, but warehouse "
                    "%(warehouse)s has no quarantine relay zone. Create it before "
                    "validating.",
                    picking=self.name,
                    warehouse=self.location_dest_id.warehouse_id.display_name
                    or self.location_dest_id.display_name,
                )
            )
        self._check_multi_lot_pallets(controls.line_ids)

    def _wms_quarantine_pallets(self):
        """Palettes d'une ligne non conforme : toute la palette va en quarantaine.

        Décision du 11 octobre 2026. Une palette multi-lots n'a qu'un colis :
        un seul lot non conforme y envoie la palette entière.
        """
        self.ensure_one()
        return self.wms_reception_control_ids.line_ids.filtered(
            lambda line: line.line_status == "non_conform"
        ).pallet_id

    def _wms_quarantine_zone(self):
        self.ensure_one()
        return self.env["stock.location"]._wms_quarantine_zone_for(
            self.location_dest_id
        )

    def _wms_control_destination(self, line):
        """Emplacement où entre la palette d'une ligne de contrôle.

        Une palette non conforme entre en quarantaine, quel que soit
        l'emplacement choisi au contrôle ; les autres là où il a été choisi,
        sinon là où elle a été scannée (``_wms_scanned_destination``), sinon à
        la destination de la réception. Toutes les validations lisent cette
        seule règle : alignement, contrôle des quantités, palette multi-lots et
        garde du scan s'accordent ainsi (recette du 27 octobre 2026).
        """
        self.ensure_one()
        if line.pallet_id in self._wms_quarantine_pallets():
            return self._wms_quarantine_zone()
        return (
            line.validated_location_id
            or self._wms_scanned_destination(line.pallet_id)
            or self.location_dest_id
        )

    def _wms_scanned_destination(self, pallet):
        """Emplacement unique où ``pallet`` a été scannée au rangement, sous la
        destination de la réception ; vide sans scan. Le scan est noté par
        ``wms_scan_enforce``, qui complète cette méthode."""
        return self.env["stock.location"]

    def _wms_retained_destination(self, pallet):
        """``(emplacement, motif)`` que la fiche de contrôle de cette réception
        retient pour ``pallet`` ; un emplacement vide quand elle n'en retient
        aucun.

        L'écran de scan (``wms_scan_suggestion``) le propose à la place du
        moteur : la validation n'accepte que cette destination
        (``_wms_control_destination``).
        """
        self.ensure_one()
        lines = self.wms_reception_control_ids.line_ids.filtered(
            lambda line: line.pallet_id == pallet
        )
        if not lines:
            return self.env["stock.location"], False
        if pallet in self._wms_quarantine_pallets():
            zone = self._wms_quarantine_zone()
            if not zone:
                return zone, False
            return zone, _(
                "Zone de quarantaine : palette non conforme à la fiche de contrôle."
            )
        retained = lines.validated_location_id[:1]
        if not retained:
            return retained, False
        return retained, _("Emplacement retenu à la fiche de contrôle.")

    def _wms_quarantine_received_pallets(self):
        """Une palette non conforme reçue est rangée et marquée en quarantaine."""
        for picking in self:
            picking._wms_quarantine_pallets().filtered(
                lambda pallet: pallet.state == "stored"
            )._wms_set_quarantined()

    def _check_multi_lot_pallets(self, lines):
        """Une palette contrôlée lot par lot l'est entièrement, en un lieu.

        Chaque lot de la palette a sa ligne de contrôle — un lot absent se
        compte à zéro, explicitement — et toutes ses lignes entrent au même
        emplacement : une palette n'a qu'un colis, et le colis qu'un
        emplacement.
        """
        self.ensure_one()
        for pallet, pallet_lines in lines.filtered(
            "pallet_lot_id"
        ).grouped("pallet_id").items():
            missing = pallet.lot_line_ids - pallet_lines.pallet_lot_id
            if missing:
                raise UserError(
                    _(
                        "Pallet %(pallet)s has no control line for its lot "
                        "%(lot)s. Count it, at zero if it is absent, before "
                        "validating.",
                        pallet=pallet.name,
                        lot=missing[0].lot_id.name or _("without lot"),
                    )
                )
        for pallet, pallet_lines in lines.grouped("pallet_id").items():
            destinations = {
                self._wms_control_destination(line) for line in pallet_lines
            }
            if len(destinations) > 1:
                raise UserError(
                    _(
                        "The lots of pallet %(pallet)s must be stored in the "
                        "same location.",
                        pallet=pallet.name,
                    )
                )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("oversize_digest_date"):
                raise AccessError(_("The oversized pallet digest state is server-managed."))
            # An ir.default or RPC context default must not suppress a digest.
            vals["oversize_digest_date"] = False
        return super().create(vals_list)

    def write(self, vals):
        if "oversize_digest_date" in vals and not has_server_guard(self):
            raise AccessError(_("The oversized pallet digest state is server-managed."))
        identity_fields = {
            "owner_id",
            "company_id",
            "picking_type_id",
            "location_id",
            "location_dest_id",
        }
        if identity_fields & vals.keys():
            self.lock_for_update()
            self.invalidate_recordset(["wms_reception_control_ids"])
            if self.wms_reception_control_ids:
                raise AccessError(
                    _(
                        "Reception identity cannot change after a physical "
                        "control is created."
                    )
                )
        result = super().write(vals)
        self._wms_mirror_to_controls(vals)
        return result

    def _wms_mirror_to_controls(self, vals):
        """Une immatriculation corrigée sur la réception revient sur sa fiche.

        La fiche reste la source (``PICKING_MIRROR_FIELDS``) ; sans ce retour,
        la réception et la fiche divergeraient dès la première correction.
        Seul ce qui diffère est écrit : la même valeur réécrite ne touche pas
        la fiche, donc ne remet pas ses approbations à zéro.
        """
        mirrored = [
            (control_field, picking_field)
            for control_field, picking_field in PICKING_MIRROR_FIELDS.items()
            if picking_field in vals
        ]
        if not mirrored:
            return
        for picking in self:
            for control in picking.wms_reception_control_ids:
                changes = {
                    control_field: picking[picking_field]
                    for control_field, picking_field in mirrored
                    if mirror_differs(control[control_field], picking[picking_field])
                }
                if changes:
                    control.write(changes)

    def _lock_reception_evidence(self, controls):
        """Lock and refresh all physical evidence used for finalization."""
        self.ensure_one()
        self._lock_stock_evidence()
        controls.invalidate_recordset(["line_ids"])
        lines = controls.line_ids
        lines.lock_for_update()
        lines.invalidate_recordset()
        controls._lock_and_refresh_state()
        controls.invalidate_recordset(["picking_id", "owner_id", "company_id"])
        if controls.filtered(lambda control: control.picking_id != self):
            raise UserError(
                _("La fiche de contrôle ne correspond plus à cette réception.")
            )
        self.invalidate_recordset(["wms_reception_control_ids"])
        if self.wms_reception_control_ids != controls:
            raise UserError(
                _("Les fiches de contrôle de la réception ont changé.")
            )
        listings = controls.listing_id
        listings.lock_for_update()
        listings.invalidate_recordset()
        listing_lines = listings.line_ids
        listing_lines.lock_for_update()
        listing_lines.invalidate_recordset()
        lines = controls.line_ids
        lines.lock_for_update()
        lines.invalidate_recordset()
        pallets = lines.pallet_id
        pallets.lock_for_update()
        pallets.invalidate_recordset()
        lot_lines = pallets.lot_line_ids
        lot_lines.lock_for_update()
        lot_lines.invalidate_recordset()
        lots = lines.lot_id | lot_lines.lot_id
        lots.lock_for_update()
        lots.invalidate_recordset()
        # Décision du 11 octobre 2026 : le réglage de la société de la fiche
        # accepte la palette multi-lots, contrôlée une ligne par lot.
        accept_multi_lot = all(
            controls.company_id.mapped("wms_accept_multi_lot_pallet")
        )
        if not accept_multi_lot and pallets.filtered(
            lambda pallet: len(pallet.lot_line_ids) > 1
        ):
            raise UserError(
                _(
                    "Une palette multi-lots exige une exception contrôlée "
                    "dédiée avant réception."
                )
            )
        lines._check_control_identity()

    def _lock_stock_evidence(self):
        self.ensure_one()
        self.invalidate_recordset(["move_ids", "move_line_ids"])
        moves = self.move_ids.filtered(lambda move: move.state != "cancel")
        moves.lock_for_update()
        moves.invalidate_recordset()
        move_lines = moves.move_line_ids
        move_lines.lock_for_update()
        move_lines.invalidate_recordset()

    def _has_reception_tier_process(self):
        """Return whether an applicable or already-requested tier exists."""
        self.ensure_one()
        return "need_validation" in self._fields and (
            self.need_validation or bool(self.review_ids)
        )

    def _check_reception_tier_authorization(self):
        """Fail closed before any reception stock-side mutation.

        The tier consumer checks this again in its own ``button_validate``
        override.  Its check runs downstream in the MRO, however, after this
        addon materializes physical control lines into stock moves.  Proving
        the persisted tier result here keeps a caught downstream
        ``ValidationError`` from leaving those preliminary mutations in the
        caller's transaction.
        """
        self.ensure_one()
        tier_fields = self._fields
        self.invalidate_recordset(
            [
                field_name
                for field_name in (
                    "need_validation",
                    "review_ids",
                    "validation_status",
                    "validated",
                )
                if field_name in tier_fields
            ]
        )
        if not self._has_reception_tier_process():
            raise UserError(
                _(
                    "La réception ne peut pas être rendue définitive sans "
                    "workflow hiérarchique applicable et approuvé.")
            )
        if (
            "validation_status" not in self._fields
            or self.validation_status != "validated"
            or not self.validated
        ):
            raise ValidationError(
                _(
                    "This reception requires applicable tier workflow validation "
                    "before it can be finalized."
                )
            )

    def _materialize_reception_control_moves(self):
        """Aligner la réception sur sa fiche de contrôle avant validation.

        Une réception qui a des mouvements, annoncés par un listing ou tapés à
        la main, est alignée sur la fiche palette par palette ; une réception
        vide reçoit les siens de la fiche. Dans les deux cas, chaque palette
        entre en stock dans son colis.
        """
        move_model = self.env["stock.move"]
        for picking in self:
            pallets = picking.wms_reception_control_ids.line_ids.pallet_id
            if "picking_id" in pallets._fields:
                pallets._wms_link_reception(picking)
            active_moves = picking.move_ids.filtered(
                lambda move: move.state != "cancel"
            )
            if not picking.wms_reception_control_ids.line_ids:
                continue
            if active_moves:
                picking._wms_align_expected_moves_on_control()
                continue
            moves_and_lines = []
            for line in picking.wms_reception_control_ids.line_ids:
                move = move_model.create(
                    {
                        "picking_id": picking.id,
                        "product_id": line.product_id.id,
                        "product_uom_qty": line.quantity,
                        "uom_id": line.uom_id.id,
                        "location_id": picking.location_id.id,
                        "location_dest_id": picking._wms_control_destination(
                            line
                        ).id,
                    }
                )
                moves_and_lines.append((move, line))
            picking._wms_pack_pallets(pallets)
            picking._finalize_materialized_moves(moves_and_lines)

    def _wms_backorder_context(self):
        """Une annonce = un camion : l'écart se clôt, sans reliquat.

        Pour les réceptions nées d'un listing, l'assistant de reliquat ne
        s'ouvre pas : ce qui n'est pas arrivé est annulé et l'écart reste
        consigné sur la fiche de contrôle — sauf si le listing annonce une
        livraison en plusieurs fois, où le reste devient un reliquat. Même
        contexte que les boutons de l'assistant natif. Les autres réceptions
        gardent le comportement d'Odoo.
        """
        closed = self.filtered(
            lambda picking: picking.wms_reception_listing_id
            and not (
                picking.wms_reception_listing_id.wms_split_delivery
                and picking._wms_pending_pallets()
            )
        )
        if not closed:
            return self
        # Un lot hétérogène (réceptions annoncées et non annoncées) garde
        # l'assistant pour les autres : les exclusions s'ajoutent à celles
        # qu'il a déjà décidées, elles ne les remplacent pas.
        not_to_backorder = set(
            self.env.context.get("picking_ids_not_to_backorder") or []
        ) | set(closed.ids)
        return self.with_context(picking_ids_not_to_backorder=list(not_to_backorder))

    def _check_backorder(self):
        """L'assistant de reliquat ne s'ouvre jamais pour une réception annoncée.

        Close sans reliquat, ou reliquat d'office si le listing annonce une
        livraison en plusieurs fois (``_wms_backorder_context``).
        """
        return super()._check_backorder().filtered(
            lambda picking: not picking.wms_reception_listing_id
        )

    def _wms_pending_pallets(self):
        """Palettes annoncées pour cette réception et absentes de sa fiche.

        Une livraison en plusieurs fois n'attend un camion de plus que pour
        elles : une palette reçue mais comptée courte est un écart, consigné
        sur la fiche, pas un reliquat.
        """
        self.ensure_one()
        pallet_model = self.env["wms.pallet"]
        if "picking_id" not in pallet_model._fields:
            return pallet_model
        received = self.wms_reception_control_ids.line_ids.pallet_id
        return pallet_model.search([("picking_id", "=", self.id)]) - received

    def _create_backorder_picking(self):
        """Les palettes annoncées non reçues suivent le reliquat.

        Livraison en plusieurs fois : ce qui n'est pas arrivé est attendu par
        le reliquat, et les palettes correspondantes avec lui — elles portent
        la valeur déclarée que ``wms_reception_valuation`` exige d'une
        réception confirmée, et le camion suivant les retrouve sous
        « Palettes ». Le rattachement se fait tant que le reliquat est encore
        un brouillon, avant qu'Odoo n'y range les mouvements restants.
        """
        backorder = super()._create_backorder_picking()
        pending = self._wms_pending_pallets()
        if "picking_id" in pending._fields:
            pending._wms_link_reception(backorder)
        return backorder

    def _wms_align_expected_moves_on_control(self):
        """Aligner la réception sur ce que la fiche a constaté.

        La demande vient du listing, dont la confirmation a posé un mouvement
        par (article, lot) et le colis de chaque palette, ou des lignes tapées
        à la main sur une réception sans listing. Le contrôle fait foi : chaque
        palette de la fiche reçoit sa quantité, son lot et son emplacement
        constatés, dans son colis ; une ligne que la fiche ne confirme pas
        (palette annoncée absente, ligne tapée) n'est pas reçue ; une palette
        contrôlée non attendue est ajoutée. Le contrôle INV-060 qui suit
        vérifie ensuite l'égalité, comme pour toute réception.
        """
        self.ensure_one()
        if self.state == "draft":
            # Même porte que « Marquer comme à faire » : la valeur déclarée
            # reste exigée (wms_reception_valuation).
            self.action_confirm()
        move_line_model = self.env["stock.move.line"]
        announced = self.move_line_ids.filtered(
            lambda move_line: move_line.move_id.state not in ("cancel", "done")
        )
        kept = move_line_model
        lines = self.wms_reception_control_ids.line_ids
        self._wms_pack_pallets(lines.pallet_id)
        for line in lines:
            pallet = line.pallet_id
            product = line.product_id
            lot = self.env["stock.lot"]
            if product.tracking:
                lot = line.lot_id or line._get_pending_lot()
            target = (announced - kept).filtered(
                lambda move_line, package=pallet.package_id: (
                    move_line.result_package_id == package
                )
            )
            if line.pallet_lot_id:
                # Palette multi-lots : une ligne de réception par lot dans le
                # même colis, appariée par colis et lot.
                target = target.filtered(
                    lambda move_line, lot=lot: move_line.lot_id == lot
                )
            else:
                # Une palette rangée en plusieurs scans a une ligne par scan :
                # la première reçoit la quantité constatée, les autres sont
                # supprimées et quittent aussi la liste parcourue, qui les
                # relirait sinon pour la palette suivante.
                extra = target[1:]
                announced -= extra
                extra.unlink()
            target = target[:1] or self._wms_new_control_move_line(line)
            values = {
                "quantity": line.uom_id._compute_quantity(
                    line.quantity, product.uom_id, round=False
                ),
                "lot_id": lot.id,
                "location_dest_id": self._wms_control_destination(line).id,
                "result_package_id": pallet.package_id.id,
                "picked": True,
            }
            if "owner_id" in target._fields:
                values["owner_id"] = line.control_id.owner_id.id
            if "qty_picked" in target._fields:
                # Avec ``stock_move_line_qty_picked`` (requis par
                # ``stock_barcodes``), la validation remet la quantité d'une
                # ligne prélevée à sa quantité prélevée : celle d'un scan
                # partiel l'emporterait sur la quantité constatée.
                values["qty_picked"] = values["quantity"]
            target.write(values)
            kept |= target
        (announced - kept).unlink()

    def _wms_new_control_move_line(self, line):
        """Ligne de réception d'une palette contrôlée qu'aucune ligne n'attendait."""
        self.ensure_one()
        product = line.product_id
        moves = self.move_ids.filtered(
            lambda move: move.product_id == product
            and move.state not in ("cancel", "done")
        )
        lot = line.lot_id

        def serves_the_lot(move):
            # Un mouvement par (article, lot) : la demande du lot annoncé, ou
            # celle déjà née ici pour ce même lot non annoncé. Sans listing,
            # rien n'est annoncé par lot : la demande tapée reçoit tous les
            # lots de son article, sans reliquat fantôme d'un lot à l'autre.
            if not product.tracking or not self.wms_reception_listing_id:
                return True
            if "wms_announced_lot_id" in move._fields and move.wms_announced_lot_id:
                return move.wms_announced_lot_id == lot
            return not move.move_line_ids.lot_id or move.move_line_ids.lot_id == lot

        move = moves.filtered(serves_the_lot)[:1]
        if not move:
            move = self.env["stock.move"].create(
                {
                    "picking_id": self.id,
                    "product_id": product.id,
                    "product_uom_qty": line.quantity,
                    "uom_id": line.uom_id.id,
                    "location_id": self.location_id.id,
                    "location_dest_id": self.location_dest_id.id,
                }
            )
            move._action_confirm(merge=False)
            move.move_line_ids.unlink()
        return self.env["stock.move.line"].create(
            {
                "move_id": move.id,
                "picking_id": self.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "quantity": 0.0,
                "location_id": self.location_id.id,
                "location_dest_id": self.location_dest_id.id,
            }
        )

    def _wms_pack_pallets(self, pallets):
        """Chaque palette reçue entre en stock dans son propre colis.

        Le colis, nommé d'après la palette, lui donne son emplacement
        (``wms.pallet.location_id`` suit celui du colis) et porte son
        étiquette. Une palette qui a déjà le sien le garde : posé à la
        confirmation du listing, ou par sa ligne de contrôle pour une palette
        non annoncée (décision du 12 novembre 2026). Celle qui n'en a pas
        encore, ligne saisie avant cette décision ou colis retiré, en reçoit
        un ici.
        """
        pallets._wms_ensure_package()

    def _finalize_materialized_moves(self, moves_and_lines):
        self.ensure_one()
        moves = self.env["stock.move"].union(move for move, _line in moves_and_lines)
        self._check_company()
        moves._action_confirm(merge=False)
        moves.filtered(
            lambda move: move.state not in ("draft", "cancel", "done")
        )._trigger_scheduler()
        for move, line in moves_and_lines:
            move._set_quantity_done(line.quantity)
            move.move_line_ids.result_package_id = line.pallet_id.package_id
            if "owner_id" in move.move_line_ids._fields:
                move.move_line_ids.owner_id = line.control_id.owner_id
            if line.product_id.tracking:
                lot = line.lot_id or line._get_pending_lot()
                move.move_line_ids.lot_id = lot

    def _get_pending_control_lot(self, line, suffix=False):
        """Compatibility wrapper for the line-owned pending lot identity."""
        self.ensure_one()
        if suffix:
            raise UserError(_("A reception control can only use one pending lot."))
        return line._get_pending_lot()

    def _sync_reception_pallet_tracking(self):
        """Persist the accepted physical lot/DLC on the canonical pallet."""
        self.wms_reception_control_ids.line_ids._sync_pallet_tracking()

    def _check_reception_control_quantities(self):
        """Require stock details to match the physical control (INV-060)."""
        for picking in self:
            controls = picking.wms_reception_control_ids
            if not controls:
                continue
            controlled = picking._get_controlled_quantities(controls)
            physical = picking._get_physical_quantities(controls, controlled)
            picking._compare_reception_quantities(controlled, physical)

    def _get_controlled_quantities(self, controls):
        self.ensure_one()
        controlled = {}
        for line in controls.line_ids:
            product = line.product_id
            destination = self._wms_control_destination(line)
            lot = self.env["stock.lot"]
            if product.tracking:
                lot = line.lot_id or line._get_pending_lot()
            quantity = line.uom_id._compute_quantity(
                line.quantity, product.uom_id, round=False
            )
            key = (product, destination, lot)
            controlled[key] = controlled.get(key, 0.0) + quantity
        return controlled

    def _get_physical_quantities(self, controls, controlled):
        self.ensure_one()
        physical = {}
        move_lines = self.move_line_ids.filtered(
            lambda move_line: move_line.move_id.state != "cancel"
        )
        for move_line in move_lines.filtered(
            lambda item: item.product_id.tracking and not item.lot_id
        ):
            candidates = [
                key
                for key in controlled
                if key[0] == move_line.product_id
                and key[1] == move_line.location_dest_id
            ]
            if len(candidates) == 1:
                move_line.lot_id = candidates[0][2]
        for move_line in move_lines:
            if (
                "owner_id" in move_line._fields
                and move_line.owner_id != controls.owner_id
            ):
                raise UserError(
                    _(
                        "Le propriétaire physique du transfert doit être "
                        "le client de la fiche de contrôle."
                    )
                )
            product = move_line.product_id
            quantity = move_line.uom_id._compute_quantity(
                move_line.quantity, product.uom_id, round=False
            )
            lot = (
                move_line.lot_id
                if product.tracking
                else self.env["stock.lot"]
            )
            key = (product, move_line.location_dest_id, lot)
            physical[key] = physical.get(key, 0.0) + quantity
        return physical

    def _compare_reception_quantities(self, controlled, physical):
        for key in set(controlled) | set(physical):
            product, destination, lot = key
            if product.uom_id.compare(
                controlled.get(key, 0.0),
                physical.get(key, 0.0),
            ):
                raise UserError(
                    _(
                        "La quantité contrôlée de %(product)s "
                        "(%(controlled)s) diffère de la quantité physique "
                        "du transfert pour l'emplacement %(location)s et "
                        "le lot %(lot)s (%(physical)s).",
                        product=product.display_name,
                        controlled=controlled.get(key, 0.0),
                        physical=physical.get(key, 0.0),
                        location=destination.display_name,
                        lot=lot.display_name or _("sans lot"),
                    )
                )
