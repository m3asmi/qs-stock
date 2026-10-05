# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import models


def _lang_to_dir(lang):
    """Return 'rtl' when the language code starts with 'ar', else 'ltr'."""
    if lang and lang.startswith("ar"):
        return "rtl"
    return "ltr"


def _resolve_active_lang(env, candidate_lang):
    """Return a language code that is guaranteed to be active in res.lang.

    Resolution order:
    1. candidate_lang, if it is in the installed/active codes.
    2. env.lang (the current user's context language — always active).
    3. 'en_US' (unconditional last resort; always present in a standard Odoo DB).

    This prevents QWebException: Invalid language code when a partner's stored
    lang or a hardcoded fallback is not an active res.lang row.
    """
    installed_codes = {code for code, _name in env["res.lang"].get_installed()}
    if candidate_lang and candidate_lang in installed_codes:
        return candidate_lang
    if env.lang and env.lang in installed_codes:
        return env.lang
    return "en_US"


class WmsReportDeliveryNote(models.AbstractModel):
    """QWeb report model for the delivery note (BL with photo + owner filter)."""

    _name = "report.wms_reports.report_wms_delivery_note"
    _description = "Delivery Note Report"

    def _get_report_values(self, docids, data=None):
        pickings = self.env["stock.picking"].browse(docids)
        # Build installed lang set once for use in template per-picking lang guard.
        installed_lang_codes = frozenset(
            code for code, _name in self.env["res.lang"].get_installed()
        )
        # Determine rendering language/direction from the first picking's partner lang.
        # When multiple pickings are rendered, the first one's lang drives layout
        # (each picking's template subtree uses t-lang on the partner directly).
        first_lang = False
        if pickings and pickings[0].partner_id:
            first_lang = pickings[0].partner_id.lang
        report_lang = _resolve_active_lang(self.env, first_lang)
        report_dir = _lang_to_dir(report_lang)
        return {
            "docs": pickings,
            "doc_ids": docids,
            "doc_model": "stock.picking",
            "report_lang": report_lang,
            "report_dir": report_dir,
            "installed_lang_codes": installed_lang_codes,
        }
