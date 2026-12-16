# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).

from pathlib import Path

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged("post_install", "-at_install")
class TestSecurityProfiles(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({"name": "TASK-064 Owner"})
        cls.contract = cls.env["contract.contract"].create(
            {"name": "TASK-064 Contract", "partner_id": cls.partner.id}
        )
        cls.tariff = cls.env["wms.tariff.config"].sudo().create(
            {
                "contract_id": cls.contract.id,
                "tariff_model": "storage",
                "rate_storage": 260.0,
                "validation_state": "draft",
            }
        )
        cls.users = {
            profile: new_test_user(
                cls.env,
                login=f"task064_{profile}",
                groups=f"base.group_user,wms_security.group_{profile}",
            )
            for profile in (
                "cariste",
                "responsable_logistique",
                "commercial",
                "finance",
            )
        }
        # Direction générale : une combinaison de niveaux, plus un groupe.
        cls.users["direction_generale"] = new_test_user(
            cls.env,
            login="task064_direction_generale",
            groups="base.group_user,wms_security.group_responsable_logistique,"
            "wms_3pl_billing.group_dg,account.group_account_manager",
        )
        cls.portal = new_test_user(
            cls.env,
            login="task064_portal",
            groups="wms_security.group_client_portail",
        )

    def test_tariff_read_menu_and_non_access_profiles(self):
        reader = self.users["responsable_logistique"]
        self.assertEqual(
            self.tariff.with_user(reader).read(["rate_storage"])[0]["rate_storage"],
            260.0,
        )
        menu = self.env.ref("wms_3pl_billing.menu_wms_tariff_config")
        self.assertIn(menu.id, self.env(user=reader)["ir.ui.menu"]._visible_menu_ids())
        with self.assertRaises(AccessError):
            self.tariff.with_user(reader).write({"rate_storage": 261.0})

        for user in (self.users["cariste"], self.portal):
            with self.assertRaises(AccessError):
                self.tariff.with_user(user).read(["rate_storage"])

    def test_commercial_proposes_but_cannot_validate(self):
        commercial = self.users["commercial"]
        proposed = self.env(user=commercial)["wms.tariff.config"].create(
            {
                "contract_id": self.contract.id,
                "tariff_model": "handling",
                "rate_handling_in": 20.0,
            }
        )
        proposed.write({"rate_handling_in": 21.0})
        self.assertEqual(proposed.validation_state, "draft")
        with self.assertRaises(AccessError):
            proposed.action_validate()

    def test_validated_tariff_is_immutable_and_changes_through_a_new_version(self):
        finance = self.users["finance"]
        tariff = self.tariff.with_user(finance)
        tariff.action_validate()
        self.assertEqual(tariff.validation_state, "validated")
        # Personne ne modifie une version validée, pas même son validateur
        # ni le superutilisateur.
        with self.assertRaises(ValidationError):
            tariff.write({"rate_storage": 265.0})
        with self.assertRaises(ValidationError):
            self.tariff.write({"rate_storage": 265.0})
        with self.assertRaises(AccessError):
            self.tariff.with_user(self.users["commercial"]).write(
                {"rate_storage": 270.0}
            )
        self.assertEqual(self.tariff.rate_storage, 260.0)

        commercial = self.users["commercial"]
        action = self.tariff.with_user(commercial).action_new_version()
        version = self.env(user=commercial)["wms.tariff.config"].browse(action["res_id"])
        self.assertEqual(version.validation_state, "draft")
        self.assertEqual(version.contract_id, self.contract)
        self.assertEqual(version.rate_storage, 260.0)
        self.assertFalse(version.effective_month)
        version.write({"rate_storage": 270.0})
        self.assertEqual(self.tariff.rate_storage, 260.0)

    def test_validation_state_cannot_be_forged_or_demoted(self):
        commercial = self.users["commercial"]
        with self.assertRaises(AccessError):
            self.tariff.with_user(commercial).with_context(
                wms_tariff_validation=True
            ).write({"validation_state": "validated"})

        finance_tariff = self.tariff.with_user(self.users["finance"])
        finance_tariff.action_validate()
        with self.assertRaises(AccessError):
            finance_tariff.with_context(wms_tariff_validation=True).write(
                {"validation_state": "draft"}
            )

    def test_profile_extensions_survive_catalogue_updates(self):
        self.assertTrue(
            self.users["finance"].has_group("wms_3pl_billing.group_resp_admin")
        )
        self.assertTrue(
            self.users["direction_generale"].has_group("wms_3pl_billing.group_dg")
        )
        catalogue = (
            Path(__file__).resolve().parents[2]
            / "wms_security"
            / "security"
            / "wms_profile_groups.xml"
        ).read_text(encoding="utf-8")
        self.assertNotIn("(6, 0", catalogue)

    def test_flow051_invoice_profile_success_and_unauthorized_error(self):
        # A line, so that the DG confirmation can post the invoice.
        move = self.env["account.move"].sudo().create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "TASK-064 service",
                            "quantity": 1.0,
                            "price_unit": 100.0,
                        }
                    )
                ],
            }
        )
        with self.assertRaises(UserError):
            move.with_user(self.users["commercial"]).action_wms_invoice_validate()
        with self.assertRaises(UserError):
            move.sudo().write({"x_wms_validation_state": "invoiced"})
        self.assertEqual(move.x_wms_validation_state, "draft")
        move.with_user(self.users["finance"]).action_wms_invoice_validate()
        self.assertEqual(move.x_wms_validation_state, "validated")
        with self.assertRaises(UserError):
            move.with_user(self.users["finance"]).action_wms_invoice_confirm()
        move.with_user(self.users["direction_generale"]).action_wms_invoice_confirm()
        self.assertEqual(move.x_wms_validation_state, "invoiced")
        self.assertEqual(move.state, "posted")

    def test_only_finance_and_dg_reach_real_invoice_validation_boundary(self):
        for profile, allowed in {
            "cariste": False,
            "responsable_logistique": False,
            "commercial": False,
            "finance": True,
            "direction_generale": True,
        }.items():
            move = self.env["account.move"].sudo().create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.partner.id,
                }
            )
            if allowed:
                move.with_user(self.users[profile]).action_wms_invoice_validate()
                self.assertEqual(move.x_wms_validation_state, "validated")
            else:
                with self.assertRaises(UserError):
                    move.with_user(self.users[profile]).action_wms_invoice_validate()

    # ------------------------------------------------------------------
    # Logique Odoo (2026-10-03) : Direction est le dernier niveau de
    # Facturation, et la facturation lit le stock sans l'exécuter.
    # ------------------------------------------------------------------
    def test_direction_is_the_last_billing_level(self):
        dg = self.env.ref("wms_3pl_billing.group_dg")
        finance = self.env.ref("wms_security.group_finance")
        self.assertEqual(dg.privilege_id, self.env.ref("wms_security.privilege_facturation"))
        self.assertIn(finance, dg.all_implied_ids)
        self.assertFalse(finance.all_implied_ids - dg.all_implied_ids)
        self.assertEqual(len(dg.all_implied_ids & dg.privilege_id.group_ids), 4)
        self.assertFalse(self.env.ref("wms_3pl_billing.group_resp_admin").privilege_id)

    def test_direction_generale_can_do_the_logistics_managers_work(self):
        dg = self.users["direction_generale"]
        for xmlid in (
            "stock.group_stock_manager",
            "wms_security.group_coordinateur_logistique",
            "wms_security.group_derogation_authorize",
            "account.group_account_manager",
        ):
            self.assertTrue(dg.has_group(xmlid), xmlid)

    def test_finance_reads_stock_without_writing(self):
        finance = self.users["finance"]
        self.assertFalse(finance.has_group("stock.group_stock_user"))
        for model in ("wms.stock.snapshot",):
            Model = self.env[model].with_user(finance)
            self.assertTrue(Model.has_access("read"), model)
            self.assertFalse(Model.has_access("write"), model)
            Model.search([], limit=1)

    def test_finance_may_regenerate_a_monthly_snapshot(self):
        Snapshot = self.env["wms.stock.snapshot"]
        self.assertTrue(
            Snapshot.with_user(self.users["finance"])._wms_may_regenerate_monthly_snapshot()
        )
        self.assertFalse(
            Snapshot.with_user(self.users["commercial"])._wms_may_regenerate_monthly_snapshot()
        )
        # Sans relevé à cette date, la reprise ne détruit rien et ne lève pas :
        # c'est l'habilitation qui est éprouvée ici.
        Snapshot.with_user(self.users["finance"]).action_wms_regenerate_monthly_snapshot(
            "2026-01-31"
        )
        with self.assertRaises(AccessError) as refusal:
            Snapshot.with_user(self.users["commercial"]).action_wms_regenerate_monthly_snapshot(
                "2026-01-31"
            )
        # Le refus nomme aussi la facturation, qui a ce droit (lead, 02/11).
        self.assertIn("gestionnaire de stock", str(refusal.exception))
        self.assertIn("administrateur de facturation", str(refusal.exception))
        action = self.env.ref("wms_stock_snapshot.action_wms_snapshot_regenerate_server")
        self.assertIn(self.env.ref("wms_3pl_billing.group_resp_admin"), action.group_ids)

    def test_snapshot_regeneration_stays_in_the_users_companies(self):
        """La reprise tourne élevée : la société demandée doit être contrôlée avant."""
        other = self.env["res.company"].create({"name": "Société hors périmètre"})
        finance = self.users["finance"]
        self.assertNotIn(other, finance.company_ids)
        with self.assertRaises(AccessError):
            self.env["wms.stock.snapshot"].with_user(finance).with_context(
                allowed_company_ids=[other.id]
            ).action_wms_regenerate_monthly_snapshot("2026-01-31")

    def test_finance_reads_receptions(self):
        """Lecture des transferts et mouvements : droit natif d'Odoo.

        Le module de valorisation des stocks donne aussi au groupe Facturation
        la création et la modification des transferts et mouvements, comme à
        tout comptable Odoo : ce module ne le modifie pas (écart n°3 de la matrice).
        Vérifié ici, après installation complète : à l'installation de
        wms_security, ce module n'est pas encore chargé.
        """
        finance = self.users["finance"]
        for model in ("stock.picking", "stock.move", "stock.move.line"):
            self.assertTrue(self.env[model].with_user(finance).has_access("read"), model)
        for model in ("stock.picking", "stock.move"):
            self.assertFalse(self.env[model].with_user(finance).has_access("unlink"), model)
