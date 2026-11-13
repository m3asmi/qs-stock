# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class WizStockBarcodesReadPicking(models.TransientModel):
    """Déplacer une palette au scan, sans transfert prévu (tâche 546).

    Décision de Rachid du 12 novembre 2026 : vers la chambre de préparation,
    une palette entamée, une zone relais, toute position interne. L'entrée
    « Move a pallet » de l'application Code-barres ouvre l'écran de scan des
    transferts, sans bon ; il lit la palette puis sa destination, avec les
    lectures de l'écran ordinaire (code-barres ou code QR de la palette, code
    de l'emplacement ou libellé de son niveau, ``wms_scan_suggestion``).

    L'enregistrement crée un transfert interne de la palette entière, sur le
    type interne de son entrepôt, par l'outil du bureau
    (``stock.picking.action_add_entire_packs``), puis le valide par
    ``button_validate`` : chaque garde d'un transfert fait au bureau le juge
    (zones sanitaires, quarantaine, réservation d'une zone à un client,
    société, scan bloquant du rangement). Un refus annule le transfert et
    s'affiche sur l'écran. Les transferts prévus ne sont pas touchés : l'écran
    d'un bon garde son enregistrement.
    """

    _inherit = "wiz.stock.barcodes.read.picking"

    wms_pallet_move = fields.Boolean(string="Pallet Move", readonly=True)

    @api.model
    def _wms_open_pallet_move(self):
        """L'écran du déplacement d'une palette, pour qui peut créer et
        valider un transfert."""
        self.env["stock.picking"].check_access("create")
        group = self.env.ref("wms_scan_enforce.stock_barcodes_option_group_pallet_move")
        wizard = self.create(
            {
                "picking_type_code": "internal",
                "picking_mode": "picking",
                "option_group_id": group.id,
                "manual_entry": group.manual_entry,
                "wms_pallet_move": True,
            }
        )
        wizard.action_show_step()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "stock_barcodes.action_stock_barcodes_read_picking"
        )
        action["res_id"] = wizard.id
        return action

    def action_confirm(self):
        # Sans bon, la confirmation d'OCA ne sait rien enregistrer
        # (``_prepare_move_line_values`` : « You can not add extra moves if you
        # have not set a picking ») : le déplacement crée le sien, sans elle.
        if len(self) == 1 and self.wms_pallet_move and not self.picking_id:
            self._wms_note_scan_confirmation()
            return self._wms_confirm_pallet_move()
        return super().action_confirm()

    def _wms_confirm_pallet_move(self):
        self.ensure_one()
        self.env["stock.picking"].check_access("create")
        if not self.check_option_required():
            self.play_sounds(False)
            return False
        package = self.package_id
        # Lus en premier : deux déplacements simultanés de la palette ne
        # passent pas tous deux le contrôle de sa réservation.
        package.quant_ids.lock_for_update()
        refusal = self._wms_pallet_move_refusal(package)
        if refusal:
            return self._wms_refuse_pallet_move(refusal)
        try:
            with self.env.cr.savepoint():
                picking = self._wms_pallet_move_transfer(package)
        except AccessError:
            raise
        except (UserError, ValidationError) as error:
            return self._wms_refuse_pallet_move(error.args[0])
        location = self.location_dest_id
        self.action_clean_values()
        self.action_show_step()
        self._set_messagge_info(
            "success",
            _(
                "Pallet %(pallet)s moved to %(location)s (%(transfer)s).",
                pallet=package.name,
                location=location.display_name,
                transfer=picking.name,
            ),
        )
        self.play_sounds(True)
        return True

    def _wms_refuse_pallet_move(self, message):
        self._set_messagge_info("more_match", message)
        self.play_sounds(False)
        return False

    def _wms_pallet_move_quants(self, package):
        """Ce que le transfert déplace : chaque quant non nul de la palette,
        comme « Ajouter des colis entiers »
        (``stock.picking._prepare_entire_pack_move_line_vals``)."""
        return package.quant_ids.filtered("quantity")

    def _wms_pallet_move_refusal(self, package):
        """Pourquoi la palette de l'écran ne peut pas aller à sa destination,
        ou ``False``. Ce que la validation du transfert juge, elle le juge
        encore ; ici, ce qu'aucune garde du bureau ne dit à l'écran, sur tout
        ce que le transfert déplacerait."""
        # Lu en superutilisateur pour refuser seulement : la règle de société
        # cache à l'utilisateur la part de la palette rangée dans une autre
        # société, que le transfert laisserait derrière lui. Rien n'est écrit
        # ni montré de cette lecture.
        foreign = (
            package.sudo().quant_ids.filtered("quantity").company_id
            - self.env.companies
        )
        if foreign or (
            package.company_id and package.company_id not in self.env.companies
        ):
            return _(
                "Pallet %(pallet)s belongs to another company: it cannot be moved "
                "from here.",
                pallet=package.name,
            )
        quants = self._wms_pallet_move_quants(package)
        if not quants or any(quant.quantity < 0 for quant in quants):
            return _(
                "Pallet %(pallet)s holds no stock: there is nothing to move.",
                pallet=package.name,
            )
        warehouse = quants.location_id.warehouse_id
        if (
            any(quant.location_id.usage != "internal" for quant in quants)
            or len(warehouse) != 1
            or not warehouse.int_type_id
        ):
            return _(
                "Pallet %(pallet)s is not stored in a warehouse with an internal "
                "operation type: it cannot be moved from this screen.",
                pallet=package.name,
            )
        reserved = self._wms_pallet_move_reservation(package, quants)
        if reserved:
            return reserved
        dest = self.location_dest_id
        if dest.usage != "internal" or dest.warehouse_id != warehouse:
            return _(
                "%(location)s is not an internal location of warehouse "
                "%(warehouse)s, where pallet %(pallet)s is stored: scan a location "
                "of that warehouse.",
                location=dest.display_name,
                warehouse=warehouse.name,
                pallet=package.name,
            )
        if warehouse.int_type_id._wms_scan_enforced() and (
            self.wms_scanned_package_id != package
            or self.wms_scanned_location_dest_id != dest
        ):
            return _(
                "Scan pallet %(pallet)s and its destination: in this warehouse, a "
                "pallet moves only when both are scanned, not typed.",
                pallet=package.name,
            )
        return False

    def _wms_pallet_move_reservation(self, package, quants):
        """Le refus d'une palette réservée sur un autre transfert, qui le
        nomme, ou ``False``."""
        if not any(quant.reserved_quantity for quant in quants):
            return False
        transfers = (
            self.env["stock.move.line"]
            .search(
                [
                    ("package_id", "=", package.id),
                    ("state", "not in", ("done", "cancel")),
                ]
            )
            .filtered("quantity")
            .picking_id
        )
        if not transfers:
            return _(
                "Pallet %(pallet)s is reserved on another transfer: it cannot be "
                "moved until that transfer releases it.",
                pallet=package.name,
            )
        return _(
            "Pallet %(pallet)s is reserved on %(transfers)s: it cannot be moved "
            "until that transfer releases it.",
            pallet=package.name,
            transfers=", ".join(sorted(transfers.mapped("name"))),
        )

    def _wms_pallet_move_transfer(self, package):
        """Le transfert interne de la palette entière, créé comme au bureau
        (« Ajouter des colis entiers ») et validé ; la palette et la
        destination scannées sont notées sur ses lignes."""
        quants = self._wms_pallet_move_quants(package)
        picking_type = quants.location_id.warehouse_id.int_type_id
        dest = self.location_dest_id
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": quants.location_id[:1].id,
                "location_dest_id": dest.id,
                "company_id": picking_type.company_id.id,
            }
        )
        picking.action_add_entire_packs(package.ids)
        # Un quant nul d'un emplacement d'avant donne une ligne vide, hors de
        # ce que le refus a jugé : elle n'a rien à déplacer.
        picking.move_line_ids.filtered(lambda line: not line.quantity).unlink()
        # Odoo ouvre le mouvement d'une ligne de colis entier avec une demande
        # nulle, à laquelle ``action_confirm`` répond hors test par
        # l'assistant des demandes nulles : la demande suit les lignes, comme
        # au transfert correctif d'une dérogation (wms_zone_constraint).
        for move in picking.move_ids:
            move.product_uom_qty = sum(
                line.uom_id._compute_quantity(line.quantity, move.uom_id)
                for line in move.move_line_ids
            )
        owners = picking.move_line_ids.owner_id
        lines = picking.move_line_ids
        if len(owners) == 1 and all(line.owner_id for line in lines):
            # Odoo réécrit le propriétaire du transfert sur chaque ligne à la
            # validation (``stock.picking._action_done``) : posé seulement
            # quand toutes les lignes sont à lui, pour que le transfert se lise
            # comme celui de ce client (contenu des niveaux, listes).
            picking.owner_id = owners
        picking.action_confirm()
        # Une règle de rangement de la destination déplace la ligne ailleurs :
        # la palette va là où elle a été scannée.
        picking.move_line_ids.filtered(
            lambda line: line.location_dest_id != dest
        ).write({"location_dest_id": dest.id})
        self._wms_record_putaway_scan(picking.move_line_ids)
        result = picking.button_validate()
        if result is not True or picking.state != "done":
            raise UserError(
                _(
                    "Transfer %(transfer)s asks for a confirmation the scan screen "
                    "cannot give: validate it from the transfer form.",
                    transfer=picking.name,
                )
            )
        return picking
