from odoo import _, models
from odoo.exceptions import UserError

INVENTORY_TEMPLATE = "l10n_ma_qs_stock_account.report_closing_inventory"


class IrActionsReport(models.Model):
    _inherit = "ir.actions.report"

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        # The detailed inventory archives itself in its own rendering, whatever calls it: the print
        # button and the report's address (/report/pdf, web/controllers/report.py:42-43) alike. A
        # final inventory is attached to its closing at its first rendering, an archived one is given
        # back as it is, a provisional one is rendered and kept nowhere.
        if not res_ids or self._get_report(report_ref).report_name != INVENTORY_TEMPLATE:
            return super()._render_qweb_pdf(report_ref, res_ids=res_ids, data=data)
        wizard = self.env["l10n_ma.stock.closing.wizard"].browse(res_ids)
        if len(wizard) != 1:
            raise UserError(_("Imprimez un inventaire détaillé à la fois."))
        company, closing, attachment, final = wizard._l10n_ma_inventory_state()
        if attachment:
            return attachment.raw.content, "pdf"
        content, kind = super()._render_qweb_pdf(report_ref, res_ids=res_ids, data=data)
        if final and kind == "pdf":
            wizard._l10n_ma_archive_inventory(company, closing, content)
        return content, kind
