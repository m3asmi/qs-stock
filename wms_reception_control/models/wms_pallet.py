# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError


class WmsPallet(models.Model):
    _inherit = "wms.pallet"

    wms_on_control_line = fields.Boolean(
        string="On a Reception Control",
        compute="_compute_wms_on_control_line",
    )
    wms_package_locked = fields.Boolean(
        string="Package Locked",
        compute="_compute_wms_package_locked",
    )

    def _wms_controlled_pallet_ids(self):
        """Les ids de celles de ces palettes qu'une ligne de contrôle porte.

        ``sudo`` : toute ligne compte, même illisible pour l'utilisateur ;
        seul le lien ligne → palette est lu.
        """
        return set(
            self.env["wms.reception.control.line"]
            .sudo()
            .search([("pallet_id", "in", self.ids)])
            .pallet_id.ids
        )

    def _compute_wms_on_control_line(self):
        controlled = self._wms_controlled_pallet_ids()
        for pallet in self:
            pallet.wms_on_control_line = pallet.id in controlled

    @api.depends_context("uid")
    def _compute_wms_package_locked(self):
        """Le colis que le formulaire ne laisse pas changer
        (``_wms_check_package_write``)."""
        manager = self._wms_is_stock_manager()
        for pallet in self:
            pallet.wms_package_locked = (
                not manager and pallet.state == "draft" and pallet.wms_on_control_line
            )

    def _wms_check_package_write(self, package_id):
        """Le colis d'une palette sur une fiche de contrôle ne se vide ni ne
        change, sauf par un responsable.

        Décision du 13 novembre 2026 : la ligne de contrôle donne son colis,
        donc son étiquette, à la palette en plus, qui se scanne alors au
        rangement. Vidé, il renaîtrait à la validation et rendrait à la
        palette la dispense de scan, un second colis portant son nom. Poser le
        colis d'une palette qui n'en a pas reste permis : la ligne et la
        validation le font (``_wms_ensure_package``).
        """
        super()._wms_check_package_write(package_id)
        if self._wms_is_stock_manager():
            return
        package_id = package_id or False
        controlled = self._wms_controlled_pallet_ids()
        locked = self.filtered(
            lambda pallet: pallet.state == "draft"
            and pallet.package_id
            and pallet.package_id.id != package_id
            and pallet.id in controlled
        )
        if locked:
            raise AccessError(
                _(
                    "Pallet %s is on a reception control: only a stock manager "
                    "can change its package.",
                    ", ".join(locked.mapped("name")),
                )
            )

    wms_missing_lot = fields.Boolean(
        string="Lot to Complete",
        compute="_compute_reception_control_tags",
        search="_search_wms_missing_lot",
    )
    wms_missing_dlc = fields.Boolean(
        string="Expiry Date to Complete",
        compute="_compute_reception_control_tags",
        search="_search_wms_missing_dlc",
    )

    def _compute_reception_control_tags(self):
        tagged_lot = (
            self.env["wms.reception.control.line"]
            .search(
                [("pallet_id", "in", self.ids), ("missing_lot", "=", True)]
            )
            .pallet_id
        )
        tagged_dlc = (
            self.env["wms.reception.control.line"]
            .search(
                [("pallet_id", "in", self.ids), ("missing_dlc", "=", True)]
            )
            .pallet_id
        )
        for pallet in self:
            pallet.wms_missing_lot = pallet in tagged_lot
            pallet.wms_missing_dlc = pallet in tagged_dlc

    def _search_wms_missing_lot(self, operator, value):
        return self._search_reception_control_tag(
            "missing_lot", operator, value
        )

    def _search_wms_missing_dlc(self, operator, value):
        return self._search_reception_control_tag(
            "missing_dlc", operator, value
        )

    def _search_reception_control_tag(self, field_name, operator, value):
        if operator not in ("=", "!=") or not isinstance(value, bool):
            raise UserError(
                _("Missing-data pallet tags only support boolean searches.")
            )
        pallet_ids = (
            self.env["wms.reception.control.line"]
            .search([(field_name, "=", True), ("pallet_id", "!=", False)])
            .pallet_id.ids
        )
        positive = (operator == "=" and value) or (
            operator == "!=" and not value
        )
        return [("id", "in" if positive else "not in", pallet_ids)]
