# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Ligne d'un plan de réorganisation — une palette, sa source, sa
destination proposée, et son motif (TASK-080)."""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class WmsReorgPlanLine(models.Model):
    _name = "wms.reorg.plan.line"
    _check_company_auto = True
    _description = "Ligne de plan de réorganisation"
    _order = "plan_id, sequence, id"

    plan_id = fields.Many2one(
        comodel_name="wms.reorg.plan",
        required=True,
        ondelete="cascade",
        index=True,
    )
    sequence = fields.Integer(
        default=10,
        help="Ordre de transfert : l'ordre dans lequel le cariste traite les "
        "palettes du plan.",
    )
    pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        required=True,
        ondelete="restrict",
        index=True,
        check_company=True,
    )
    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client",
        related="pallet_id.owner_id",
        store=True,
    )
    source_location_id = fields.Many2one(
        comodel_name="stock.location",
        check_company=True,
        string="Emplacement actuel",
        required=True,
    )
    source_warehouse_id = fields.Many2one(
        comodel_name="stock.warehouse",
        string="Entrepôt source",
        related="source_location_id.warehouse_id",
    )
    dest_location_id = fields.Many2one(
        comodel_name="stock.location",
        check_company=True,
        string="Emplacement proposé",
        # Une réorganisation reste dans l'entrepôt de la palette : le stock
        # par entrepôt compte le transfert dans l'entrepôt d'arrivée.
        domain="[('warehouse_id', '=', source_warehouse_id)] "
        "if source_warehouse_id else []",
        help="Vide lorsqu'aucune destination compatible et disponible n'a été "
        "trouvée : le plan reste partiel plutôt que d'en inventer une.",
    )
    reason = fields.Char(
        string="Motif",
        required=True,
    )
    move_id = fields.Many2one(
        comodel_name="stock.move",
        string="Transfert",
        readonly=True,
        copy=False,
        help="Renseigné à l'exécution du plan (action_execute) : le "
        "mouvement du transfert interne généré pour cette ligne.",
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        related="plan_id.company_id",
        store=True,
    )
    state = fields.Selection(
        selection=[
            ("unresolved", "Sans destination"),
            ("proposed", "Proposée"),
            ("in_progress", "En cours"),
            ("done", "Exécutée"),
            ("cancelled", "Abandonnée"),
        ],
        compute="_compute_state",
        store=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        # Born without a move, alone or through its plan's line_ids: only the
        # plan's execution (action_execute) links the line to its move.
        for vals in vals_list:
            if vals.get("move_id"):
                raise ValidationError(
                    _(
                        "A reorganisation plan line is created without a "
                        "transfer: only the plan's execution links it to one."
                    )
                )
            # Set explicitly, so no default applies: neither a context
            # default_move_id key nor a personal ir.default.
            vals["move_id"] = False
            if "state" in vals:
                raise self._wms_state_error()
        # A context default_state key or a personal ir.default does not stick:
        # the computed readonly state is recomputed on read (20.0
        # orm/fields.py:1834-1836), and a plan's creation cleans the default_*
        # keys before creating its lines (orm/models.py:4436).
        return super().create(vals_list)

    def write(self, vals):
        if "state" in vals:
            raise self._wms_state_error()
        # A line is born with its plan and never moves: re-parented (directly,
        # or by a plan's Command.link / Command.set), an executed line would
        # carry its done state into another plan.
        if "plan_id" in vals and any(
            line.plan_id and line.plan_id.id != vals["plan_id"] for line in self
        ):
            raise ValidationError(
                _(
                    "Une ligne de plan de réorganisation reste dans le plan où "
                    "elle est née : elle ne passe pas dans un autre plan."
                )
            )
        return super().write(vals)

    @api.depends("dest_location_id", "move_id.state")
    def _compute_state(self):
        for line in self:
            line.state = line._wms_computed_state()

    def _wms_state_error(self):
        return ValidationError(
            _(
                "L'état d'une ligne de plan de réorganisation suit sa "
                "destination et son transfert : il ne s'écrit pas."
            )
        )

    def _wms_computed_state(self):
        self.ensure_one()
        if not self.dest_location_id:
            return "unresolved"
        if not self.move_id:
            return "proposed"
        if self.move_id.state == "done":
            return "done"
        if self.move_id.state == "cancel":
            return "cancelled"
        return "in_progress"

    @api.constrains("plan_id")
    def _check_locations_company(self):
        # Moved to another plan, the line takes its company: its locations
        # are checked again against it.
        self._check_company()

    @api.constrains("source_location_id", "dest_location_id")
    def _check_source_dest_differ(self):
        for line in self:
            if (
                line.dest_location_id
                and line.dest_location_id == line.source_location_id
            ):
                raise ValidationError(
                    _(
                        "La palette %(pallet)s ne peut pas être transférée "
                        "vers son propre emplacement (%(location)s).",
                        pallet=line.pallet_id.display_name,
                        location=line.source_location_id.display_name,
                    )
                )

    @api.constrains("source_location_id", "dest_location_id")
    def _check_dest_same_warehouse(self):
        for line in self:
            source_warehouse = line.source_location_id.warehouse_id
            dest_warehouse = line.dest_location_id.warehouse_id
            if source_warehouse and dest_warehouse and source_warehouse != dest_warehouse:
                raise ValidationError(
                    _(
                        "La palette %(pallet)s ne peut pas quitter l'entrepôt "
                        "%(source)s pour l'entrepôt %(dest)s : une "
                        "réorganisation reste dans l'entrepôt de la palette.",
                        pallet=line.pallet_id.display_name,
                        source=source_warehouse.display_name,
                        dest=dest_warehouse.display_name,
                    )
                )
