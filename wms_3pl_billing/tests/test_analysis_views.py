# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Les vues d'analyse de la facturation, lues comme le client web les charge."""
from datetime import date, datetime

from lxml import etree

from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user

from odoo.addons.wms_zone_constraint.tests.common import ActionAnalysis

from .common_invoice_generation import _wms_category_vals
from .common_received_pallets import create_received_pallets


@tagged("at_install", "-post_install")
class TestAnalysisViews(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.client = cls.env["res.partner"].create({"name": "Client analyse"})
        cls.contract = cls.env["contract.contract"].create(
            {"name": "Contrat analyse", "partner_id": cls.client.id}
        )
        cls.domain = [("contract_id", "=", cls.contract.id)]

    def test_rendered_services_never_add_two_units(self):
        """Chaque prestation a son unité : le pivot les sépare d'abord, le
        graphique reste en nombre de prestations."""
        commercial = new_test_user(
            self.env,
            login="analysis_commercial",
            groups="base.group_user,wms_security.group_commercial",
        )
        Catalog = self.env["wms.service.catalog"]
        film = Catalog.create(
            {"code": "ANA_FILM", "name": "Filmage analyse", "unit_label": "rouleau"}
        )
        handling = Catalog.create(
            {"code": "ANA_HOUR", "name": "Manutention analyse", "unit_label": "heure"}
        )
        Event = self.env["wms.service.event"].with_user(commercial)
        for catalog, day, quantity in (
            (film, 5, 2.0),
            (film, 20, 3.0),
            (handling, 20, 7.0),
        ):
            Event.create(
                {
                    "catalog_id": catalog.id,
                    "contract_id": self.contract.id,
                    "date": date(2026, 5, day),
                    "quantity": quantity,
                }
            )

        analysis = ActionAnalysis(
            self.env, "wms_3pl_billing.action_wms_service_event", commercial
        )

        self.assertEqual(analysis.modes, ["list", "form", "pivot", "graph"])
        self.assertEqual(analysis.measures("pivot"), {"quantity"})
        self.assertEqual(analysis.measures("graph"), set())
        self.assertEqual(
            analysis.arch("pivot").xpath("./field[@type='col']/@name"), ["catalog_id"]
        )
        columns = analysis.groups("pivot", self.domain)[2]
        self.assertEqual(
            {group["catalog_id"][0]: group["quantity:sum"] for group in columns},
            {film.id: 5.0, handling.id: 7.0},
        )
        bars = analysis.groups("graph", self.domain)[0]
        self.assertEqual(
            {group["catalog_id"][0]: group["__count"] for group in bars},
            {film.id: 2, handling.id: 1},
        )

    def test_billable_stock_is_counted_in_lines(self):
        """L'assiette n'a pas de champ numérique : l'analyse compte ses lignes."""
        administrator = new_test_user(
            self.env,
            login="analysis_billing_admin",
            groups="base.group_user,wms_3pl_billing.group_resp_admin",
        )
        product = self.env["product.product"].create(
            {
                "name": "Article analyse",
                "is_storable": True,
                **_wms_category_vals(self.env),
            }
        )
        first, second = create_received_pallets(
            self.env["wms.pallet"],
            [
                {
                    "owner_id": self.client.id,
                    "product_id": product.id,
                    "carton_qty": 1,
                    "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "reception_datetime": datetime(2026, 4, 20),
                    "company_id": self.env.company.id,
                }
                for _pallet in range(2)
            ],
        )
        # L'assiette est écrite par le serveur : personne d'autre n'en crée.
        Basis = self.env["wms.billing.stock.basis"].sudo()
        for pallet, start, end in (
            (first, date(2026, 5, 1), date(2026, 5, 31)),
            (second, date(2026, 5, 1), date(2026, 5, 31)),
            (first, date(2026, 6, 1), date(2026, 6, 30)),
        ):
            Basis.create(
                {
                    "company_id": self.env.company.id,
                    "owner_id": self.client.id,
                    "contract_id": self.contract.id,
                    "period_start": start,
                    "period_end": end,
                    "pallet_id": pallet.id,
                    "pallet_name": pallet.name,
                    "reason": "initial",
                    "reception_datetime": pallet.reception_datetime,
                }
            )

        analysis = ActionAnalysis(
            self.env, "wms_3pl_billing.action_wms_billing_stock_basis", administrator
        )

        self.assertEqual(analysis.modes, ["list", "pivot", "graph"])
        self.assertEqual(analysis.measures("pivot"), set())
        self.assertEqual(analysis.measures("graph"), set())
        _cells, _rows, columns, total = analysis.groups("pivot", self.domain)
        self.assertEqual(total[0]["__count"], 3)
        self.assertEqual([group["__count"] for group in columns], [2, 1])
        bars = analysis.groups("graph", self.domain)[0]
        self.assertEqual([group["__count"] for group in bars], [2, 1])

    def test_the_service_catalog_has_its_search_view(self):
        action = self.env.ref("wms_3pl_billing.action_wms_service_catalog")
        self.assertEqual(
            action.search_view_id,
            self.env.ref("wms_3pl_billing.view_wms_service_catalog_search"),
        )
        search = etree.fromstring(
            self.env["wms.service.catalog"].get_view(
                action.search_view_id.id, "search"
            )["arch"]
        )
        self.assertEqual(
            search.xpath("./field/@name"), ["name", "code", "unit_label"]
        )
        self.assertEqual(search.xpath("./filter/@name"), ["inactive"])
