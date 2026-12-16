# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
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
``Chambre-Rayon-Étage-Position``, e.g. ``C1-R10-E3-P07``.
"""

import logging
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)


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
        help="Carries the capacity of each generated position. The Location "
        "proposal engine proposes a position without a category, or whose "
        "category allows new products only if the location is empty, only "
        "while it is empty.",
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
    # Naming — Chambre-Rayon-Étage-Position
    # ------------------------------------------------------------------

    def _wms_rack_code(self, rack):
        return "R%02d" % rack

    def _wms_level_code(self, level):
        """``E3``, one digit, as the domain language writes it."""
        return "E%d" % level

    def _wms_rack_name(self, rack):
        return "%s-%s" % (self.chamber_id.wms_chamber_code, self._wms_rack_code(rack))

    def _wms_position_name(self, rack, level, depth):
        return "%s-%s-P%02d" % (
            self._wms_rack_name(rack),
            self._wms_level_code(level),
            depth,
        )

    @api.model
    def _wms_hyphenate_legacy_addresses(self):
        """Rename the addresses generated before the hyphen: C1_R10_E3_P07.

        Left as they were, a second run of the generator would not find its
        own racks by name and would build each of them again. Only the names
        the generator could have written are touched (numbers from 1, its own
        padding), and only renamed: nothing changes parent. When the hyphen
        rack already exists beside the legacy one, the legacy rack and its
        positions are left as they are, with a warning; the generator knows
        positions by their coordinates, so it does not create them again. A
        name already taken under the same parent is left alone, with a
        warning. Returns the count of locations renamed.
        """
        Location = self.env["stock.location"].with_context(active_test=False)
        renamed = 0
        chambers = Location.search(
            [("wms_is_chamber", "=", True), ("wms_chamber_code", "!=", False)]
        )
        for chamber in chambers:
            code = chamber.wms_chamber_code
            rack_pattern = re.compile(r"%s_R(\d+)" % re.escape(code))
            for rack in Location.search([("location_id", "=", chamber.id)]):
                match = rack_pattern.fullmatch(rack.name)
                number = match and self._wms_generated_number(match.group(1), 2)
                if not number:
                    continue
                if rack.usage != "internal":
                    # The generator makes internal racks only: a view or any
                    # other location with that name is not one of them.
                    _logger.warning(
                        "Location %s (id %s) and its children left as they are:"
                        " usage %s, not a rack the generator made.",
                        rack.name,
                        rack.id,
                        rack.usage,
                    )
                    continue
                target_name = "%s-%s" % (code, self._wms_rack_code(number))
                twin = Location.search(
                    [("location_id", "=", chamber.id), ("name", "=", target_name)],
                    limit=1,
                )
                if twin:
                    _logger.warning(
                        "Rack %s (id %s) and its positions left as they are: rack"
                        " %s (id %s) already exists under %s.",
                        rack.name,
                        rack.id,
                        twin.name,
                        twin.id,
                        chamber.complete_name,
                    )
                    continue
                renamed += self._wms_hyphenate_positions(rack, target_name)
                renamed += self._wms_rename_if_free(rack, target_name)
        return renamed

    def _wms_hyphenate_positions(self, rack, target_name):
        Location = self.env["stock.location"].with_context(active_test=False)
        pattern = re.compile(r"%s_E(\d+)_P(\d+)" % re.escape(rack.name))
        done = 0
        for position in Location.search([("location_id", "=", rack.id)]):
            match = pattern.fullmatch(position.name)
            level = match and self._wms_generated_number(match.group(1), 1)
            depth = match and self._wms_generated_number(match.group(2), 2)
            if level and depth:
                name = "%s-%s-P%02d" % (target_name, self._wms_level_code(level), depth)
                done += self._wms_rename_if_free(position, name)
        return done

    @api.model
    def _wms_generated_number(self, digits, width):
        """The number, if the generator could have written these digits."""
        number = int(digits)
        return number if number >= 1 and "%0*d" % (width, number) == digits else 0

    @api.model
    def _wms_rename_if_free(self, location, name):
        parent = location.location_id
        taken = (
            self.env["stock.location"]
            .with_context(active_test=False)
            .search_count([("location_id", "=", parent.id), ("name", "=", name)])
        )
        if taken:
            _logger.warning(
                "Location %s (id %s) not renamed: %s already exists under %s.",
                location.name,
                location.id,
                name,
                parent.complete_name,
            )
            return 0
        location.name = name
        return 1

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
        if existing.usage == "internal":
            return existing
        if not existing:
            holder = self._wms_rack_holding(rack)
            if holder:
                return holder
        if existing:
            raise UserError(
                _(
                    "%(location)s already exists in chamber %(chamber)s but is not "
                    "a storage rack. Rename or move it before generating, so that "
                    "the rack is not created a second time beside it.",
                    location=existing.display_name,
                    chamber=chamber.wms_chamber_code,
                )
            )
        return self.env["stock.location"].create(
            {
                "name": name,
                "usage": "internal",
                "location_id": chamber.id,
                "company_id": chamber.company_id.id,
            }
        )

    def _wms_rack_holding(self, rack):
        """The rack renamed by hand, known by the rack code its positions carry.

        A rack is found by name first; once someone renames it, only its
        positions still say which rack it is. Two racks of the chamber holding
        the same code cannot be told apart: generation stops and names them,
        rather than guess or build a third, empty one.
        """
        chamber = self.chamber_id
        positions = (
            self.env["stock.location"]
            .with_context(active_test=False)
            .search(
                [
                    ("wms_chamber_id", "=", chamber.id),
                    ("usage", "=", "internal"),
                    ("location_kind", "=", "bin"),
                    ("rack", "=", self._wms_rack_code(rack)),
                ]
            )
        )
        holders = positions.location_id.filtered(
            lambda loc: loc.location_id == chamber and loc.usage == "internal"
        )
        if len(holders) > 1:
            raise UserError(
                _(
                    "Rack %(rack)s of chamber %(chamber)s is held by several "
                    "locations: %(locations)s. Gather its positions under one of "
                    "them before generating.",
                    rack=self._wms_rack_code(rack),
                    chamber=chamber.wms_chamber_code,
                    locations=", ".join(holders.sorted("id").mapped("display_name")),
                )
            )
        return holders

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
        # A position is known by its coordinates anywhere in the chamber,
        # archived or not, whatever its name or rack: a legacy C1_R10 left
        # beside a C1-R10 must not have its positions built a second time.
        # Only a position holds them: an internal bin, as the generator makes.
        held = {
            (loc.rack, loc.level, loc.wms_depth_position)
            for loc in Location.with_context(active_test=False).search(
                [
                    ("wms_chamber_id", "=", chamber.id),
                    ("usage", "=", "internal"),
                    ("location_kind", "=", "bin"),
                    ("rack", "!=", False),
                ]
            )
        }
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
                    coordinates = (
                        self._wms_rack_code(rack),
                        self._wms_level_code(level),
                        depth,
                    )
                    if name in taken or coordinates in held:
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
