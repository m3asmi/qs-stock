# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une ligne de la modification urgente : ancienne et nouvelle valeur.

Une ligne de la demande changée (quantité, lot, DLC), retirée, ou une ligne
ajoutée. Les anciennes valeurs sont recopiées par le serveur à la création,
depuis la ligne de la demande : elles restent lisibles quand la demande a
changé, et même quand sa ligne a été retirée.
"""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .security import has_server_guard, with_server_guard, without_defaults

_OLD_FIELDS = {"old_product_id", "old_quantity", "old_lot_id", "old_expiry_date"}
# Calculée par le serveur seul : une opération forcée ferait sauter la ligne
# à l'approbation, qui applique selon elle.
_SERVER_FIELDS = _OLD_FIELDS | {"operation"}


class WmsOutboundChangeLine(models.Model):
    _name = "wms.outbound.change.line"
    _description = "Outbound Request Urgent Change Line"
    _order = "change_id, id"

    change_id = fields.Many2one(
        comodel_name="wms.outbound.change",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(
        related="change_id.company_id", store=True, readonly=True, index=True
    )
    request_line_id = fields.Many2one(
        comodel_name="wms.outbound.request.line",
        string="Request Line",
        ondelete="set null",
        index=True,
    )
    product_id = fields.Many2one(
        comodel_name="product.product", string="Article", required=True
    )
    operation = fields.Selection(
        selection=[
            ("unchanged", "Unchanged"),
            ("update", "Modified"),
            ("add", "Added"),
            ("remove", "Removed"),
        ],
        compute="_compute_operation",
        store=True,
    )
    remove = fields.Boolean(string="Remove")
    old_product_id = fields.Many2one(
        comodel_name="product.product", string="Old Article", readonly=True
    )
    old_quantity = fields.Integer(string="Old Quantity (cartons)", readonly=True)
    new_quantity = fields.Integer(string="New Quantity (cartons)")
    old_lot_id = fields.Many2one(
        comodel_name="stock.lot", string="Old Lot", readonly=True
    )
    new_lot_id = fields.Many2one(comodel_name="stock.lot", string="New Lot")
    old_expiry_date = fields.Date(string="Old DLC", readonly=True)
    new_expiry_date = fields.Date(string="New DLC")

    @api.depends(
        "old_product_id",
        "remove",
        "old_quantity",
        "new_quantity",
        "old_lot_id",
        "new_lot_id",
        "old_expiry_date",
        "new_expiry_date",
    )
    def _compute_operation(self):
        # Lue sur les anciennes valeurs et non sur ``request_line_id`` : une
        # ligne retirée perd ce lien à l'application, elle reste « retirée ».
        for row in self:
            if not row.old_product_id:
                row.operation = "add"
            elif row.remove:
                row.operation = "remove"
            elif (
                row.old_quantity != row.new_quantity
                or row.old_lot_id != row.new_lot_id
                or row.old_expiry_date != row.new_expiry_date
            ):
                row.operation = "update"
            else:
                row.operation = "unchanged"

    # ------------------------------------------------------------------
    # Frontière d'écriture
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        guarded = has_server_guard(self)
        for vals in vals_list:
            if not guarded and _SERVER_FIELDS.intersection(vals):
                raise AccessError(
                    _("The old values of an urgent change are copied by the server.")
                )
            line = self.env["wms.outbound.request.line"].browse(
                vals.get("request_line_id")
            )
            if line:
                vals.update(
                    {
                        "product_id": line.product_id.id,
                        "old_product_id": line.product_id.id,
                        "old_quantity": line.quantity,
                        "old_lot_id": line.lot_id.id,
                        "old_expiry_date": line.expiry_date,
                    }
                )
                vals.setdefault("new_quantity", line.quantity)
                vals.setdefault("new_lot_id", line.lot_id.id)
                vals.setdefault("new_expiry_date", line.expiry_date)
        # Les anciennes valeurs ne viennent pas non plus d'un ``default_<champ>``
        # du contexte de l'appelant.
        rows = super(
            WmsOutboundChangeLine, without_defaults(self, _SERVER_FIELDS)
        ).create(vals_list)
        if not guarded:
            rows.change_id._wms_check_editable()
            rows.change_id._wms_touch()
        return rows

    def write(self, vals):
        if not has_server_guard(self):
            if _SERVER_FIELDS.union({"change_id", "request_line_id"}).intersection(vals):
                raise AccessError(
                    _(
                        "The request line and the old values of an urgent change "
                        "are set by the server."
                    )
                )
            if "product_id" in vals and self.filtered("old_product_id"):
                raise UserError(
                    _(
                        "The article of a request line does not change: remove "
                        "the line and add another one."
                    )
                )
            self.change_id._wms_check_editable()
            self.change_id._wms_touch()
        return super().write(vals)

    def unlink(self):
        if not has_server_guard(self):
            self.change_id._wms_check_editable()
            self.change_id._wms_touch()
        return super().unlink()

    # ------------------------------------------------------------------
    # Contrôles
    # ------------------------------------------------------------------
    def _wms_check_row(self, request):
        self.ensure_one()
        line = self.request_line_id
        if self.old_product_id and line not in request._wms_change_lines():
            raise UserError(
                _("Line %s is not a served line of this request.")
                % (line.display_name or self.old_product_id.display_name)
            )
        if not self.old_product_id and self.remove:
            raise UserError(_("An added line cannot be removed: delete it instead."))
        if not self.remove and self.new_quantity <= 0:
            raise UserError(
                _(
                    "%s: the new quantity must be at least one carton; tick "
                    "Remove to take the line out.",
                    self.product_id.display_name,
                )
            )
        if self.new_lot_id and self.new_lot_id.product_id != self.product_id:
            raise UserError(
                _("Lot %(lot)s is not a lot of %(product)s.",
                  lot=self.new_lot_id.name, product=self.product_id.display_name)
            )
        # La règle de l'import (wms_outbound_import.py, REASON_OWNER_MISMATCH) :
        # une ligne ajoutée ne sert jamais l'article d'un autre client (CDC v3
        # §12.1) ; un article partagé, sans client, reste permis.
        owner = self.product_id.wms_owner_id
        if not self.old_product_id and owner and owner != request.owner_id:
            raise UserError(
                _(
                    "Article %(product)s belongs to another client than %(owner)s: "
                    "it cannot be added to this request.",
                    product=self.product_id.default_code or self.product_id.display_name,
                    owner=request.owner_id.display_name,
                )
            )
        # Décision du 17/11 : une variante générée sans référence ne sert à rien
        # tant que sa fiche ne l'a pas reçue.
        product = self.product_id
        if not self.old_product_id and product._wms_missing_reference_for_use(
            request.company_id
        ):
            raise UserError(
                _(
                    "Article %s has no internal reference: set it on the article "
                    "before adding it to this request.",
                    product.display_name,
                )
            )

    # ------------------------------------------------------------------
    # Application
    # ------------------------------------------------------------------
    def _wms_apply(self, request):
        self.ensure_one()
        line = self.request_line_id
        if self.operation == "remove":
            # ``sudo`` : retirer une ligne est l'effet de la modification
            # approuvée, autorisé par le groupe d'approbation et non par le
            # profil d'inventaire de l'approbateur (la suppression d'une ligne
            # est réservée à l'administrateur de l'inventaire).
            with_server_guard(line.sudo()).unlink()
        elif self.operation == "update":
            with_server_guard(line).write(self._wms_line_vals())
        elif self.operation == "add":
            vals = self._wms_line_vals()
            vals.update(
                {
                    "request_id": request.id,
                    "sequence": max(request.line_ids.mapped("sequence"), default=0) + 1,
                    "product_id": self.product_id.id,
                    "product_ref": self.product_id.default_code or "",
                    "product_name": self.product_id.name,
                    "quantity_available": request._wms_available_cartons(
                        self.product_id, self.new_lot_id or None
                    ),
                    "state": "accepted",
                }
            )
            created = with_server_guard(self.env["wms.outbound.request.line"]).create(
                vals
            )
            # ``sudo`` : la ligne ajoutée se rattache à la modification, comme
            # la décision, par l'action d'approbation seule.
            with_server_guard(self.sudo()).write({"request_line_id": created.id})

    def _wms_line_vals(self):
        return {
            "quantity": self.new_quantity,
            "quantity_requested": self.new_quantity,
            "is_partial": False,
            "lot_id": self.new_lot_id.id,
            "lot_name": self.new_lot_id.name or False,
            "expiry_date": self.new_expiry_date,
        }

    def _wms_summary(self):
        self.ensure_one()
        product = (self.old_product_id or self.product_id).display_name
        if self.operation == "add":
            return _(
                "Added: %(product)s, %(quantity)s carton(s)%(lot)s%(expiry)s",
                product=product,
                quantity=self.new_quantity,
                lot=_(", lot %s", self.new_lot_id.name) if self.new_lot_id else "",
                expiry=_(", DLC %s", self.new_expiry_date)
                if self.new_expiry_date
                else "",
            )
        if self.operation == "remove":
            return _(
                "Removed: %(product)s, %(quantity)s carton(s)%(lot)s%(expiry)s",
                product=product,
                quantity=self.old_quantity,
                lot=_(", lot %s", self.old_lot_id.name) if self.old_lot_id else "",
                expiry=_(", DLC %s", self.old_expiry_date)
                if self.old_expiry_date
                else "",
            )
        return _(
            "%(product)s: %(old_quantity)s → %(new_quantity)s carton(s), lot "
            "%(old_lot)s → %(new_lot)s, DLC %(old_expiry)s → %(new_expiry)s",
            product=product,
            old_quantity=self.old_quantity,
            new_quantity=self.new_quantity,
            old_lot=self.old_lot_id.name or "—",
            new_lot=self.new_lot_id.name or "—",
            old_expiry=self.old_expiry_date or "—",
            new_expiry=self.new_expiry_date or "—",
        )
