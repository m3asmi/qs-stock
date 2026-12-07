# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""TASK-086 — FLOW-096 : cloisonnement par propriétaire tient sur les
nouvelles vues, testé en tant qu'utilisateur portail (UAT-22, INV-137).

Ownership on wms.pallet is the correct field (owner_id) — not
stock.quant.owner_id / stock.move.line.owner_id, which this repo never
populates. The record rule under test (rule_wms_pallet_portal_owner) is
new to wms_dashboard; wms_portal's own rule (on stock.quant) is untouched
(Regression 1) and not exercised here.

Per Resolved Decisions: "Le cloisonnement est testé en tant qu'utilisateur
portail" — every assertion below runs `.with_user(portal_user)`, never as
the test's default admin environment.
"""
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase

from .common import wms_category_vals, wms_product_category_vals


class TestDashboardPortalIsolation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env

        cls.owner_alpha = env["res.partner"].create({"name": "Portal Alpha DB"})
        cls.owner_gamma = env["res.partner"].create({"name": "Portal Gamma DB"})

        portal_group = env.ref("wms_security.group_client_portail")
        cls.user_alpha = env["res.users"].create(
            {
                "name": "Portal User Alpha DB",
                "login": "portal_alpha_dashboard",
                "email": "portal_alpha_dashboard@example.com",
                "partner_id": cls.owner_alpha.id,
                "group_ids": [(6, 0, [portal_group.id])],
            }
        )

        category = env["wms.zone.category"].create(
            wms_category_vals(env, "Chambre Portal DB", "TEST_DB_PORTAL")
        )
        cls.product = env["product.product"].create(
            {
                "name": "Article Portal DB",
                "is_storable": True,
                **wms_product_category_vals(env, category),
            }
        )
        cls.dimension = env.ref("wms_pallet.pallet_dimension_euro")

        # Same article for both owners — the leak scenario the task names
        # explicitly: identical goods, different owner, must not blend.
        cls.pallet_alpha = env["wms.pallet"].create(
            {
                "owner_id": cls.owner_alpha.id,
                "product_id": cls.product.id,
                "carton_qty": 40,
                "dimension_id": cls.dimension.id,
            }
        )
        cls.pallet_gamma = env["wms.pallet"].create(
            {
                "owner_id": cls.owner_gamma.id,
                "product_id": cls.product.id,
                "carton_qty": 999,
                "dimension_id": cls.dimension.id,
            }
        )

    def test_portal_alpha_search_excludes_gamma_lines(self):
        found = self.env["wms.pallet"].with_user(self.user_alpha).search([])
        self.assertIn(self.pallet_alpha.id, found.ids)
        self.assertNotIn(
            self.pallet_gamma.id, found.ids,
            "Portal Alpha must not see owner Gamma's pallet",
        )

    def test_portal_alpha_cannot_browse_gamma_pallet_by_id(self):
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].with_user(self.user_alpha).browse(
                self.pallet_gamma.id
            ).read(["carton_qty"])

    def test_portal_alpha_aggregate_excludes_gamma_even_without_a_visible_line(self):
        """The subtlest leak (Test Requirements, Cas limites) : a total that
        blends Gamma's quantity into Alpha's aggregate without ever showing
        a Gamma line."""
        groups = (
            self.env["wms.pallet"]
            .with_user(self.user_alpha)
            ._read_group([], ["owner_id"], ["carton_qty:sum"])
        )
        total = sum(carton_sum for _owner, carton_sum in groups)
        self.assertEqual(
            total, 40,
            "Portal Alpha's aggregate must equal only her own carton_qty (40), "
            "never Alpha (40) + Gamma (999)",
        )
        owner_ids_in_groups = {owner.id for owner, _sum in groups if owner}
        self.assertNotIn(self.owner_gamma.id, owner_ids_in_groups)

    def test_internal_user_is_not_restricted_by_the_portal_rule(self):
        found = self.env["wms.pallet"].search([])
        ids = found.ids
        self.assertIn(self.pallet_alpha.id, ids)
        self.assertIn(self.pallet_gamma.id, ids)

    def _alpha_values(self, report_name, owner_ids):
        """Les valeurs que l'édition prépare pour l'utilisateur portail Alpha :
        un refus d'accès remonte, il n'est pas pris pour un résultat vide."""
        return self.env[report_name].with_user(self.user_alpha)._get_report_values(
            None, data={"owner_ids": owner_ids}
        )

    def _owners_of(self, values):
        """Les clients que les lignes de l'édition nomment."""
        partners = self.env["res.partner"]
        if "line_owners" in values:
            return partners.union(*values["line_owners"].values())
        docs = values["docs"]
        if isinstance(docs, list):  # situation des palettes : une ligne par lot
            return partners.union(*(row["pallet"].owner_id for row in docs))
        return docs.owner_id

    _CLIENT_CHOICES = (
        lambda self: [self.owner_gamma.id],
        lambda self: [],
        lambda self: [self.owner_alpha.id, self.owner_gamma.id],
    )

    def test_portal_refused_reports_stay_refused(self):
        """Mois, péremption, mouvements, expéditions : le portail n'a aucun
        droit de lecture sur les lignes (lots, mouvements) ; le refus est une
        protection attendue, il ne doit pas devenir un résultat vide."""
        for report_name in (
            "report.wms_dashboard.report_wms_dashboard_month_end",
            "report.wms_dashboard.report_wms_dashboard_expiry_alert",
            "report.wms_dashboard.report_wms_dashboard_movement",
            "report.wms_reports.report_wms_expedition_by_client",
        ):
            for choice in self._CLIENT_CHOICES:
                owner_ids = choice(self)
                with self.subTest(report=report_name, owner_ids=owner_ids):
                    with self.assertRaises(AccessError):
                        self._alpha_values(report_name, owner_ids)

    def test_portal_pallet_situation_never_returns_another_clients_data(self):
        report_name = "report.wms_dashboard.report_wms_dashboard_pallet_situation"
        # Demander Gamma, seul ou avec Alpha : refusé (le portail ne lit pas le
        # nom d'un autre client) ; tous les clients : les seuls lots d'Alpha.
        for owner_ids in ([self.owner_gamma.id], [self.owner_alpha.id, self.owner_gamma.id]):
            with self.subTest(owner_ids=owner_ids):
                with self.assertRaises(AccessError):
                    self._alpha_values(report_name, owner_ids)
        for owner_ids in ([], [self.owner_alpha.id]):
            with self.subTest(owner_ids=owner_ids):
                values = self._alpha_values(report_name, owner_ids)
                self.assertNotIn(self.owner_gamma.name, values["owner_label"])
                owners = self._owners_of(values)
                self.assertNotIn(self.owner_gamma, owners)
                self.assertEqual(owners, self.owner_alpha)

    def test_portal_alpha_gets_her_own_pallet_without_choosing_a_client(self):
        values = self._alpha_values(
            "report.wms_dashboard.report_wms_dashboard_pallet_situation", []
        )
        self.assertEqual(
            self.env["wms.pallet"].union(*(row["pallet"] for row in values["docs"])),
            self.pallet_alpha,
        )

    def test_portal_user_has_no_write_access(self):
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].with_user(self.user_alpha).browse(
                self.pallet_alpha.id
            ).write({"carton_qty": 1})

    def test_portal_stock_by_client_never_returns_another_clients_data(self):
        """Le stock par client lit stock.quant : la règle portail de wms_portal
        le cloisonne ; sans elle, ce test n'a pas d'objet."""
        if not self.env["stock.quant"].with_user(self.user_alpha).has_access("read"):
            self.skipTest("wms_portal (règle portail sur stock.quant) non installé")
        location = self.env.ref("stock.stock_location_stock")
        quant_model = self.env["stock.quant"].sudo()
        quant_model._update_available_quantity(
            self.product, location, 5, owner_id=self.owner_alpha
        )
        quant_model._update_available_quantity(
            self.product, location, 7, owner_id=self.owner_gamma
        )
        report_name = "report.wms_reports.report_wms_stock_by_client"
        # Demander Gamma, seul ou avec Alpha : refusé (le portail ne lit pas le
        # nom d'un autre client) ; tous les clients : les seuls lots d'Alpha.
        for owner_ids in ([self.owner_gamma.id], [self.owner_alpha.id, self.owner_gamma.id]):
            with self.subTest(owner_ids=owner_ids):
                with self.assertRaises(AccessError):
                    self._alpha_values(report_name, owner_ids)
        for owner_ids in ([], [self.owner_alpha.id]):
            with self.subTest(owner_ids=owner_ids):
                values = self._alpha_values(report_name, owner_ids)
                self.assertNotIn(self.owner_gamma.name, values["owner_label"])
                owners = self._owners_of(values)
                self.assertNotIn(self.owner_gamma, owners)
                self.assertTrue(values["docs"], "Alpha must see her own quant")
                self.assertEqual(owners, self.owner_alpha)
