# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
import importlib.util
import pathlib

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestDeliveryNoteName(TransactionCase):
    """Recette client C.7 du 06/11/2026 : le menu Imprimer d'un transfert offrait
    deux entrées « Bon de livraison », le bon natif d'Odoo et le nôtre, sans
    rien pour les distinguer. Le nôtre prend un nom propre ; le natif reste."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["stock", "wms_reports"], ["fr_FR"]
        )

    def _picking_report_names(self):
        reports = (
            self.env["ir.actions.report"]
            .with_context(lang="fr_FR")
            .search(
                [
                    ("binding_model_id", "=", self.env.ref("stock.model_stock_picking").id),
                    ("binding_type", "=", "report"),
                ]
            )
        )
        return {report: report.name for report in reports}

    def test_wms_delivery_note_has_its_own_french_name(self):
        ours = self.env.ref("wms_reports.action_report_wms_delivery_note")
        names = self._picking_report_names()
        self.assertEqual(names[ours], "Bon de livraison entreposage")
        others = [name for report, name in names.items() if report != ours]
        self.assertNotIn("Bon de livraison entreposage", others)

    def _migrate(self):
        path = pathlib.Path(__file__).parents[1] / "migrations/20.0.2.3.0/post-migrate.py"
        spec = importlib.util.spec_from_file_location("wms_reports_pm_2_3", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # La migration lit la table en SQL : ce que le test a écrit doit y être.
        self.env.flush_all()
        module.migrate(self.env.cr, "20.0.2.2.0")
        self.env.invalidate_all()

    def test_installed_base_old_french_name_is_renamed(self):
        """Base installée : la mise à jour laisse l'ancien français, la
        migration pose le nouveau nom, l'anglais n'est pas touché."""
        ours = self.env.ref("wms_reports.action_report_wms_delivery_note")
        ours.with_context(lang="fr_FR").name = "Bon de livraison"
        self._migrate()
        self.assertEqual(ours.with_context(lang="fr_FR").name, "Bon de livraison entreposage")
        self.assertEqual(ours.with_context(lang="en_US").name, "Warehousing Delivery Note")

    def test_retouched_french_name_is_kept(self):
        ours = self.env.ref("wms_reports.action_report_wms_delivery_note")
        ours.with_context(lang="fr_FR").name = "BL entrepôt client"
        self._migrate()
        self.assertEqual(ours.with_context(lang="fr_FR").name, "BL entrepôt client")

    def test_standard_delivery_slip_stays_offered(self):
        native = self.env.ref("stock.action_report_delivery")
        names = self._picking_report_names()
        self.assertIn(native, names)
        self.assertEqual(names[native], "Bon de livraison")
