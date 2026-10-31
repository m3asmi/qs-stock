# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from datetime import timedelta

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError
from odoo.tools.misc import clean_context

from odoo.addons.qs_lot_hold.models.stock_lot import cursor_marker

# Marker set on the cursor while the search writes its result lines: a line is created or
# written only then, never from a caller's values (as the dossiers).
RESULT_KEY = "qs_lot_recall.exposure_result"

EXPOSURE_KINDS = [
    ("present", "In the Location"),
    ("moved", "Moved to Another Location"),
    ("consumed", "Consumed"),
    ("produced", "Produced from an Exposed Lot"),
    ("delivered", "Delivered"),
]


class QsLotRecallExposure(models.TransientModel):
    _name = "qs.lot.recall.exposure"
    _description = "Exposed Lots"

    location_id = fields.Many2one(
        "stock.location",
        string="Location",
        required=True,
        domain="[('usage', '=', 'internal')]",
    )
    date_from = fields.Datetime(
        string="From", required=True, default=lambda self: self._default_date_from()
    )
    date_to = fields.Datetime(string="To", required=True, default=fields.Datetime.now)
    reason = fields.Text(
        string="Reason for the Hold", help="Written in the hold decision of each exposed lot."
    )
    line_ids = fields.One2many(
        "qs.lot.recall.exposure.line", "exposure_id", string="Exposed Lots", readonly=True
    )
    lot_count = fields.Integer(string="Exposed Lot Count", compute="_compute_lot_count")
    # The company the search runs in (_qs_recall_exposure: the location's, or the current
    # one for a location shared by the companies): the search and its results are read
    # only while the user works in it (security/ir.access.csv).
    company_id = fields.Many2one("res.company", string="Company", readonly=True)

    @api.model
    def _default_date_from(self):
        return fields.Datetime.now() - timedelta(days=1)

    @api.depends("line_ids.lot_id")
    def _compute_lot_count(self):
        for exposure in self:
            exposure.lot_count = len(exposure.line_ids.lot_id)

    # The location's name shows to whoever reads the search (a many2one is read as
    # superuser, orm/fields_relational.py, convert_to_read): only a location the user reads,
    # checked with his rights once written (a default from the context included).
    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [{**vals, "company_id": self.env.company.id} for vals in vals_list]
        exposures = super().create(vals_list)
        exposures.location_id.with_env(self.env).check_access("read")
        for exposure in exposures:
            exposure._qs_set_company()
        return exposures

    def write(self, vals):
        vals.pop("company_id", None)
        res = super().write(vals)
        if "location_id" in vals:
            self.location_id.with_env(self.env).check_access("read")
        if {"location_id", "date_from", "date_to"} & set(vals):
            # The results of another location or period are no longer this search's.
            for exposure in self:
                exposure._qs_set_company()
                exposure.line_ids = [Command.clear()]
        return res

    # The super() below is write's: this method has no parent and returns nothing.
    def _qs_set_company(self):  # pylint: disable=missing-return
        """The company the search runs in, as _qs_recall_exposure does."""
        company = self.location_id.company_id or self.env.company
        super(QsLotRecallExposure, self).write({"company_id": company.id})

    def _qs_in_its_company(self):
        """This search in the company it ran in (set at its creation and when its location
        or period changes), whatever the current company of the request. Without the
        caller's default_* keys: they would fill the fields a result line leaves empty
        (an exposure line has no partner, most of them) with records he may not read."""
        self.ensure_one()
        # A dict replaces the context: `**` would keep the keys clean_context removes.
        # pylint: disable-next=context-overridden
        return self.with_context(clean_context(self.env.context)).with_company(
            self.company_id
        )

    def action_search(self):
        exposure = self._qs_in_its_company()
        vals_list = exposure.location_id._qs_recall_exposure(
            exposure.date_from, exposure.date_to
        )[1]
        with cursor_marker(self.env, RESULT_KEY, True):
            exposure.line_ids = [Command.clear()] + [Command.create(vals) for vals in vals_list]

    def action_hold_all(self):
        exposure = self._qs_in_its_company()
        exposure.location_id._qs_hold_exposed_lots(
            exposure.date_from, exposure.date_to, exposure.reason
        )
        exposure.action_search()


class QsLotRecallExposureLine(models.TransientModel):
    _name = "qs.lot.recall.exposure.line"
    _description = "Exposed Lot"
    _order = "lot_id, date, id"

    exposure_id = fields.Many2one(
        "qs.lot.recall.exposure",
        string="Exposure",
        required=True,
        index=True,
        ondelete="cascade",
    )
    kind = fields.Selection(EXPOSURE_KINDS, string="Exposure Kind", required=True)
    lot_id = fields.Many2one("stock.lot", string="Lot", required=True, ondelete="cascade")
    product_id = fields.Many2one(related="lot_id.product_id")
    uom_id = fields.Many2one(related="lot_id.product_id.uom_id", string="Unit")
    hold_state = fields.Selection(related="lot_id.qs_hold_state")
    location_id = fields.Many2one("stock.location", string="Location", ondelete="cascade")
    partner_id = fields.Many2one("res.partner", string="Customer", ondelete="cascade")
    quantity = fields.Float(digits="Product Unit")
    date = fields.Datetime()

    # The lines are the search's result: written by action_search only, from what the
    # user read. Values given by a caller would show the names of records he does not
    # read (a many2one, a related field, are read as superuser).
    @api.model_create_multi
    def create(self, vals_list):
        self._qs_check_result()
        return super().create(vals_list)

    def write(self, vals):
        self._qs_check_result()
        return super().write(vals)

    @api.model
    def _qs_check_result(self):
        if not (self.env.su or self.env.cr.cache.get(RESULT_KEY)):
            raise AccessError(
                self.env._("The results of a search are written by the search only.")
            )

    def action_lot_dossier(self):
        """The dossier of the line's lot, in the company the search ran in: a lot shared
        by the companies takes the current one otherwise (_qs_assemble)."""
        self.ensure_one()
        company = self.exposure_id.company_id
        lot = self.lot_id.with_company(company) if company else self.lot_id
        return lot.action_qs_lot_recall_dossier()
