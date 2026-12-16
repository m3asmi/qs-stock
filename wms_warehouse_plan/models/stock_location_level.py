# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""A level label, scanned in place of a position, and the position it gives.

The rack carries one label per level (``C1-R11-E4``); the operator scans it and
Odoo picks the depth. A level is not a record: it is the bins of one rack that
share one ``level``, as the generator writes them. Its lane is reached from the
corridor (P01) only, so the chosen bin is the deepest free one that every
shallower bin leaves reachable, and a level holds one owner, product and lot
(decision of 15 October 2026).
"""

import re

from odoo import _, api, models
from odoo.exceptions import UserError

# ``<rack name>-E<n>``: the rack name the generator writes, then the level code.
LEVEL_LABEL = re.compile(r"(?P<rack>.+)-(?P<level>E\d+)")


class StockLocation(models.Model):
    _inherit = "stock.location"

    # ------------------------------------------------------------------
    # Level label → its bins
    # ------------------------------------------------------------------

    @api.model
    def _wms_level_bins_domain(self, rack_name, level_code):
        return [
            ("location_id.name", "=", rack_name),
            ("level", "=", level_code),
            ("location_kind", "=", "bin"),
            ("wms_depth_position", ">", 0),
        ]

    @api.model
    def _wms_level_bins(self, label):
        """The bins of the level printed as ``label``, or an empty recordset.

        Matched on fields, not on names: the parent rack's name and the bins'
        ``level``. A label that two racks would answer is no level at all.
        """
        match = LEVEL_LABEL.fullmatch((label or "").strip())
        if not match:
            return self.browse()
        bins = self.search(
            self._wms_level_bins_domain(match.group("rack"), match.group("level"))
        )
        if len(bins.location_id) != 1:
            return self.browse()
        return bins

    @api.model
    def _wms_level_of(self, location):
        """The bins of the level ``location`` belongs to, or an empty recordset
        when it is not a level bin."""
        if (
            location.location_kind != "bin"
            or not location.level
            or location.wms_depth_position <= 0
        ):
            return self.browse()
        return self.search(
            [
                ("location_id", "=", location.location_id.id),
                ("level", "=", location.level),
                ("location_kind", "=", "bin"),
                ("wms_depth_position", ">", 0),
            ]
        )

    # ------------------------------------------------------------------
    # The position chosen in a level
    # ------------------------------------------------------------------

    @api.model
    def _wms_level_label(self, level_bins):
        return "%s-%s" % (level_bins[:1].location_id.name, level_bins[:1].level)

    # ------------------------------------------------------------------
    # Level labels, printed on the core location label sheet
    # ------------------------------------------------------------------

    @api.model
    def _wms_level_label_report_data(self, locations):
        """The data of the core location label report: one label per level
        under ``locations`` (a chamber or a rack), carrying the code the scan
        resolves (``_wms_level_bins``), rack by rack, level by level."""
        bins = self.search(
            [
                ("location_id", "child_of", locations.ids),
                ("location_kind", "=", "bin"),
                ("wms_depth_position", ">", 0),
                ("level", "!=", False),
            ]
        )
        levels = []
        for level_bins in bins.grouped(lambda b: (b.location_id, b.level)).values():
            code = self._wms_level_label(level_bins)
            match = LEVEL_LABEL.fullmatch(code)
            if match:
                levels.append((level_bins, code, int(match.group("level")[1:])))
        if not levels:
            raise UserError(
                _(
                    "No plan level under %(locations)s: level labels are printed "
                    "for a chamber or a rack whose positions were generated.",
                    locations=", ".join(locations.mapped("display_name")),
                )
            )
        unscannable = sorted(
            code
            for level_bins, code, _number in levels
            if self._wms_level_bins(code) != level_bins
        )
        if unscannable:
            raise UserError(
                _(
                    "The scan resolves no level for %(codes)s: another rack bears "
                    "the same name. Rename one of them before printing.",
                    codes=", ".join(unscannable),
                )
            )
        levels.sort(key=lambda item: (item[0].location_id.complete_name, item[2]))
        return {
            "labels": [
                {"barcode_value": code, "barcode_text": code, "name": code}
                for _bins, code, _number in levels
            ],
            # The core sheet of the location labels (stock), unchanged.
            "label_template": "stock.location_barcode_4x7_label",
            "layout": {"rows": 7, "columns": 4},
        }

    def _wms_action_print_level_labels(self):
        data = self._wms_level_label_report_data(self)
        return self.env["stock.location.label.layout"]._process_report_data(
            data, "4x7"
        )

    @api.model
    def _wms_lock_level(self, level_bins):
        """Serialise the operators resolving the same rack (rule 5).

        The row lock alone would let the second operator, once the first
        commits, choose on its repeatable-read snapshot taken before that
        commit. Writing the locked row makes PostgreSQL refuse that snapshot
        (concurrent update), and Odoo replays the request on fresh data.
        """
        rack_ids = tuple(level_bins.location_id.ids)
        self.env.cr.execute(
            "SELECT id FROM stock_location WHERE id IN %s FOR UPDATE", (rack_ids,)
        )
        self.env.cr.execute(
            "UPDATE stock_location SET write_date = write_date WHERE id IN %s",
            (rack_ids,),
        )

    @api.model
    def _wms_level_contents(self, level_bins):
        """``{(owner, product, lot)}`` stored in or coming into the level.

        ``lot`` is ``None`` when unknown: a pending move without detailed
        lines announces its owner and product, not its lot.
        """
        # sudo: the one-owner-per-level rule must see the stock of every
        # owner, including those the operator's rules hide from him.
        level_bins = level_bins.sudo()
        quants = self.env["stock.quant"].sudo().search(
            [("location_id", "in", level_bins.ids), ("quantity", ">", 0)]
        )
        contents = {(q.owner_id, q.product_id, q.lot_id) for q in quants}
        contents |= {
            (line.owner_id, line.product_id, line.lot_id)
            for line in level_bins.pending_in_move_line_ids
        }
        contents |= {
            (
                move.restrict_partner_id or move.picking_id.owner_id,
                move.product_id,
                None,
            )
            for move in level_bins.pending_in_move_ids.filtered(
                lambda move: not move.move_line_ids
            )
        }
        return contents

    @api.model
    def _wms_describe_content(self, owner, product, lot):
        return _(
            "%(product)s, lot %(lot)s, owner %(owner)s",
            product=product.display_name,
            lot=lot.name if lot else (_("unknown") if lot is None else _("none")),
            owner=owner.display_name or _("none"),
        )

    @api.model
    def _wms_check_level_goods(self, level_bins, owner, product, lot):
        """Rule 3: refuse goods other than those the level already holds."""
        foreign = sorted(
            {
                self._wms_describe_content(*content)
                for content in self._wms_level_contents(level_bins)
                if content[0] != owner
                or content[1] != product
                or (content[2] is not None and content[2] != lot)
            }
        )
        if foreign:
            raise UserError(
                _(
                    "Level %(level)s already holds %(content)s: it takes no "
                    "other owner, product or lot.",
                    level=self._wms_level_label(level_bins),
                    content="; ".join(foreign),
                )
            )

    @api.model
    def _wms_is_free_bin(self, location):
        return not location.wms_inactive_reason and location.fill_state == "empty"

    @api.model
    def _wms_reachable_free_bins(self, level_bins):
        """The free bins reached from the corridor, shallowest first.

        Walks the lane from the corridor: each bin must sit at the next depth
        and be free (not neutralised, ``fill_state`` empty); the walk stops at
        the first that is not, so nothing behind an occupied, neutralised or
        missing bin is ever reached.
        """
        reachable = self.browse()
        for depth, location in enumerate(
            level_bins.sorted("wms_depth_position"), start=1
        ):
            if location.wms_depth_position != depth or not self._wms_is_free_bin(
                location
            ):
                break
            reachable |= location
        return reachable

    @api.model
    def _wms_check_single_lot_pallet(self, pallet):
        """Rule (i), strict reading of « one level, one lot » (28 October
        2026): a pallet carrying several live lots enters no plan level."""
        if not pallet:
            return
        # As the call lot reads them: the lines with cartons left, else all.
        lines = pallet.lot_line_ids
        lots = (lines.filtered(lambda line: line.residual_carton_qty > 0) or lines).lot_id
        if len(lots) > 1:
            raise UserError(
                _(
                    "Pallet %(pallet)s carries several lots (%(lots)s): a plan "
                    "level holds one lot only. Store it in a relay zone or at a "
                    "location chosen by hand outside the plan.",
                    pallet=pallet.display_name,
                    lots=", ".join(sorted(lots.mapped("name"))),
                )
            )

    @api.model
    def _wms_level_choice(
        self, level_bins, owner, product, lot, retained=None, pallet=None
    ):
        """The bin a pallet of ``owner``, ``product``, ``lot`` goes to, read
        without the rack lock: the proposal uses it as it stands.

        The deepest reachable free bin; ``retained``, the position a control
        sheet retains, instead: the only one validation accepts. Raises
        ``UserError`` when the level holds other goods, when no bin is
        reachable, or when ``retained`` is no longer a reachable free bin;
        and for a ``pallet`` of several lots (rule (i)).
        """
        self._wms_check_single_lot_pallet(pallet)
        self._wms_check_level_goods(level_bins, owner, product, lot)
        reachable = self._wms_reachable_free_bins(level_bins)
        if not reachable:
            raise UserError(
                _(
                    "Level %(level)s is full: no free position can be reached "
                    "from the corridor.",
                    level=self._wms_level_label(level_bins),
                )
            )
        if not retained:
            return reachable[-1:]
        if retained not in reachable:
            raise UserError(
                _(
                    "Position %(position)s is taken or can no longer be reached "
                    "from the corridor of level %(level)s: have the control sheet "
                    "retain another location (« Suggérer » on the pallet's "
                    "control line).",
                    position=retained.display_name,
                    level=self._wms_level_label(level_bins),
                )
            )
        return retained

    @api.model
    def _wms_first_free_depth(
        self, level_bins, owner, product, lot, retained=None, pallet=None
    ):
        """``_wms_level_choice`` under the rack lock, for the bin the operator
        is about to store into (rule 5)."""
        if not level_bins:
            return self.browse()
        self._wms_lock_level(level_bins)
        # Read the bins as they are now, after the lock, not as cached.
        level_bins.invalidate_recordset()
        return self._wms_level_choice(
            level_bins, owner, product, lot, retained=retained, pallet=pallet
        )
