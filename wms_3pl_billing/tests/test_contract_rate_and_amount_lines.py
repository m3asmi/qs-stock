# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Un contrat qui facture la couverture du risque a un taux positif, et une
ligne dont la quantité est un montant se facture contre un prix de 1.

Sans la première règle, un mois à taux nul ne facture aucune couverture et le
taux posé ensuite facture ce mois en retard, au nouveau taux. Sans la seconde,
une ligne de couverture à prix nul facture 0,00 et marque ses palettes comme
facturées."""

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import common, tagged

from .test_wms_3pl_billing import _wms_category_vals

COVERAGE_QTY_TYPES = ("wms_insurance", "wms_overrun_insurance")
AMOUNT_QTY_TYPES = ("wms_insurance", "wms_overrun_insurance", "wms_forfait")


def write_legacy_price(lines, price_unit):
    """Donne à ``lines`` un prix enregistré avant la règle du prix 1, que
    seule la base peut encore porter : la facturation doit le lire comme avant."""
    lines.env.flush_all()
    lines.env.cr.execute(
        "UPDATE contract_line SET specific_price = %s WHERE id IN %s",
        [price_unit, tuple(lines.ids)],
    )
    lines.invalidate_recordset(["specific_price", "price_unit"])


@tagged("post_install", "-at_install")
class TestWmsContractRateAndAmountLines(common.TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env["product.product"].create(
            {
                "name": "3PL Service",
                "type": "service",
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(cls.env),
            }
        )
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")

    def _contract(self, rate=0.5):
        # Un client par contrat : un client n'a qu'un contrat de facturation actif.
        partner = self.env["res.partner"].create({"name": "Rate Client"})
        return self.env["contract.contract"].create(
            {
                "name": "Rate Contract",
                "partner_id": partner.id,
                "wms_risk_coverage_rate": rate,
            }
        )

    def _line(self, contract, qty_type, **vals):
        return self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": f"Line {qty_type}",
                "qty_type": qty_type,
                "quantity": 1.0,
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                **vals,
            }
        )

    # ── Taux de couverture du contrat (probe P4) ──────────────────────────

    def test_zero_rate_refused_on_a_contract_with_a_coverage_line(self):
        for qty_type in COVERAGE_QTY_TYPES:
            with self.subTest(qty_type=qty_type):
                contract = self._contract()
                self._line(contract, qty_type)
                with self.assertRaises(ValidationError):
                    contract.wms_risk_coverage_rate = 0.0

    def test_coverage_line_refused_on_a_zero_rate_contract(self):
        for qty_type in COVERAGE_QTY_TYPES:
            with self.subTest(qty_type=qty_type):
                contract = self._contract(rate=0.0)
                with self.assertRaises(ValidationError):
                    self._line(contract, qty_type)

    def test_retyped_or_restored_coverage_line_refused_on_a_zero_rate_contract(self):
        contract = self._contract(rate=0.0)
        handling = self._line(contract, "wms_handling")
        with self.assertRaises(ValidationError):
            handling.qty_type = "wms_insurance"
        cancelled = self._line(contract, "wms_insurance", is_canceled=True)
        with self.assertRaises(ValidationError):
            cancelled.is_canceled = False

    def test_zero_rate_allowed_without_an_active_coverage_line(self):
        contract = self._contract()
        self._line(contract, "wms_storage", price_unit=260.0)
        coverage = self._line(contract, "wms_insurance")
        coverage.is_canceled = True
        contract.wms_risk_coverage_rate = 0.0
        self.assertEqual(contract.wms_risk_coverage_rate, 0.0)

    def test_approval_refused_on_a_zero_rate_contract_with_a_coverage_line(self):
        """Un contrat enregistré avant la règle est arrêté à son approbation."""
        contract = self._contract()
        self._line(contract, "wms_insurance")
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE contract_contract SET wms_risk_coverage_rate = 0 WHERE id = %s",
            [contract.id],
        )
        contract.invalidate_recordset(["wms_risk_coverage_rate"])
        with self.assertRaises(ValidationError):
            contract.action_wms_validate()

    # ── Prix des lignes dont la quantité est un montant (probe P13) ───────

    def test_amount_line_price_other_than_one_refused(self):
        for qty_type in AMOUNT_QTY_TYPES:
            # 0,996 et 1,004 : arrondis au centime ils valent 1, facturés ils
            # changent le montant.
            for price in (0.0, 2.0, 0.996, 1.004):
                with self.subTest(qty_type=qty_type, price=price):
                    with self.assertRaises(ValidationError):
                        self._line(self._contract(), qty_type, price_unit=price)
                    line = self._line(self._contract(), qty_type)
                    with self.assertRaises(ValidationError):
                        line.price_unit = price

    def test_amount_line_pricelist_price_refused(self):
        """Un prix tiré d'une liste de prix suit la liste, pas le montant :
        refusé même quand il vaut 1 aujourd'hui."""
        self.product.list_price = 1.0
        contract = self._contract()
        contract.pricelist_id = self.env["product.pricelist"].create(
            {"name": "Rate Pricelist"}
        )
        with self.assertRaises(ValidationError):
            self._line(contract, "wms_insurance", automatic_price=True)

    def test_legacy_amount_line_stopped_at_its_next_edit_or_approval(self):
        """Relecture : une ligne enregistrée avant la règle avec un autre prix
        est arrêtée à sa prochaine modification et à l'approbation du contrat ;
        la facturation, qui n'avance que ses dates, ne l'est pas."""
        contract = self._contract()
        line = self._line(contract, "wms_insurance")
        write_legacy_price(line, 0.0)
        with self.assertRaises(ValidationError):
            line.name = "Couverture renommée"
        with self.assertRaises(ValidationError):
            contract.action_wms_validate()
        line.write({"last_date_invoiced": fields.Date.today()})
        self.assertEqual(line.price_unit, 0.0)

    def test_other_and_cancelled_lines_keep_their_price(self):
        contract = self._contract()
        storage = self._line(contract, "wms_storage", price_unit=260.0)
        cancelled = self._line(contract, "wms_insurance", is_canceled=True)
        cancelled.price_unit = 0.0
        self.assertEqual((storage.price_unit, cancelled.price_unit), (260.0, 0.0))
