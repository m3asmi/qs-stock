from datetime import datetime, time

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.tools.misc import format_date


class StockMove(models.Model):
    _inherit = "stock.move"

    # D8 of tasks/FEAT-20-stock-valorise-ma-2.md: the proof belongs to the event. A scrap, native or
    # the destruction of a held lot (qs_lot_hold), is justified for the VAT of shortages (CGI 2026,
    # art. 101-1°) by at least one document here, read when the assistant runs; a document attached
    # to the lot justifies nothing.
    l10n_ma_destruction_report_ids = fields.Many2many(
        "ir.attachment", "l10n_ma_stock_move_destruction_report_rel", "move_id", "attachment_id",
        string="Procès-verbal de destruction", copy=False,
        help="Procès-verbal de la destruction : un rebut qui en porte au moins un est justifié, et la "
        "TVA déduite sur les marchandises détruites n'est pas reversée (CGI, art. 101-1°).",
    )

    def write(self, vals):
        # A done move keeps its date against a later one in a company of the `ma` chart: a
        # manufacturing order redates all its done moves at its completion (mrp_production.py:
        # 2428-2434), and the stock at a past date, quantities as value, reads that date. The other
        # moves of the write get it; an earlier date stays allowed (backdated inventory,
        # stock/models/stock_quant.py:1058-1061).
        if vals.get("date"):
            kept = self._l10n_ma_stock_keeping_date(fields.Datetime.to_datetime(vals["date"]))
            if kept:
                rest = {key: value for key, value in vals.items() if key != "date"}
                if rest:
                    kept.write(rest)
                if self - kept:
                    (self - kept).write(vals)
                return True
        return super().write(vals)

    def _l10n_ma_stock_keeping_date(self, new_date):
        """Those of these moves, done in a company of the `ma` chart, that `new_date` would date later."""
        return self.filtered(lambda m: m.state == "done" and m.company_id.chart_template == "ma"
                             and m.date and new_date > m.date)

    def _action_done(self, cancel_backorder=False):
        moves = super()._action_done(cancel_backorder=cancel_backorder)
        # No value is born without a move: a good valued at standard cost in a company of the `ma`
        # chart is refused at its first valued move there, a product shared by all companies
        # included (its method is company dependent, account/models/product.py:207-217).
        valued = moves.filtered(lambda m: m.state == "done" and (m.is_in or m.is_out)
                                and m.company_id.chart_template == "ma")
        for company, company_moves in valued.grouped("company_id").items():
            company.sudo()._l10n_ma_stock_check_standard(company_moves.product_id.product_tmpl_id)
        return moves

    def _l10n_ma_stock_check_correctable(self):
        """Odoo replays a corrected move value with the current cost method (stock_account
        product_value.py:110-121, stock_move.py:362-373): a done move dated before the last change
        of method of its company (`ma` chart) is corrected by a manual entry instead."""
        for move in self.filtered(lambda m: m.state == "done" and m.company_id.chart_template == "ma"):
            start = move.company_id.l10n_ma_stock_revaluation_date
            if start and move.date < datetime.combine(start, time.min):
                raise UserError(_(
                    "Le mouvement %(move)s est antérieur au changement de méthode de coût du %(date)s : "
                    "Odoo rejouerait sa correction avec la méthode actuelle. Corrigez sa valeur par une "
                    "écriture manuelle.",
                    move=move.reference or move.display_name,
                    date=format_date(self.env, start),
                ))

    def _get_account_move_line_vals(self):
        # Perpetual valuation: a surplus found at the inventory comes from the inventory location
        # and Odoo credits that location's account, the shortage account under 658 (stock_move.py:
        # 296-312). With a surplus account set (under 758, D-10), the surplus is credited there, for
        # a company of the `ma` chart only (invariant 1).
        vals_list = super()._get_account_move_line_vals()
        company = self.company_id
        gain = company.l10n_ma_inventory_gain_account_id
        source = self.location_id
        if company.chart_template == "ma" and gain and source.usage == "inventory" and source.valuation_account_id:
            for vals in vals_list:
                if vals["account_id"] == source.valuation_account_id.id:
                    vals["account_id"] = gain.id
        return vals_list
