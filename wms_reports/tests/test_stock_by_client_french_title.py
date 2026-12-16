# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""The delivery note, Stock by client and Shipments by client PDFs read in
French on a French database.

The source of these templates is French and en.po translates it, which
rewrites the English value of the view: without its own fr.po entry the French
rendering falls back to that English value."""
import re

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.convert import convert_file

DELIVERY_NOTE = "wms_reports.report_wms_delivery_note_document"
STOCK_BY_CLIENT = "wms_reports.report_wms_stock_by_client"
SHIPMENTS_BY_CLIENT = "wms_reports.report_wms_expedition_by_client"

# Every term en.po translates in each template: (French source, en.po value).
TERMS = {
    DELIVERY_NOTE: [
        ("Bon de livraison", "Delivery note"),
        ("Référence", "Reference"),
        ("Date", "Date"),
        ("Origine", "Source"),
        ("Client (Propriétaire)", "Client (Owner)"),
        ("Photo", "Photo"),
        ("Référence interne", "Internal Reference"),
        ("Produit", "Product"),
        ("Qté demandée", "Requested Qty"),
        ("Qté faite", "Done Qty"),
        ("Unité", "Unit"),
        ("Lot / N° de série", "Lot / Serial No."),
        ("Aucun mouvement de stock.", "No stock movements."),
        ("Signature Expéditeur", "Sender Signature"),
        ("Signature Destinataire", "Recipient Signature"),
        ("Client", "Client"),
    ],
    STOCK_BY_CLIENT: [
        ("Stock par client", "Stock by client"),
        ("Date", "Date"),
        ("Client", "Client"),
        ("Emplacement", "Location"),
        ("Quantité", "Quantity"),
        (
            "Aucune donnée de stock pour les critères choisis.",
            "No stock data for the chosen criteria.",
        ),
    ],
    SHIPMENTS_BY_CLIENT: [
        ("Expéditions par client", "Shipments by client"),
        ("Date", "Date"),
        ("Client", "Client"),
        ("Période", "Period"),
        ("Référence BL", "Delivery Ref."),
        ("Qté Expédiée", "Shipped Qty"),
        # en.po also lists "Quantité" here, but this template has no such term.
        ("Destination", "Destination"),
        (
            "Aucune expédition pour les critères choisis.",
            "No expeditions for the chosen criteria.",
        ),
    ],
}


def _contains(text, label):
    """The label as a whole term: "Unit" is not found in "Unité"."""
    return re.search(rf"(?<!\w){re.escape(label)}(?!\w)", text) is not None


@tagged("post_install", "-at_install", "wms_reports")
class TestStockByClientFrenchTitle(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        # As an upgrade of the module on a French database: the templates are
        # written again from their files (English value = French source), then
        # the catalogues of every installed language are loaded together.
        for path in (
            "report/wms_report_delivery_note.xml",
            "report/wms_report_stock_by_client.xml",
            "report/wms_report_expedition_by_client.xml",
        ):
            convert_file(
                cls.env, "wms_reports", path, {}, mode="update", noupdate=False
            )
        cls.env["ir.module.module"]._load_module_terms(
            ["wms_reports"], ["en_US", "fr_FR"], overwrite=True
        )
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Titre", "is_company": True, "lang": "fr_FR"}
        )

    def _render_fr(self, xmlid, docids, data=None):
        # Printed by a French user: the template is compiled in their language.
        report = self.env["ir.actions.report"].with_context(lang="fr_FR")
        html, _mime = report._render_qweb_html(xmlid, docids, data=data)
        return html.decode()

    def _assert_french(self, text, pairs):
        for french, english in pairs:
            self.assertTrue(_contains(text, french), french)
            if english != french:
                self.assertFalse(_contains(text, english), english)

    def test_stock_by_client_title_is_french(self):
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date": "2026-01-15",
        }
        html = self._render_fr(
            "wms_reports.action_report_wms_stock_by_client", [], data
        )
        self.assertIn("<h2>Stock par client</h2>", html)
        self.assertNotIn("Stock by client", html)
        self._assert_french(
            html,
            [
                ("Emplacement", "Location"),
                ("Quantité", "Quantity"),
                (
                    "Aucune donnée de stock pour les critères choisis.",
                    "No stock data for the chosen criteria.",
                ),
            ],
        )

    def test_shipments_by_client_labels_are_french(self):
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date_from": "2026-01-01",
            "date_to": "2026-01-31",
        }
        html = self._render_fr(
            "wms_reports.action_report_wms_expedition_by_client", [], data
        )
        self._assert_french(
            html,
            [
                ("Expéditions par client", "Shipments by client"),
                ("Période", "Period"),
                ("Référence BL", "Delivery Ref."),
                ("Qté Expédiée", "Shipped Qty"),
                (
                    "Aucune expédition pour les critères choisis.",
                    "No expeditions for the chosen criteria.",
                ),
            ],
        )

    def test_delivery_note_labels_are_french(self):
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": warehouse.out_type_id.id,
                "partner_id": self.owner.id,
                "origin": "CMD-TITRE",
                "location_id": warehouse.lot_stock_id.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
            }
        )
        html = self._render_fr(
            "wms_reports.action_report_wms_delivery_note", picking.ids
        )
        self._assert_french(
            html,
            [
                ("Bon de livraison", "Delivery note"),
                ("Origine", "Source"),
                ("Client (Propriétaire)", "Client (Owner)"),
                ("Aucun mouvement de stock.", "No stock movements."),
                ("Signature Expéditeur", "Sender Signature"),
                ("Signature Destinataire", "Recipient Signature"),
            ],
        )

    def test_every_translated_term_has_its_french_value(self):
        # Branches a render does not reach (lines, photo column) included.
        for xmlid, pairs in TERMS.items():
            with self.subTest(view=xmlid):
                arch = self.env.ref(xmlid).with_context(lang="fr_FR").arch_db
                self._assert_french(arch, pairs)

    def test_stock_by_client_title_stays_english_in_english(self):
        view = self.env.ref("wms_reports.report_wms_stock_by_client")
        self.assertIn(
            "<h2>Stock by client</h2>", view.with_context(lang="en_US").arch_db
        )
