# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Les refus que le guide client promet à chaque profil (fiche D.9).

Ne sont repris ici que les refus qu'aucun autre test n'éprouve ; les autres
le sont déjà :
- opérateur, appliquer un écart d'inventaire :
  wms_security/tests/test_inventory_apply_rights.py:55 ;
- opérateur, autoriser une dérogation :
  wms_zone_constraint/tests/test_zone_derogation.py:179 ;
- opérateur, lire un tarif, et responsable logistique, modifier un tarif :
  test_security_profiles.py:55 ;
- opérateur et responsable logistique, valider une facture :
  test_security_profiles.py:170 ;
- supprimer une réception qui porte des palettes sans être responsable de
  stock : wms_reception_valuation/tests/test_reception_link_guard.py:199 ;
- finance, demander ou autoriser une dérogation :
  wms_zone_constraint/tests/test_zone_derogation.py:220 ;
- finance, écrire le stock : test_security_profiles.py:214 ;
- client portail, données d'un autre client et écriture :
  wms_portal/tests/test_portal_orm_isolation.py:91,
  wms_portal/tests/test_portal_lot_product_isolation.py:64 et 78.
La direction n'a « aucune restriction dans son périmètre » : seul le menu
Paramètres, réservé à l'administrateur, lui reste fermé.
"""

from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user

SETTINGS = "base.menu_administration"
INVOICING = "account.menu_finance"
CUSTOMER_INVOICES = "account.menu_action_move_out_invoice_type"
TARIFFS = "wms_3pl_billing.menu_wms_tariff_config"
INVENTORY = "stock.menu_stock_root"
INVENTORY_REPORTING = "stock.menu_warehouse_report"


@tagged("post_install", "-at_install")
class TestProfileRefusals(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({"name": "D.9 Client"})
        cls.contract = cls.env["contract.contract"].create(
            {"name": "D.9 Contrat", "partner_id": cls.partner.id}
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
                login=f"d9_{profile}",
                groups=f"base.group_user,wms_security.group_{profile}",
            )
            for profile in ("cariste", "responsable_logistique", "finance")
        }
        # La direction est une combinaison de niveaux, comme au guide.
        cls.users["direction"] = new_test_user(
            cls.env,
            login="d9_direction",
            groups="base.group_user,wms_security.group_responsable_logistique,"
            "wms_3pl_billing.group_dg,account.group_account_manager",
        )

    def _visible(self, profile):
        return self.env["ir.ui.menu"].with_user(self.users[profile])._visible_menu_ids()

    def _assert_hidden(self, profile, *xmlids):
        visible = self._visible(profile)
        for xmlid in xmlids:
            self.assertNotIn(self.env.ref(xmlid).id, visible, f"{profile}: {xmlid}")

    def test_no_business_profile_sees_the_settings_menu(self):
        for profile in self.users:
            self._assert_hidden(profile, SETTINGS)

    def test_operator_sees_no_invoicing_tariffs_or_reporting(self):
        self.assertIn(self.env.ref(INVENTORY).id, self._visible("cariste"))
        self._assert_hidden("cariste", INVOICING, TARIFFS, INVENTORY_REPORTING)

    def test_logistics_manager_sees_tariffs_but_no_invoice(self):
        visible = self._visible("responsable_logistique")
        self.assertIn(self.env.ref(TARIFFS).id, visible)
        self._assert_hidden("responsable_logistique", CUSTOMER_INVOICES)

    def test_logistics_manager_cannot_propose_a_tariff(self):
        Tariff = self.env["wms.tariff.config"].with_user(self.users["responsable_logistique"])
        with self.assertRaisesRegex(AccessError, "Only tariff proposers may create"):
            Tariff.create(
                {
                    "contract_id": self.contract.id,
                    "tariff_model": "handling",
                    "rate_handling_in": 20.0,
                }
            )

    def test_logistics_manager_cannot_validate_a_tariff(self):
        tariff = self.tariff.with_user(self.users["responsable_logistique"])
        with self.assertRaisesRegex(AccessError, "Only tariff validators may validate"):
            tariff.action_validate()
        self.assertEqual(self.tariff.validation_state, "draft")

    def test_only_tariff_proposers_see_the_propose_services_button(self):
        """Guide D.4 : « Proposer les prestations », sur la fiche palette,
        s'offre au profil qui propose les tarifs (la finance), ni au
        responsable logistique ni à l'opérateur."""
        form = self.env.ref("wms_pallet.wms_pallet_view_form")
        button = "action_wms_propose_service_events"

        def arch(profile):
            Pallet = self.env["wms.pallet"].with_user(self.users[profile])
            return Pallet.get_view(form.id, "form")["arch"]

        self.assertIn(button, arch("finance"))
        self.assertNotIn(button, arch("responsable_logistique"))
        self.assertNotIn(button, arch("cariste"))

    def test_finance_does_not_see_the_inventory_app(self):
        self.assertIn(self.env.ref(INVOICING).id, self._visible("finance"))
        self._assert_hidden("finance", INVENTORY)
