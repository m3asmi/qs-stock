# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import logging
from datetime import date

import werkzeug.exceptions

from odoo import http
from odoo.addons.portal.controllers.portal import CustomerPortal
from odoo.http import request
from odoo.tools import get_lang

_logger = logging.getLogger(__name__)


class WmsPortalStock(CustomerPortal):
    """Owner-scoped client portal for 3PL stock visibility."""

    # ------------------------------------------------------------------ #
    #  Owner resolution                                                    #
    # ------------------------------------------------------------------ #

    def _wms_portal_owner_partners(self):
        """Return the set of res.partner ids the current portal user may see
        stock for.

        Resolution rule: the user's commercial_partner_id and all its
        child contacts.  This lets a company-level portal user see stock
        for all their subsidiary sites (child_of commercial_partner_id).
        A plain contact-level user sees only their own commercial partner
        scope.
        """
        partner = request.env.user.partner_id
        commercial = partner.commercial_partner_id
        # child_of ORM operator already includes the parent itself
        return request.env["res.partner"].search(
            [("id", "child_of", commercial.id)]
        )

    def _wms_assert_owner_access(self, owner_id):
        """Raise 403 if owner_id is not in the caller's allowed partner set."""
        allowed = self._wms_portal_owner_partners()
        if owner_id not in allowed.ids:
            raise werkzeug.exceptions.Forbidden()

    def _wms_document_lang(self):
        """La langue des documents téléchargés : celle du contact du client.

        Comme les documents de livraison suivent la langue de leur
        destinataire, le PDF et le XLSX suivent celle du contact, pas celle de
        la session, figée à la connexion. Une langue inactive retombe sur celle
        de la session (`get_lang`). En arabe, la mise en page du rapport et la
        feuille se lisent alors de droite à gauche.
        """
        return get_lang(request.env, request.env.user.lang).code

    # ------------------------------------------------------------------ #
    #  Portal home counter                                                 #
    # ------------------------------------------------------------------ #

    def _prepare_portal_counter_values(self, counter):
        """Odoo 20 : le compteur de la carte portal.entry « My Stock ».

        Le comptage se fait sous les droits du client (``read``), comme la
        page /my/stock : la règle du portail borne les quants à ses
        propriétaires.
        """
        if counter == "stock_count":
            owner_partners = self._wms_portal_owner_partners()
            return (
                "stock.quant",
                [
                    ("owner_id", "in", owner_partners.ids),
                    ("location_id.usage", "=", "internal"),
                    ("quantity", ">", 0),
                ],
                "read",
            )
        return super()._prepare_portal_counter_values(counter)

    # ------------------------------------------------------------------ #
    #  /my/stock — live stock list                                         #
    # ------------------------------------------------------------------ #

    @http.route(
        "/my/stock",
        type="http",
        auth="user",
        website=True,
        methods=["GET"],
    )
    def portal_my_stock(self, **kwargs):
        """Display the real-time stock for the current portal user's owner."""
        owner_partners = self._wms_portal_owner_partners()
        quants = request.env["stock.quant"].search(
            [
                ("owner_id", "in", owner_partners.ids),
                ("location_id.usage", "=", "internal"),
                ("quantity", ">", 0),
            ],
            order="product_id, location_id",
        )
        values = {
            "quants": quants,
            "owner_partners": owner_partners,
            # La colonne Propriétaire n'a d'intérêt que si les lignes affichées
            # couvrent plusieurs propriétaires (sociétés filles) ; le cas usuel
            # d'un client ne voyant que son propre stock n'a rien à y lire.
            "show_owner_column": len(quants.mapped("owner_id")) > 1,
            "page_name": "stock",
        }
        return request.render("wms_portal.portal_my_stock", values)

    # ------------------------------------------------------------------ #
    #  /my/stock/history — stock-at-a-date form + result                  #
    # ------------------------------------------------------------------ #

    @http.route(
        "/my/stock/history",
        type="http",
        auth="user",
        website=True,
        methods=["GET", "POST"],
    )
    def portal_stock_history(self, **kwargs):
        """Stock-at-a-date: single as-of date (GET = picker form, POST = result)."""
        owner_partners = self._wms_portal_owner_partners()
        history_date_str = kwargs.get("history_date", "")
        history_lines = None
        error = None

        if request.httprequest.method == "POST" and history_date_str:
            try:
                history_date = date.fromisoformat(history_date_str)
            except ValueError:
                error = "Format de date invalide."
                history_date = None

            if history_date:
                # Une seule source pour l'écran, le XLSX et le PDF : elle sait
                # que `stock.quant` n'honore pas `to_date` sur ce socle et
                # reconstitue la date passée depuis les mouvements.
                history_lines = request.env[
                    "wms.portal.stock.history"
                ]._wms_stock_lines(owner_partners, history_date)
        else:
            history_date = None

        # Même règle que sur /my/stock : la colonne Propriétaire ne s'affiche
        # que si les lignes rendues couvrent plusieurs propriétaires.
        show_owner_column = bool(
            history_lines
            and len({line.owner_id.id for line in history_lines}) > 1
        )

        values = {
            "owner_partners": owner_partners,
            "history_date": history_date_str,
            "history_lines": history_lines,
            "show_owner_column": show_owner_column,
            "error": error,
            "page_name": "stock_history",
        }
        return request.render("wms_portal.portal_stock_history", values)

    # ------------------------------------------------------------------ #
    #  /my/stock/history/xlsx — XLSX export                               #
    # ------------------------------------------------------------------ #

    @http.route(
        "/my/stock/history/xlsx",
        type="http",
        auth="user",
        website=True,
        methods=["GET"],
    )
    def portal_stock_history_xlsx(self, **kwargs):
        """Download stock-at-a-date as XLSX for the current owner."""
        owner_partners = self._wms_portal_owner_partners()
        history_date_str = kwargs.get("history_date", "")
        if not history_date_str:
            raise werkzeug.exceptions.BadRequest(
                "Le paramètre history_date est obligatoire."
            )
        try:
            history_date = date.fromisoformat(history_date_str)
        except ValueError:
            raise werkzeug.exceptions.BadRequest("Format de date invalide.")

        # Create a transient export record and render via report_xlsx.
        # Il ne porte plus de quants : à une date passée, aucun quant ne
        # représente l'état d'alors. Le rapport résout ses lignes depuis le
        # périmètre et la date, par le même chemin que l'écran.
        export_rec = request.env["wms.portal.stock.history"].create(
            {
                "owner_partner_ids": [(6, 0, owner_partners.ids)],
                "history_date": str(history_date),
            }
        )
        xlsx_bytes, _fmt = (
            request.env["report.wms_portal.stock_history_xlsx"]
            .with_context(
                active_model="wms.portal.stock.history",
                lang=self._wms_document_lang(),
            )
            .create_xlsx_report([export_rec.id], {})
        )
        filename = f"stock_history_{history_date_str}.xlsx"
        return request.make_response(
            xlsx_bytes,
            headers=[
                ("Content-Type", "application/vnd.openxmlformats-officedocument"
                 ".spreadsheetml.sheet"),
                ("Content-Disposition", f'attachment; filename="{filename}"'),
            ],
        )

    # ------------------------------------------------------------------ #
    #  /my/stock/history/pdf — PDF export                                 #
    # ------------------------------------------------------------------ #

    @http.route(
        "/my/stock/history/pdf",
        type="http",
        auth="user",
        website=True,
        methods=["GET"],
    )
    def portal_stock_history_pdf(self, **kwargs):
        """Download stock-at-a-date as PDF for the current owner."""
        owner_partners = self._wms_portal_owner_partners()
        history_date_str = kwargs.get("history_date", "")
        if not history_date_str:
            raise werkzeug.exceptions.BadRequest(
                "Le paramètre history_date est obligatoire."
            )
        try:
            history_date = date.fromisoformat(history_date_str)
        except ValueError:
            raise werkzeug.exceptions.BadRequest("Format de date invalide.")

        export_rec = request.env["wms.portal.stock.history"].create(
            {
                "owner_partner_ids": [(6, 0, owner_partners.ids)],
                "history_date": str(history_date),
            }
        )
        pdf_bytes, _fmt = (
            request.env["ir.actions.report"]
            .with_context(lang=self._wms_document_lang())
            ._render_qweb_pdf(
                "wms_portal.action_report_stock_history_pdf",
                [export_rec.id],
            )
        )
        filename = f"stock_history_{history_date_str}.pdf"
        return request.make_response(
            pdf_bytes,
            headers=[
                ("Content-Type", "application/pdf"),
                ("Content-Disposition", f'attachment; filename="{filename}"'),
            ],
        )
