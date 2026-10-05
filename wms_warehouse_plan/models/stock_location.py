# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""The chamber is a location, and belonging to one is a fact of the tree.

The business model asks for a single hierarchy — Entrepôt → Chambre → Zone → Allée → Rack
→ Niveau → Palette. TASK-071 modelled the chamber beside that tree instead, as
its own `wms.chamber`, and the location pointed at it by hand. The generator
then had to create a second object per chamber to hold the tree level, bound to
the first by nothing but a matching name: renaming a code orphaned the branch.

Here the chamber **is** the zone location. A location marked ``wms_is_chamber``
carries the code, the type, the wall position and the sanitary category;
``wms_chamber_id`` stops being a value someone types and becomes the nearest such
ancestor, computed from the tree. Moving a position under another chamber
re-points it; renaming a chamber changes nothing. There is no longer a way for
the two to disagree, because there is no longer a second thing.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class StockLocation(models.Model):
    """A chamber, a position inside one, or neither."""

    _inherit = "stock.location"

    # ------------------------------------------------------------------
    # What makes this location a chamber
    # ------------------------------------------------------------------

    wms_is_chamber = fields.Boolean(
        string="Is a chamber",
        index=True,
        # Aucun renvoi documentaire dans la bulle : l'opérateur qui la lit
        # n'a pas la documentation de conception sous les yeux (garde de couverture).
        help="Marks this location as a physical chamber: the level between the "
        "warehouse and its zones. Everything stored below belongs to it, "
        "however deep the tree goes.",
    )
    wms_chamber_code = fields.Char(
        string="Chamber code",
        index=True,
        copy=False,
        help="Short code opening every position address: C1 in C1_R10_E3_P07.",
    )
    wms_chamber_type = fields.Selection(
        selection=[
            ("storage", "Storage chamber"),
            ("preparation", "Preparation chamber"),
            ("relay", "Fictive relay chamber"),
        ],
        string="Chamber type",
    )
    wms_chamber_sequence = fields.Integer(
        string="Chamber sequence",
        default=10,
        help="Display order of the chambers, which a location tree does not "
        "otherwise carry.",
    )
    wms_wall_position = fields.Integer(
        string="Wall position",
        help="Highest depth position in this chamber. P01 is always on the "
        "corridor side and this position is always at the wall.",
    )

    # ------------------------------------------------------------------
    # Which chamber this location belongs to
    # ------------------------------------------------------------------

    wms_chamber_id = fields.Many2one(
        comodel_name="stock.location",
        string="Chamber",
        compute="_compute_wms_chamber_id",
        store=True,
        index=True,
        recursive=True,
        help="The chamber containing this position, read from the tree. A "
        "chamber is its own, which is what carries the answer downward.",
    )
    wms_chamber_location_ids = fields.One2many(
        comodel_name="stock.location",
        inverse_name="wms_chamber_id",
        string="Locations",
        help="Everything this chamber contains, the chamber itself included.",
    )
    wms_effective_zone_category_id = fields.Many2one(
        comodel_name="wms.zone.category",
        string="Effective ONSSA Category",
        compute="_compute_wms_effective_zone_category_id",
        store=True,
        index=True,
        help="Category used by location proposals. Conflicting chamber and "
        "location categories resolve to no category and are rejected.",
    )
    wms_depth_position = fields.Integer(
        string="Depth position",
        help="Structured P coordinate. P01 is the corridor side and numbering "
        "increases toward the wall.",
    )
    wms_inactive_reason = fields.Selection(
        # Une valeur neutre ; chaque exploitant ajoute ses motifs par
        # `selection_add` (par exemple `froid_clim`, dans le module du déploiement).
        selection=[("maintenance", "Inactive – maintenance")],
        string="Inactive reason",
        help="Neutralizes this physical position for new storage proposals "
        "without archiving it or deleting existing stock.",
    )

    # ------------------------------------------------------------------
    # Occupation of a chamber, read from its positions
    # ------------------------------------------------------------------

    wms_chamber_position_count = fields.Integer(
        string="Positions",
        compute="_compute_wms_chamber_occupancy",
        help="Nombre de positions de rangement (« bacs », "
        "``location_kind = 'bin'``) sous cette chambre, à toute profondeur. "
        "Zéro pour une chambre sans position, et toujours zéro sur un "
        "emplacement qui n'est pas une chambre.",
    )
    wms_chamber_occupied_count = fields.Integer(
        string="Positions occupées",
        compute="_compute_wms_chamber_occupancy",
        help="Positions actives (non neutralisées) qui ne sont pas "
        "strictement vides. Une position dont l'occupation est inconnue "
        "est comptée ici : mieux vaut annoncer une place de moins qu'une "
        "place qui n'existe pas.",
    )
    wms_chamber_free_count = fields.Integer(
        string="Positions libres",
        compute="_compute_wms_chamber_occupancy",
        help="Positions actives (non neutralisées) strictement vides "
        "(``fill_state`` à ``empty``). Ce compte n'est pas celui des "
        "emplacements que le moteur peut proposer : le moteur accepte "
        "aussi un bac déjà entamé quand sa catégorie de stockage autorise "
        "le mélange.",
    )
    wms_chamber_neutralized_count = fields.Integer(
        string="Positions neutralisées",
        compute="_compute_wms_chamber_occupancy",
        help="Positions portant un motif d'inactivation (``wms_inactive_"
        "reason``) : comptées à part, ni occupées ni libres.",
    )

    @api.depends(
        "wms_is_chamber",
        "wms_chamber_location_ids.location_kind",
        "wms_chamber_location_ids.fill_state",
        "wms_chamber_location_ids.wms_inactive_reason",
    )
    def _compute_wms_chamber_occupancy(self):
        """Occupation d'une chambre, comptée sur ses seules positions.

        Non stocké, volontairement : le calcul porte sur
        ``wms_chamber_location_ids``, borné par chambre — le générateur
        produit rayon × niveau × profondeur, soit quelques dizaines à
        quelques centaines de positions, jamais l'entrepôt entier — et ne
        sert qu'à
        l'affichage d'une fiche ou d'une liste de chambres, jamais à un tri ou
        une recherche qui justifierait un index. Stocker ces compteurs
        obligerait à répercuter, depuis chaque position, un recalcul agrégé
        sur sa chambre à chaque changement de ``fill_state`` ou de
        neutralisation ; ``stock_location_fill_state`` porte déjà ce câblage
        pour la position elle-même, et le dupliquer pour une agrégation bon
        marché à la lecture n'apporterait rien. Les dépendances déclarées
        suffisent à invalider le cache dès qu'une position change de nature,
        d'occupation ou de neutralisation.
        """
        for location in self:
            if not location.wms_is_chamber:
                location.wms_chamber_position_count = 0
                location.wms_chamber_occupied_count = 0
                location.wms_chamber_free_count = 0
                location.wms_chamber_neutralized_count = 0
                continue
            positions = location.wms_chamber_location_ids.filtered(
                lambda candidate: candidate.location_kind == "bin"
            )
            neutralized = positions.filtered("wms_inactive_reason")
            active_positions = positions - neutralized
            # Libre veut dire strictement `empty` : un `fill_state` non
            # renseigné n'est pas une promesse de place, et mieux vaut
            # annoncer une place de moins qu'une place qui n'existe pas.
            # Ce compte ne prétend pas dire ce que le moteur proposera —
            # lui accepte aussi un bac entamé si la catégorie de stockage
            # autorise le mélange. C'est un état d'occupation, pas une
            # capacité d'accueil.
            free = active_positions.filtered(
                lambda candidate: candidate.fill_state == "empty"
            )
            location.wms_chamber_position_count = len(positions)
            location.wms_chamber_occupied_count = len(active_positions - free)
            location.wms_chamber_free_count = len(free)
            location.wms_chamber_neutralized_count = len(neutralized)

    _wms_chamber_code_uniq = models.Constraint(
        "unique(wms_chamber_code)",
        "A chamber code must be unique.",
    )

    @api.depends("wms_is_chamber", "location_id.wms_chamber_id")
    def _compute_wms_chamber_id(self):
        """The nearest chamber at or above this location.

        A chamber answers itself. That is not a curiosity: it is how the answer
        reaches every descendant in one step each, and it is the same shape
        ``stock_location_zone`` uses for ``zone_location_id``.
        """
        for location in self:
            if location.wms_is_chamber:
                location.wms_chamber_id = location
            else:
                location.wms_chamber_id = location.location_id.wms_chamber_id

    @api.depends("wms_chamber_id.wms_zone_category_id", "wms_zone_category_id")
    def _compute_wms_effective_zone_category_id(self):
        for location in self:
            chamber_category = location.wms_chamber_id.wms_zone_category_id
            location_category = location.wms_zone_category_id
            conflict = (
                chamber_category
                and location_category
                and chamber_category != location_category
            )
            location.wms_effective_zone_category_id = (
                False if conflict else chamber_category or location_category
            )

    # ------------------------------------------------------------------
    # Constraints
    # ------------------------------------------------------------------

    @api.constrains("wms_is_chamber", "is_zone")
    def _check_chamber_is_a_zone(self):
        """A chamber that is not a zone yields no bin below it.

        ``stock_location_zone`` derives ``location_kind`` from the tree alone,
        and the proposal engine keeps nothing but bins. A chamber left unflagged
        would look complete and propose nothing — the failure this whole module
        exists to prevent.
        """
        for chamber in self.filtered("wms_is_chamber"):
            if not chamber.is_zone:
                raise ValidationError(
                    _(
                        "Chamber %(chamber)s must also be a zone: positions "
                        "below a location that is not a zone are never "
                        "proposed. Tick “Is a Zone Location?”.",
                        chamber=chamber.display_name,
                    )
                )

    @api.constrains("wms_is_chamber", "wms_chamber_code")
    def _check_chamber_has_a_code(self):
        for chamber in self.filtered("wms_is_chamber"):
            if not (chamber.wms_chamber_code or "").strip():
                raise ValidationError(
                    _(
                        "Chamber %(chamber)s must declare a code: it opens the "
                        "address of every position it holds.",
                        chamber=chamber.display_name,
                    )
                )

    @api.constrains("wms_is_chamber", "wms_chamber_type", "wms_wall_position")
    def _check_wall_position(self):
        """INV-098/099: bounded storage starts at P01 and ends at the wall."""
        for chamber in self.filtered("wms_is_chamber"):
            wall_position = chamber.wms_wall_position
            if chamber.wms_chamber_type == "storage" and wall_position < 1:
                raise ValidationError(
                    _(
                        "Storage chamber %(chamber)s must declare a positive "
                        "wall position.",
                        chamber=chamber.wms_chamber_code,
                    )
                )
            if wall_position < 0:
                raise ValidationError(
                    _(
                        "The wall position of chamber %(chamber)s cannot be "
                        "negative.",
                        chamber=chamber.wms_chamber_code,
                    )
                )

    @api.constrains("wms_wall_position", "wms_is_chamber")
    def _check_existing_location_depths(self):
        """Prevent lowering a bound below an existing physical position."""
        for chamber in self.filtered(
            lambda location: location.wms_is_chamber and location.wms_wall_position
        ):
            out_of_bounds = chamber.wms_chamber_location_ids.filtered(
                lambda location, wall=chamber.wms_wall_position: (
                    location.wms_depth_position > wall
                )
            )
            if out_of_bounds:
                raise ValidationError(
                    _(
                        "Chamber %(chamber)s ends at P%(wall)02d; location "
                        "%(location)s is already at P%(depth)02d.",
                        chamber=chamber.wms_chamber_code,
                        wall=chamber.wms_wall_position,
                        location=out_of_bounds[0].display_name,
                        depth=out_of_bounds[0].wms_depth_position,
                    )
                )

    @api.constrains("wms_chamber_id", "wms_depth_position")
    def _check_depth_within_chamber(self):
        """INV-098/099: compare the structured P coordinate to its chamber."""
        for location in self:
            depth = location.wms_depth_position
            if not depth:
                continue
            chamber = location.wms_chamber_id
            if not chamber or chamber == location:
                raise ValidationError(
                    _(
                        "Location %(location)s declares a depth but sits in no "
                        "chamber. Move it under one, or clear the depth.",
                        location=location.display_name,
                    )
                )
            if depth < 1:
                raise ValidationError(
                    _(
                        "Location %(location)s must start at P01: depth "
                        "positions increase from the corridor toward the wall.",
                        location=location.display_name,
                    )
                )
            wall_position = chamber.wms_wall_position
            if wall_position and depth > wall_position:
                raise ValidationError(
                    _(
                        "Chamber %(chamber)s ends at P%(wall)02d; location "
                        "%(location)s cannot use P%(depth)02d.",
                        chamber=chamber.wms_chamber_code,
                        wall=wall_position,
                        location=location.display_name,
                        depth=depth,
                    )
                )
