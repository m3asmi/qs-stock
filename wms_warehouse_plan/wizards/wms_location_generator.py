# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Generate the positions of a chamber.

The chambers described the plan and nothing filled it: typed one by one in the
native form, a chamber is hundreds of records (C5 alone reaches P33), each
needing several fields exactly right before the product can see it at all.

Since the chamber **is** the zone location, this wizard no longer creates one.
It hangs racks under the chamber and positions under the racks, and the chamber
of each position follows from the tree — there is no field to set and therefore
none to set wrongly.

What a position must still carry, and why:

* ``storage_category_id``. The capacity filter compares ``allow_new_product``
  to ``empty``; a position without a category never matches that term and is
  silently dropped.
* ``corridor`` and ``rack``. The 2D plan drops any position carrying neither
  (``wms_warehouse_map._wms_location_domain``), so a generated warehouse would
  otherwise be invisible on the very screen meant to show it.
* ``posy``. The ranking reads the depth there (``wms_location_neighbourhood``)
  while the plan reads ``wms_depth_position``. Both are written from one number,
  which is what stops the two coordinates from drifting apart.

The address is the one the domain language fixes:
``Chambre_Rayon_Étage_Position``, e.g. ``C1_R10_E3_P07``.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class WmsLocationGenerator(models.TransientModel):
    _name = "wms.location.generator"
    _description = "Chamber Location Generator"

    chamber_id = fields.Many2one(
        comodel_name="stock.location",
        string="Chamber",
        required=True,
        ondelete="cascade",
        domain="[('wms_is_chamber', '=', True)]",
        default=lambda self: self.env.context.get("active_id")
        if self.env.context.get("active_model") == "stock.location"
        else False,
    )
    chamber_type = fields.Selection(related="chamber_id.wms_chamber_type")
    wall_position = fields.Integer(
        related="chamber_id.wms_wall_position",
        string="Chamber wall position",
    )
    rack_start = fields.Integer(
        string="First rack number",
        required=True,
        default=1,
        help="Racks already generated are kept: raise this to extend a chamber.",
    )
    rack_count = fields.Integer(string="Racks", required=True, default=1)
    level_count = fields.Integer(string="Levels per rack", required=True, default=1)
    depth_to = fields.Integer(
        string="Last depth position",
        compute="_compute_depth_to",
        store=True,
        readonly=False,
        help="Generation always starts at P01, on the corridor side. It stops "
        "here, at the chamber wall unless a shorter rack is declared.",
    )
    storage_category_id = fields.Many2one(
        comodel_name="stock.storage.category",
        string="Storage category",
        required=True,
        help="Carries the capacity of each generated position. A position "
        "without one is never proposed by the Location proposal engine.",
    )
    position_count = fields.Integer(
        string="Positions to generate",
        compute="_compute_position_count",
        help="Racks x levels x depths, before skipping what already exists.",
    )

    @api.depends("chamber_id")
    def _compute_depth_to(self):
        for wizard in self:
            wizard.depth_to = wizard.chamber_id.wms_wall_position

    @api.depends("rack_count", "level_count", "depth_to")
    def _compute_position_count(self):
        for wizard in self:
            wizard.position_count = (
                max(wizard.rack_count, 0)
                * max(wizard.level_count, 0)
                * max(wizard.depth_to, 0)
            )

    @api.constrains("rack_start", "rack_count", "level_count")
    def _check_counts_are_positive(self):
        for wizard in self:
            if wizard.rack_start < 1 or wizard.rack_count < 1 or wizard.level_count < 1:
                raise ValidationError(
                    _("Racks and levels are numbered from 1: none of them can be zero.")
                )

    @api.constrains("depth_to", "chamber_id")
    def _check_depth_within_wall(self):
        """The same bound the position itself enforces, refused one step earlier.

        ``stock.location._check_depth_within_chamber`` would raise anyway, but
        halfway through a run: the operator would be left with part of a rack and
        an exception naming a position instead of a parameter. Chambers with no
        wall are left to ``_wms_generate``, which explains the refusal in full.
        """
        for wizard in self.filtered(lambda w: w.chamber_id.wms_wall_position):
            wall = wizard.chamber_id.wms_wall_position
            if wizard.depth_to < 1 or wizard.depth_to > wall:
                raise ValidationError(
                    _(
                        "Chamber %(chamber)s runs from P01 to P%(wall)02d; "
                        "P%(depth)02d is outside it.",
                        chamber=wizard.chamber_id.wms_chamber_code,
                        wall=wall,
                        depth=wizard.depth_to,
                    )
                )

    # ------------------------------------------------------------------
    # Naming — Chambre_Rayon_Étage_Position
    # ------------------------------------------------------------------

    def _wms_rack_code(self, rack):
        return "R%02d" % rack

    def _wms_level_code(self, level):
        """``E3``, one digit, as the domain language writes it."""
        return "E%d" % level

    def _wms_rack_name(self, rack):
        return "%s_%s" % (self.chamber_id.wms_chamber_code, self._wms_rack_code(rack))

    def _wms_position_name(self, rack, level, depth):
        return "%s_%s_P%02d" % (
            self._wms_rack_name(rack),
            self._wms_level_code(level),
            depth,
        )

    # ------------------------------------------------------------------
    # Tree
    # ------------------------------------------------------------------

    def _wms_rack_location(self, rack):
        """The rack under the chamber, created once and reused after."""
        chamber = self.chamber_id
        name = self._wms_rack_name(rack)
        existing = (
            self.env["stock.location"]
            .with_context(active_test=False)
            .search([("location_id", "=", chamber.id), ("name", "=", name)], limit=1)
        )
        if existing:
            return existing
        return self.env["stock.location"].create(
            {
                "name": name,
                "usage": "internal",
                "location_id": chamber.id,
                "company_id": chamber.company_id.id,
            }
        )

    def _wms_position_values(self, rack_location, rack, level, depth, name):
        # `wms_chamber_id` n'est pas posé : il se calcule depuis l'arbre, et la
        # position est créée sous la chambre. C'est tout l'objet de la tâche —
        # il n'existe plus de valeur à écrire, donc plus de valeur à démentir.
        return {
            "name": name,
            "usage": "internal",
            "location_id": rack_location.id,
            "company_id": rack_location.company_id.id,
            "wms_depth_position": depth,
            # One depth, two readers: the plan reads wms_depth_position, the
            # ranking reads posy. Written together, they cannot disagree.
            "posy": depth,
            "posx": rack,
            "posz": level,
            # Without corridor or rack the 2D plan leaves the position off its
            # grid, whatever else is correct about it.
            "corridor": self.chamber_id.wms_chamber_code,
            "rack": self._wms_rack_code(rack),
            "level": self._wms_level_code(level),
            "storage_category_id": self.storage_category_id.id,
        }

    # ------------------------------------------------------------------
    # Generation
    # ------------------------------------------------------------------

    def _wms_generate(self):
        """Create what is missing and return ``(created, skipped)``.

        Nothing existing is ever written to. That is what makes a second run a
        no-op, and it is also what protects a position holding stock: the
        generator has no update path at all, so there is none to get wrong.
        """
        self.ensure_one()
        chamber = self.chamber_id
        if not chamber.wms_is_chamber:
            raise UserError(
                _(
                    "%(location)s is not a chamber. Generation starts from a "
                    "chamber, which is the zone every position hangs under.",
                    location=chamber.display_name,
                )
            )
        if chamber.wms_chamber_type != "storage" or not chamber.wms_wall_position:
            raise UserError(
                _(
                    "Chamber %(chamber)s declares no wall position, so it has no "
                    "depth to generate: only a storage chamber holds numbered "
                    "positions. Preparation and fictive relay chambers are "
                    "addressed through their relay zones instead.",
                    chamber=chamber.wms_chamber_code,
                )
            )
        # INV-G1 et INV-G6 sont des promesses sur la base, pas sur le code. Entre
        # le relevé des noms déjà pris et la création, une seconde transaction —
        # un double clic sur le bouton suffit — lit le même vide et crée la même
        # adresse ; `stock.location` ne porte aucune unicité SQL sur
        # (name, location_id). Le verrou de ligne sérialise les générations
        # d'une même chambre. Trouvé en revue (Sonnet 5, 2026-09-20).
        self.env.cr.execute(
            "SELECT id FROM stock_location WHERE id = %s FOR UPDATE", (chamber.id,)
        )
        Location = self.env["stock.location"]
        vals_list = []
        skipped = 0
        for rack in range(self.rack_start, self.rack_start + self.rack_count):
            rack_location = self._wms_rack_location(rack)
            taken = set(
                Location.with_context(active_test=False)
                .search([("location_id", "=", rack_location.id)])
                .mapped("name")
            )
            for level in range(1, self.level_count + 1):
                for depth in range(1, self.depth_to + 1):
                    name = self._wms_position_name(rack, level, depth)
                    if name in taken:
                        skipped += 1
                        continue
                    vals_list.append(
                        self._wms_position_values(
                            rack_location, rack, level, depth, name
                        )
                    )
        created = Location.create(vals_list) if vals_list else Location
        return created, skipped

    def action_generate(self):
        self.ensure_one()
        created, skipped = self._wms_generate()
        return {
            "type": "ir.actions.act_window",
            "name": _(
                "%(chamber)s — %(created)s position(s) created, %(skipped)s already there",
                chamber=self.chamber_id.wms_chamber_code,
                created=len(created),
                skipped=skipped,
            ),
            "res_model": "stock.location",
            "view_mode": "list,form",
            "domain": [("wms_chamber_id", "=", self.chamber_id.id)],
        }
