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

    # ------------------------------------------------------------------
    # The position chosen in a level
    # ------------------------------------------------------------------

    @api.model
    def _wms_level_label(self, level_bins):
        return "%s-%s" % (level_bins[:1].location_id.name, level_bins[:1].level)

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
    def _wms_first_free_depth(self, level_bins, owner, product, lot):
        """The bin a pallet of ``owner``, ``product``, ``lot`` goes to.

        Walks the lane from the corridor: each bin must sit at the next depth
        and be free (not neutralised, ``fill_state`` empty); the walk stops at
        the first that is not, so nothing behind an occupied, neutralised or
        missing bin is ever chosen. Raises ``UserError`` when the level holds
        other goods or when no bin is reachable.
        """
        if not level_bins:
            return self.browse()
        self._wms_lock_level(level_bins)
        # Read the bins as they are now, after the lock, not as cached.
        level_bins.invalidate_recordset()
        self._wms_check_level_goods(level_bins, owner, product, lot)
        chosen = self.browse()
        for depth, location in enumerate(
            level_bins.sorted("wms_depth_position"), start=1
        ):
            if location.wms_depth_position != depth or not self._wms_is_free_bin(
                location
            ):
                break
            chosen = location
        if not chosen:
            raise UserError(
                _(
                    "Level %(level)s is full: no free position can be reached "
                    "from the corridor.",
                    level=self._wms_level_label(level_bins),
                )
            )
        return chosen
