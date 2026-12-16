# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import _, api, fields, models
from odoo.exceptions import UserError


class WizStockBarcodesReadPicking(models.TransientModel):
    """La proposition d'emplacement dans l'écran de scan (écart 3.3-1).

    La proposition vivait dans la fiche de contrôle de réception ; l'opérateur
    range pourtant l'écran de scan en main. Elle est donc portée ici, avec son
    motif — un refus devient un choix informé.

    Non stockée : elle se calcule au moment du geste, sur l'état du stock à
    cet instant, jamais sur un instantané pris plus tôt. Elle n'impose rien :
    l'opérateur peut toujours scanner un autre emplacement.

    Le moteur en donne jusqu'à trois, classées, chacune avec son indication de
    capacité (CDC v3 §4.2) ; l'opérateur en retient une d'un geste. Le rang 1
    garde les noms historiques (``wms_suggested_location_id``,
    ``action_wms_use_suggestion``), comme la fiche de contrôle.
    """

    _inherit = "wiz.stock.barcodes.read.picking"

    _WMS_SUGGESTION_SLOTS = 3

    wms_suggested_location_id = fields.Many2one(
        comodel_name="stock.location",
        string="Emplacement proposé",
        compute="_compute_wms_suggestion",
    )
    wms_suggested_location_2_id = fields.Many2one(
        comodel_name="stock.location",
        string="Emplacement proposé 2",
        compute="_compute_wms_suggestion",
    )
    wms_suggested_location_3_id = fields.Many2one(
        comodel_name="stock.location",
        string="Emplacement proposé 3",
        compute="_compute_wms_suggestion",
    )
    wms_suggested_capacity = fields.Char(
        string="Capacité de l'emplacement proposé",
        compute="_compute_wms_suggestion",
    )
    wms_suggested_capacity_2 = fields.Char(
        string="Capacité de l'emplacement proposé 2",
        compute="_compute_wms_suggestion",
    )
    wms_suggested_capacity_3 = fields.Char(
        string="Capacité de l'emplacement proposé 3",
        compute="_compute_wms_suggestion",
    )
    wms_suggestion_reason = fields.Char(
        string="Motif de la proposition",
        compute="_compute_wms_suggestion",
    )
    wms_destination_warning = fields.Char(
        string="Avertissement de destination",
        compute="_compute_wms_destination_warning",
    )

    def _wms_scanned_pallet(self):
        """La palette dont le colis vient d'être scanné, s'il y en a une."""
        self.ensure_one()
        package = self.result_package_id or self.package_id
        return package.wms_pallet_id[:1]

    @api.depends(
        "picking_type_code",
        "picking_id",
        "package_id",
        "result_package_id",
        "owner_id",
        "product_id",
        "lot_id",
    )
    def _compute_wms_suggestion(self):
        engine = self.env["wms.location.engine"]
        no_location = self.env["stock.location"]
        for wizard in self:
            wizard.update(wizard._wms_suggestion_values(engine, None, no_location))
            wizard.wms_suggestion_reason = False
            if not wizard._wms_suggestion_wanted():
                continue
            if not (wizard.result_package_id or wizard.package_id):
                # Nothing scanned yet: no reason to give (client replay, 28/10).
                continue
            pallet = wizard._wms_scanned_pallet()
            if not pallet:
                wizard.wms_suggestion_reason = _(
                    "Aucune proposition : le colis scanné ne correspond à "
                    "aucune palette."
                )
                continue
            # The position the control sheet retains is the only one
            # validation accepts: shown alone, no other rank beside it.
            locations, reason = wizard._wms_retained_destination(pallet)
            refusal = locations and wizard._wms_retained_level_refusal(locations)
            if refusal:
                # Taken, it would count as the scan of a position the level
                # scan refuses.
                wizard.wms_suggestion_reason = refusal
                continue
            if not locations:
                # Seulement dans l'entrepôt de la réception : la validation
                # n'accepte pas un emplacement scanné ailleurs
                # (``wms_scan_enforce``). Un seul calcul pour les trois.
                warehouse = wizard.picking_id.location_dest_id.warehouse_id
                locations, reason = engine.with_context(
                    wms_warehouse_id=warehouse.id
                ).suggest_location_with_reason(
                    pallet, limit=self._WMS_SUGGESTION_SLOTS
                )
            wizard.update(wizard._wms_suggestion_values(engine, pallet, locations))
            wizard.wms_suggestion_reason = reason

    @api.model
    def _wms_suggestion_field(self, rank):
        """Field holding the proposal of rank ``rank`` (rank 1 keeps its name)."""
        if rank == 1:
            return "wms_suggested_location_id"
        return f"wms_suggested_location_{rank}_id"

    @api.model
    def _wms_capacity_field(self, rank):
        """Field holding the capacity hint of rank ``rank``."""
        if rank == 1:
            return "wms_suggested_capacity"
        return f"wms_suggested_capacity_{rank}"

    @api.model
    def _wms_suggestion_values(self, engine, pallet, locations):
        """Values of the proposal ranks: ``locations`` in their order, each
        with its capacity hint; the ranks left over are emptied."""
        values = {}
        for rank in range(1, self._WMS_SUGGESTION_SLOTS + 1):
            location = locations[rank - 1] if len(locations) >= rank else None
            values[self._wms_suggestion_field(rank)] = location or False
            values[self._wms_capacity_field(rank)] = (
                engine.wms_capacity_hint(pallet, location) if location else False
            )
        return values

    def _wms_retained_level_refusal(self, location):
        """Why the level of ``location``, a retained plan position, no longer
        takes the pallet there, or ``False`` (not a level bin, or still
        reachable and free for these goods)."""
        Location = self.env["stock.location"]
        level_bins = Location._wms_level_of(location)
        if not level_bins:
            return False
        owner, product, lot = self._wms_level_goods()
        try:
            Location._wms_level_choice(
                level_bins,
                owner,
                product,
                lot or self._wms_scanned_pallet().lot_id,
                retained=location,
                pallet=self._wms_scanned_pallet(),
            )
        except UserError as error:
            return error.args[0]
        return False

    def _wms_retained_destination(self, pallet):
        """``(emplacement, motif)`` que la fiche de contrôle de la réception
        retient pour ``pallet`` : seule destination que la validation
        accepte, elle passe avant le moteur.

        ``wms_reception_control`` la donne
        (``stock.picking._wms_retained_destination``).
        """
        self.ensure_one()
        if not self.picking_id:
            return self.env["stock.location"], False
        return self.picking_id._wms_retained_destination(pallet)

    @api.depends(
        "location_dest_id",
        "product_id",
        "product_qty",
        "package_id",
        "result_package_id",
    )
    def _compute_wms_destination_warning(self):
        """Avertir, sans bloquer, d'une destination au-delà de sa capacité.

        Décision du 11 octobre 2026 : dépasser avertit et reste possible. La
        règle est celle du moteur (``wms_capacity_warning``), dont une
        position « vide seulement » qu'une autre palette doit rejoindre.
        """
        for wizard in self:
            wizard.wms_destination_warning = wizard._wms_destination_warning()

    def _wms_destination_warning(self):
        """Message de ``wms_capacity_warning`` pour la destination de l'écran,
        ou ``False``."""
        self.ensure_one()
        pallet = self._wms_scanned_pallet()
        warning = self.env["wms.location.engine"].wms_capacity_warning(
            self.location_dest_id,
            self.product_id or pallet.product_id,
            self.product_qty,
            package=self.result_package_id or self.package_id,
            pallet=pallet,
        )
        return warning and warning["message"]

    def _wms_show_destination_warning(self, message):
        """Poser l'avertissement dans la zone de message de l'écran de scan.

        Le champ calculé n'est lu qu'à l'affichage : sans confirmation
        manuelle, le scan de la destination écrit la ligne avant. Le message
        de l'écran, lui, reste après la confirmation ; il ne bloque rien.
        """
        if message:
            self._set_messagge_info("info_page", message)

    def process_barcode(self, barcode):
        """Une destination lue (emplacement ou niveau) qui dépasse sa capacité
        avertit, que la ligne reste à confirmer ou non."""
        before = self.location_dest_id
        res = super().process_barcode(barcode)
        if len(self) == 1 and self.location_dest_id and self.location_dest_id != before:
            self._wms_show_destination_warning(self._wms_destination_warning())
        return res

    def _wms_save_at_scan_held(self):
        """Une destination au-delà de sa capacité ne s'enregistre pas au scan :
        l'avertissement s'affiche (``process_barcode``) et la ligne attend
        « Enregistrer », le dépassement restant possible."""
        return super()._wms_save_at_scan_held() or bool(
            self._wms_destination_warning()
        )

    def _wms_save_at_scan_destinations(self):
        """Les emplacements que l'écran propose (jusqu'à trois), scannés sur
        la quantité de la fiche, enregistrent aussi la ligne ; l'enregistrement
        les contrôle comme « Enregistrer » (``action_confirm``). Quand la
        fiche retient un emplacement, l'écran ne propose que lui."""
        proposed = self.env["stock.location"]
        for rank in range(1, self._WMS_SUGGESTION_SLOTS + 1):
            proposed |= self[self._wms_suggestion_field(rank)]
        return super()._wms_save_at_scan_destinations() | proposed

    def _wms_suggestion_wanted(self):
        """Une proposition à la réception, et au rangement interne armé
        (« Scan bloquant » de son type, ``wms_scan_enforce``)."""
        self.ensure_one()
        if self.picking_type_code == "incoming":
            return True
        picking_type = self.picking_id.picking_type_id
        return picking_type.code == "internal" and picking_type.wms_scan_required

    wms_level_label = fields.Char(
        string="Niveau scanné",
        help="Le libellé de niveau dont la position a été choisie par Odoo ; "
        "la position est choisie à nouveau à la confirmation.",
    )

    def _wms_level_goods(self):
        """``(owner, product, lot)`` the line will be written with.

        The owner as the wizard writes it on the line: the screen's, else the
        picking's (``_prepare_move_line_values``). The product the screen
        holds, else the scanned pallet's until the product is scanned.
        """
        self.ensure_one()
        pallet = self._wms_scanned_pallet()
        owner = self.owner_id or self.picking_id.owner_id
        return owner, self.product_id or pallet.product_id, self.lot_id

    def _wms_resolve_level(self, level_bins):
        """Set the position Odoo chooses in ``level_bins``; ``False`` and the
        refusal shown on the scan screen when the level takes no pallet.

        The position the control sheet retains for the scanned pallet is
        given when it lies in the level and is still reachable and free: it
        is the one validation accepts."""
        pallet = self._wms_scanned_pallet()
        retained = None
        if pallet:
            location = self._wms_retained_destination(pallet)[0]
            if location and location in level_bins:
                retained = location
        try:
            location = self.env["stock.location"]._wms_first_free_depth(
                level_bins,
                *self._wms_level_goods(),
                retained=retained,
                pallet=pallet,
            )
        except UserError as error:
            self._set_messagge_info("more_match", error.args[0])
            return False
        self.location_dest_id = location
        return True

    def _wms_confirm_level(self):
        """Choose the level's position again, under the rack lock, when the
        line is written: between the scan and the confirmation another
        operator may have taken it (rule 5). A destination changed by hand
        since the scan is kept. ``False`` when the level now refuses."""
        if not self.wms_level_label:
            return self._wms_confirm_level_bin()
        level_bins = self.env["stock.location"]._wms_level_bins(self.wms_level_label)
        shown = self.location_dest_id
        if shown not in level_bins:
            # Changed by hand since the scan: that position's own level, if
            # it is one, is checked like a position set without its label.
            return self._wms_confirm_level_bin()
        if not self._wms_resolve_level(level_bins):
            return False
        if self.location_dest_id != shown:
            # La position choisie à nouveau est celle du niveau scanné : la
            # preuve du rangement la suit.
            self._wms_note_scanned_destination(replaced=shown)
            # Jamais en silence : la palette est peut-être déjà posée.
            self._set_messagge_info(
                "more_match",
                _(
                    "La position %(old)s a été prise entre-temps : rangez la "
                    "palette en %(new)s, puis confirmez à nouveau.",
                    old=shown.display_name,
                    new=self.location_dest_id.display_name,
                ),
            )
            return False
        return True

    def _wms_confirm_level_bin(self):
        """A plan position set without its level label (the proposal taken,
        or a position set by hand) is chosen again under the rack lock: the
        level may have been filled, emptied or given other goods since. Only
        the position the control sheet retains stays as it is; any other
        must be the one the level now chooses. ``False`` and the refusal
        shown otherwise; the destination is left as it is, unproven."""
        shown = self.location_dest_id
        Location = self.env["stock.location"]
        level_bins = Location._wms_level_of(shown) if shown else Location
        if not level_bins:
            return True
        pallet = self._wms_scanned_pallet()
        retained = self._wms_retained_destination(pallet)[0] if pallet else None
        try:
            chosen = Location._wms_first_free_depth(
                level_bins,
                *self._wms_level_goods(),
                retained=shown if shown == retained else None,
                pallet=pallet,
            )
        except UserError as error:
            self._set_messagge_info("more_match", error.args[0])
            return False
        if chosen != shown:
            self._set_messagge_info(
                "more_match",
                _(
                    "Le niveau prend maintenant cette palette en %(new)s, pas "
                    "en %(old)s : scannez l'étiquette du niveau %(level)s.",
                    old=shown.display_name,
                    new=chosen.display_name,
                    level=Location._wms_level_label(level_bins),
                ),
            )
            return False
        return True

    def action_confirm(self):
        if not self._wms_confirm_level():
            # Refused before OCA's confirmation, which would have played it:
            # the refusal is heard as an error, not in silence (task 542). A
            # confirmation the scan triggered merges it with the scan's sound
            # (``wms_scan_enforce``).
            self._wms_note_scan_confirmation()
            self.play_sounds(False)
            return False
        # Lu avant : la confirmation vide la palette et la destination.
        message = self._wms_destination_warning()
        res = super().action_confirm()
        if res:
            self._wms_show_destination_warning(message)
        return res

    def process_barcode_location_dest_id(self):
        """Un libellé de niveau scanné donne la position de ce niveau.

        Un code qui désigne un emplacement garde le comportement d'origine ;
        sinon, s'il désigne un niveau (``C1-R11-E4``), la position est choisie
        par ``_wms_first_free_depth``, et son refus s'affiche comme toute
        erreur de l'écran de scan.
        """
        res = super().process_barcode_location_dest_id()
        if res:
            # Une position scannée en clair : plus de choix par niveau. Un
            # scan manqué, lui, garde la position et son niveau.
            self.wms_level_label = False
            return res
        level_bins = self.env["stock.location"]._wms_level_bins(self.barcode)
        if not level_bins or not self._wms_resolve_level(level_bins):
            return res
        self.wms_level_label = self.barcode.strip()
        # Le niveau scanné vaut le scan de la position retenue, comme le scan
        # d'un emplacement : pas en saisie manuelle.
        if not self.manual_entry:
            self._wms_note_scanned_destination(replaced=False)
        return True

    def action_wms_use_suggestion(self):
        """Reporter la première proposition dans l'emplacement de destination."""
        self._wms_use_suggestion(1)

    def action_wms_use_suggestion_2(self):
        """Reporter la deuxième proposition dans l'emplacement de destination."""
        self._wms_use_suggestion(2)

    def action_wms_use_suggestion_3(self):
        """Reporter la troisième proposition dans l'emplacement de destination."""
        self._wms_use_suggestion(3)

    def _wms_use_suggestion(self, rank):
        """Reporter la proposition de rang ``rank`` dans la destination.

        Comme dans les autres WMS, la proposition prise vaut le scan de cet
        emplacement ; c'est une position choisie en clair, plus un niveau. Un
        rang vide ne change rien.
        """
        field = self._wms_suggestion_field(rank)
        for wizard in self:
            location = wizard[field]
            if location:
                wizard.location_dest_id = location
                wizard.wms_level_label = False
                wizard._wms_note_scanned_destination(replaced=False)
