# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Sortie de quarantaine (décision du 11 octobre 2026).

Le responsable logistique libère une palette en quarantaine vers un
emplacement de stockage, ou la rend à son client. Les deux passent par un
transfert ordinaire du colis de la palette, depuis la zone de quarantaine :
seule source d'où une palette en quarantaine peut être réservée.
"""

from collections import defaultdict

from odoo import _, models
from odoo.exceptions import AccessError, UserError

from .stock_picking import with_quarantine_link


class StockLocation(models.Model):
    _inherit = "stock.location"

    def _wms_is_in_relay_area(self):
        """L'emplacement est une zone relais ou se trouve sous l'une d'elles."""
        self.ensure_one()
        return bool(
            self.search_count(
                [("id", "parent_of", self.id), ("wms_is_relay_zone", "=", True)],
                limit=1,
            )
        )


class WmsPallet(models.Model):
    _inherit = "wms.pallet"

    # ------------------------------------------------------------------ #
    # Actions
    # ------------------------------------------------------------------ #
    def wms_action_open_quarantine_release(self):
        self.ensure_one()
        self._wms_check_quarantine_manager()
        return {
            "type": "ir.actions.act_window",
            "name": _("Release from quarantine"),
            "res_model": "wms.quarantine.release",
            "view_mode": "form",
            "target": "new",
            "context": {"default_pallet_id": self.id},
        }

    def wms_action_return_quarantine(self):
        """Rendre la palette à son client : une sortie depuis la zone de
        quarantaine, réservée sur son colis, validée ensuite par le circuit
        ordinaire des sorties."""
        self.ensure_one()
        self._wms_check_quarantine_manager()
        picking = self.sudo()._wms_return_quarantine_checked()
        return self._wms_quarantine_picking_action(picking)

    def _wms_return_quarantine_checked(self):
        """Le retour, une fois le droit contrôlé : appelé en sudo, pour qu'un
        porteur de la libération sans droit d'écriture sur le stock le
        crée. ``env.user`` reste l'utilisateur réel, auteur du message."""
        source = self._wms_quarantine_source()
        warehouse = source.warehouse_id
        picking_type = warehouse.out_type_id
        if not picking_type:
            raise UserError(
                _(
                    "Warehouse %(warehouse)s has no outgoing operation type.",
                    warehouse=warehouse.display_name,
                )
            )
        owner = self.owner_id
        picking = self._wms_quarantine_picking(
            picking_type,
            source,
            owner.property_stock_customer,
            {"partner_id": owner.id, "owner_id": owner.id},
        )
        self.message_post(
            body=_(
                "Return to the client created by %(user)s: %(picking)s.",
                user=self.env.user.name,
                picking=picking._get_html_link(),
            )
        )
        return picking

    # ------------------------------------------------------------------ #
    # Libération
    # ------------------------------------------------------------------ #
    def _wms_release_quarantine(self, location):
        """Libérer la palette vers ``location`` par un transfert interne
        validé aussitôt ; la quarantaine est levée une fois le colis arrivé.

        Le droit est contrôlé d'abord, sous l'utilisateur ; le transfert est
        ensuite créé et validé en sudo (décision du 15 octobre 2026)."""
        self.ensure_one()
        self._wms_check_quarantine_manager()
        location.check_access("read")
        return self.sudo()._wms_release_quarantine_checked(location.sudo())

    def _wms_release_quarantine_checked(self, location):
        if not location:
            raise UserError(
                _("Choose the location pallet %(pallet)s is released to.", pallet=self.name)
            )
        location.ensure_one()
        if location.usage != "internal" or location._wms_is_in_relay_area():
            raise UserError(
                _(
                    "Pallet %(pallet)s can only be released to an internal "
                    "storage location outside any relay zone, not to "
                    "%(location)s.",
                    pallet=self.name,
                    location=location.display_name,
                )
            )
        source = self._wms_quarantine_source()
        picking_type = source.warehouse_id.int_type_id
        if not picking_type:
            raise UserError(
                _(
                    "Warehouse %(warehouse)s has no internal operation type.",
                    warehouse=source.warehouse_id.display_name,
                )
            )
        # Le propriétaire, comme au retour : un type d'opération restreint au
        # propriétaire (OCA stock_owner_restriction) ne réserve que son stock.
        picking = self._wms_quarantine_picking(
            picking_type,
            source,
            location,
            {"partner_id": self.owner_id.id, "owner_id": self.owner_id.id},
        )
        picking.move_line_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        if picking.state != "done":
            raise UserError(
                _(
                    "The release transfer %(picking)s of pallet %(pallet)s "
                    "could not be validated.",
                    picking=picking.name,
                    pallet=self.name,
                )
            )
        # Une règle de rangement peut avoir mené la palette sous la
        # destination choisie : c'est là qu'elle est, et ce ne peut être ni
        # une zone relais ni un emplacement non interne. L'erreur annule tout.
        landed = picking.move_line_ids.location_dest_id
        for dest in landed:
            if dest.usage != "internal" or dest._wms_is_in_relay_area():
                raise UserError(
                    _(
                        "Pallet %(pallet)s can only be released to an internal "
                        "storage location outside any relay zone, not to "
                        "%(location)s.",
                        pallet=self.name,
                        location=dest.display_name,
                    )
                )
        self._wms_set_quarantined(False)
        self.message_post(
            body=_(
                "Released from quarantine by %(user)s to %(location)s: %(picking)s.",
                user=self.env.user.name,
                location=", ".join(landed.mapped("display_name")),
                picking=picking._get_html_link(),
            )
        )
        return picking

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _wms_check_quarantine_manager(self):
        # Contrôle serveur : le bouton n'est qu'un affichage, et ces
        # méthodes sont appelables par RPC. Le responsable de stock a le
        # groupe par implication.
        if not self.env.su and not self.env.user.has_group(
            "wms_relay_zone.group_quarantine_release"
        ):
            raise AccessError(
                _(
                    "Only a user allowed to release quarantine can release a "
                    "quarantined pallet or return it to its client."
                )
            )
        # La suite tourne en sudo : la palette doit d'abord être lisible par
        # l'utilisateur réel, règles de société comprises.
        self.check_access("read")

    def _wms_quarantine_picking_action(self, picking):
        """Ouvrir le transfert créé ; un porteur de la libération qui ne lit
        pas les transferts reste sur la palette, où le message le cite."""
        if not self.env["stock.picking"].has_access("read"):
            return {"type": "ir.actions.act_window_close"}
        return {
            "type": "ir.actions.act_window",
            "res_model": "stock.picking",
            "res_id": picking.id,
            "view_mode": "form",
            "target": "current",
        }

    def _wms_quarantine_source(self):
        """Zone de quarantaine où se trouve la palette, après les refus."""
        self.ensure_one()
        if not self.wms_quarantined:
            raise UserError(
                _("Pallet %(pallet)s is not in quarantine.", pallet=self.name)
            )
        source = self.package_id.location_id
        if not source or not source._wms_is_quarantine_area():
            raise UserError(
                _(
                    "Pallet %(pallet)s is not in a quarantine zone.",
                    pallet=self.name,
                )
            )
        open_return = self.env["stock.picking"].search(
            [
                ("wms_quarantine_pallet_id", "=", self.id),
                ("picking_type_code", "=", "outgoing"),
                ("state", "not in", ("done", "cancel")),
            ],
            limit=1,
        )
        if open_return:
            raise UserError(
                _(
                    "Pallet %(pallet)s already has an open return to its "
                    "client: %(picking)s.",
                    pallet=self.name,
                    picking=open_return.name,
                )
            )
        return source

    def _wms_quarantine_picking(self, picking_type, source, destination, extra_vals=None):
        """Transfert confirmé du colis entier de la palette, réservé sur lui.

        Le lien du transfert à la palette restreint toute réservation à son
        colis (``stock.move._update_reserved_quantity_vals``) : celle de la
        confirmation comme une vérification de disponibilité ultérieure.
        """
        self.ensure_one()
        quants = self.package_id.quant_ids.filtered(
            lambda quant: quant.location_id == source and quant.quantity > 0
        )
        if not quants:
            raise UserError(
                _("Pallet %(pallet)s holds no stock to move.", pallet=self.name)
            )
        picking = with_quarantine_link(
            self.env["stock.picking"].with_company(picking_type.company_id)
        ).create(
            {
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "origin": self.name,
                "wms_quarantine_pallet_id": self.id,
                **(extra_vals or {}),
            }
        )
        picking = picking.with_env(self.env)
        by_product = defaultdict(float)
        for quant in quants:
            by_product[quant.product_id] += quant.quantity
        self.env["stock.move"].create(
            [
                {
                    "picking_id": picking.id,
                    "product_id": product.id,
                    "uom_id": product.uom_id.id,
                    "product_uom_qty": quantity,
                    "location_id": source.id,
                    "location_dest_id": destination.id,
                    "partner_id": picking.partner_id.id,
                }
                for product, quantity in by_product.items()
            ]
        )
        picking.action_confirm()
        picking.action_assign()
        if any(move.state != "assigned" for move in picking.move_ids):
            # Une partie du colis est déjà réservée par un autre transfert.
            raise UserError(
                _(
                    "Pallet %(pallet)s is already reserved by another transfer.",
                    pallet=self.name,
                )
            )
        # La palette entière se déplace dans son colis.
        picking.move_line_ids.result_package_id = self.package_id
        return picking
