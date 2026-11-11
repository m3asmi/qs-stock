# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class WmsZoneCategory(models.Model):
    """ONSSA regulatory identity on top of the generic zone category.

    ``wms_zone_constraint`` supplies the mechanism — a symmetric incompatibility
    graph — without any data. This module supplies the regulation: the five
    national master authorisation types and the 26 functional subcategories of
    the ONSSA nomenclature. The approval numbers a warehouse holds are that warehouse's
    data, delivered by its own module.
    """

    _inherit = "wms.zone.category"
    _parent_store = True

    code = fields.Char(
        required=True,
        index=True,
        help="Stable technical code (PAOA_POS_NEG, PEC-01…). Referenced by "
        "imports and by the location proposal engine; never translated.",
    )
    onssa_approval_ref = fields.Char(
        string="ONSSA Approval",
        # The categories are shared by every company of the database; the
        # number is the approval one warehouse company holds.
        company_dependent=True,
        help="Approval number the warehouse holds for this category. Opposable "
        "to an inspector, so it is data and not a label.",
    )
    onssa_master = fields.Boolean(
        string="Master Authorisation",
        help="One of the national ONSSA authorisation types. A category with "
        "no parent and not marked as a master authorisation is unclassified: "
        "it refuses every other category until it is classified.",
    )
    temperature_regime = fields.Selection(
        selection=[
            ("positive", "Positive"),
            ("negative", "Negative"),
            ("both", "Positive and/or negative"),
            ("ambient", "Ambient"),
        ],
        help="Second criterion of the location proposal engine, right "
        "after the ONSSA category itself.",
    )
    parent_id = fields.Many2one(
        comodel_name="wms.zone.category",
        string="Master Category",
        ondelete="restrict",
        index=True,
        help="Empty for the five master authorisations; set for the 26 "
        "functional subcategories.",
    )
    parent_path = fields.Char(index=True)
    child_ids = fields.One2many(
        comodel_name="wms.zone.category",
        inverse_name="parent_id",
        string="Subcategories",
    )

    _code_uniq = models.Constraint(
        "unique(code)",
        "An ONSSA category code must be unique.",
    )

    def _onssa_master(self):
        """Return the master category this one answers to.

        The regulation applies per authorisation, not per functional
        subcategory: the annex says in as many words that ONSSA approvals "do
        not enumerate them individually".
        """
        self.ensure_one()
        return self.parent_id or self

    def is_incompatible_with(self, other):
        """Combine the fine declaration, the master rule and the temperature.

        Three reasons to refuse, and they add up rather than replace one
        another — an earlier version escalated straight to the master, which
        silently voided both other checks:

        1. an incompatibility declared **on the categories themselves**. The
           field is editable on all 26 subcategories, so a quality manager who
           declares a fine-grained rule must see it applied; a control believed
           active that is not is worse than no control.
        2. the compatibility matrix between master authorisations.
        3. **opposite temperature regimes**, even under one authorisation. The
           seven PAOA subcategories share an approval but not a chamber:
           cheeses are `positive`, frozen meat is `negative`. Escalating to the
           master alone declared them compatible.

        Overridden here rather than in ``wms_zone_constraint`` so the generic
        mechanism keeps working unchanged where no ONSSA data is loaded.
        """
        self.ensure_one()
        other.ensure_one()
        # 1. declaration carried by the categories themselves
        if super().is_incompatible_with(other):
            return True
        master_self, master_other = self._onssa_master(), other._onssa_master()
        # 2. an unclassified category refuses every approval, by rule
        if self._wms_is_unclassified() != other._wms_is_unclassified():
            return True
        # 3. Compatibility matrix between authorisations
        if master_self != master_other and super(
            WmsZoneCategory, master_self
        ).is_incompatible_with(master_other):
            return True
        # 4. opposite temperature regimes
        return self._wms_temperatures_conflict(other)

    def _wms_temperatures_conflict(self, other):
        """`positive` and `negative` cannot share a chamber; `both` fits either.

        `ambient` conflicts with every controlled regime: a shelf-stable good
        has nothing to do in a cold room, and the reverse would break the cold
        chain. Absence of a regime is not a conflict — it is missing data, and
        missing data must not block an operation on its own.
        """
        self.ensure_one()
        other.ensure_one()
        left, right = self.temperature_regime, other.temperature_regime
        if not left or not right or left == right:
            return False
        if "both" in (left, right):
            # `both` covers positive and negative, but not ambient.
            return "ambient" in (left, right)
        return True

    @api.constrains("parent_id")
    def _check_category_recursion(self):
        """Un cycle ferait boucler le calcul de `parent_path`.

        `_onssa_master()` ne remonte que d'un niveau, ce qui limite les dégâts
        au moment de la décision, mais `_parent_store` recalcule le chemin
        complet à chaque écriture.
        """
        if self._has_cycle():
            raise ValidationError(
                _("An ONSSA category cannot be its own ancestor.")
            )

    def _wms_is_unclassified(self):
        """A category with neither parent nor master-authorisation mark.

        Any real database carries some: ``wms_zone_constraint`` predates the
        ONSSA reference data and its categories are free-form. Without a parent
        such a category is treated as a master authorisation, and would sit
        alongside the five real ones with an empty incompatibility list —
        compatible with all of them. Frozen fish in an ambient chamber, no
        refusal, no alert.

        The mark (``onssa_master``), not the approval number: the number is a
        warehouse's own data and may be absent where the regulation is not.

        This is a **rule, not stored state**: an isolation written into
        ``incompatible_category_ids`` at install time would have to be cleaned
        up the day someone classifies the category, and forgetting that cleanup
        would freeze the refusal forever. Computing it means classifying lifts
        it, with nothing to undo.
        """
        self.ensure_one()
        return not self.parent_id and not self.onssa_master

    @api.model
    def _wms_list_unclassified(self):
        """Les catégories non classées, pour le journal d'installation."""
        return self.with_context(active_test=False).search([
            ("parent_id", "=", False),
            ("onssa_master", "=", False),
        ])
