# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le prix unitaire au kilo du listing (tâche client 69, point 1).

Choix de Rachid du 17 novembre 2026 : une colonne « Prix unitaire (kg) » au
listing. Poids et prix renseignés, la valeur déclarée se calcule (poids × prix)
et remplace celle du fichier ; sinon la valeur du fichier, ou saisie sur la
ligne, est gardée. Le prix passe à la palette créée à la confirmation, quand
la palette porte un prix au kilo (wms_3pl_billing).
"""

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form
from odoo.tests.common import tagged
from odoo.tools import float_round

from ..models.security import SERVER_GUARD, SERVER_GUARD_CONTEXT_KEY
from .common import ReceptionListingCase, make_xlsx

HEADER = [
    "client_ref", "product_ref", "quantity", "pallet_ref", "cartons/palette",
    "poids", "prix unitaire (kg)", "valeur declaree",
]
SPEC_ALIASES = (
    "prix unitaire", "prix unitaire (kg)", "pu/kg", "p.u./kg", "unit price",
    "price per kg",
)


@tagged("post_install", "-at_install")
class TestListingUnitPrice(ReceptionListingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.operator = cls.env["res.users"].create({
            "name": "Magasinier prix",
            "login": "listing_unit_price_operator",
            "group_ids": [(6, 0, [cls.env.ref("stock.group_stock_user").id])],
        })
        cls.op_env = cls.env(user=cls.operator)

    def _import_rows(self, rows):
        wizard = self.op_env["wms.reception.listing.import"].create({
            "owner_id": self.owner.id,
            "file": make_xlsx([HEADER] + rows),
            "filename": "listing.xlsx",
        })
        wizard.action_import()
        listing = wizard.listing_id
        self.assertEqual(listing.state, "analyzed")
        return listing

    def _stored_price(self, price):
        """Le prix tel que la ligne l'enregistre : 4 décimales avec
        wms_3pl_billing (« WMS Price per kg »), 2 sans lui."""
        digits = self.env["wms.reception.listing.line"]._fields[
            "unit_price_kg"
        ].get_digits(self.env)[1]
        return float_round(price, precision_digits=digits)

    def _line(self, listing, client_ref):
        line = listing.line_ids.filtered(lambda row: row.client_ref == client_ref)
        self.assertEqual(len(line), 1, client_ref)
        return line

    # I1 -----------------------------------------------------------------
    def test_every_unit_price_header_maps_to_the_column(self):
        wizard = self.op_env["wms.reception.listing.import"].new({})
        for alias in SPEC_ALIASES + ("Prix Unitaire (KG)", "PU/KG"):
            with self.subTest(alias=alias):
                self.assertEqual(wizard._build_column_map([alias]), {"unit_price_kg": 0})

    def test_an_invalid_or_negative_unit_price_quarantines_the_line(self):
        listing = self._import_rows([
            ["U-INV", "PA-001", 10, "PAL-INV", 10, 10, "abc", 5],
            ["U-NEG", "PA-001", 10, "PAL-NEG", 10, 10, -1, 5],
        ])
        invalid = self._line(listing, "U-INV")
        negative = self._line(listing, "U-NEG")
        self.assertEqual((invalid.state, negative.state), ("rejected", "rejected"))
        self.assertEqual(invalid.rejection_detail["key"], "invalid_numeric")
        self.assertEqual(negative.rejection_detail["key"], "negative_value")
        self.assertIn("unit_price_kg", negative.rejection_reason)
        # La quarantaine garde le prix du fichier, comme les autres colonnes.
        self.assertEqual(negative.unit_price_kg, -1.0)

    # I2 -----------------------------------------------------------------
    def test_weight_and_unit_price_compute_the_declared_value(self):
        listing = self._import_rows([
            ["U-1", "PA-001", 10, "PAL-U1", 10, 100, 2.5, 999],
            ["U-2", "PA-001", 10, "PAL-U2", 10, 100, "", 400],
            ["U-3", "PA-001", 10, "PAL-U3", 10, "", 3, 500],
            ["U-4", "PA-001", 10, "PAL-U4", 10, 80, 1.5, ""],
        ])
        self.assertEqual(listing.line_ids.mapped("state"), ["valid"] * 4)
        values = {
            line.client_ref: (line.weight, line.unit_price_kg, line.declared_value)
            for line in listing.line_ids
        }
        self.assertEqual(values["U-1"], (100.0, 2.5, 250.0))
        self.assertEqual(values["U-2"], (100.0, 0.0, 400.0))
        self.assertEqual(values["U-3"], (0.0, 3.0, 500.0))
        self.assertEqual(values["U-4"], (80.0, 1.5, 120.0))

    def test_a_typed_declared_value_is_kept_only_without_weight_and_price(self):
        listing = self._import_rows([
            ["U-1", "PA-001", 10, "PAL-U1", 10, 100, 2.5, ""],
            ["U-2", "PA-001", 10, "PAL-U2", 10, 100, "", ""],
        ])
        priced = self._line(listing, "U-1").with_user(self.operator)
        unpriced = self._line(listing, "U-2").with_user(self.operator)
        priced.write({"declared_value": 1.0})
        unpriced.write({"declared_value": 450.0})
        self.assertEqual(priced.declared_value, 250.0)
        self.assertEqual(unpriced.declared_value, 450.0)
        # Le prix d'une ligne valide ne change plus, comme son poids.
        with self.assertRaises(AccessError):
            priced.write({"unit_price_kg": 3.0})

    # I4 -----------------------------------------------------------------
    def test_requalified_line_computes_its_declared_value(self):
        listing = self._import_rows([
            ["U-NEG", "PA-001", 10, "PAL-NEG", 10, 10, -2, 7],
        ])
        line = self._line(listing, "U-NEG").with_user(self.operator)
        self.assertEqual(line.state, "rejected")
        line.write({"unit_price_kg": 4.0})
        self.assertEqual(line.declared_value, 40.0)
        listing.with_user(self.operator).action_requalify_rejected_lines()
        self.assertEqual(line.state, "valid")
        self.assertEqual(line.declared_value, 40.0)

    def test_requalification_refuses_a_negative_unit_price(self):
        listing = self._import_rows([
            ["U-NEG", "PA-001", 10, "PAL-NEG", 10, 10, -2, 7],
        ])
        line = self._line(listing, "U-NEG")
        listing.with_user(self.operator).action_requalify_rejected_lines()
        self.assertEqual(line.state, "rejected")
        self.assertEqual(line.rejection_detail["key"], "negative_value")

    def test_manual_entry_computes_the_declared_value(self):
        form = Form(self.op_env["wms.reception.listing"])
        form.owner_id = self.owner
        listing = form.save()
        action = listing.action_open_line_add_wizard()
        wizard = Form(listing.env[action["res_model"]].with_context(**action["context"]))
        wizard.client_ref = "M-1"
        wizard.product_ref = "PA-001"
        wizard.quantity = 10
        wizard.weight = 40.0
        wizard.unit_price_kg = 5.0
        wizard.declared_value = 1.0
        wizard.save().action_add()
        line = listing.line_ids
        self.assertEqual(line.state, "valid")
        self.assertEqual((line.unit_price_kg, line.declared_value), (5.0, 200.0))

    # I3 -----------------------------------------------------------------
    def test_the_unit_price_reaches_the_pallet(self):
        listing = self._import_rows([
            ["U-1", "PA-001", 10, "PAL-U1", 10, 100, 2.5, 999],
            ["U-2", "PA-001", 10, "PAL-U2", 10, 100, "", 400],
            # Deux prix sur une palette : pas de prix commun à lui donner.
            ["U-M1", "PA-001", 5, "PAL-M", 10, 10, 2, ""],
            ["U-M2", "PA-001", 5, "PAL-M", 10, 10, 3, ""],
        ])
        listing.with_user(self.operator).action_confirm()
        priced = self._line(listing, "U-1").pallet_id
        unpriced = self._line(listing, "U-2").pallet_id
        mixed = self._line(listing, "U-M1").pallet_id
        self.assertEqual(
            (priced.declared_value, unpriced.declared_value, mixed.declared_value),
            (250.0, 400.0, 50.0),
        )
        if "unit_price_kg" not in priced._fields:
            self.skipTest("wms_3pl_billing n'est pas installé : pas de prix au kilo")
        self.assertEqual((priced.unit_price_kg, priced.valuation_mode), (2.5, "weight"))
        self.assertEqual(unpriced.unit_price_kg, 0.0)
        self.assertEqual(mixed.unit_price_kg, 0.0)
        self.assertEqual(mixed.declared_value, 50.0)

    # I2 / I4 : la valeur du fichier revient quand le prix ou le poids part ---
    def test_clearing_the_price_restores_the_file_declared_value(self):
        listing = self._import_rows([
            ["U-R", "PA-404", 10, "PAL-R", 10, 10, 5, 500],
        ])
        line = self._line(listing, "U-R").with_user(self.operator)
        self.assertEqual(line.state, "rejected")
        self.assertEqual(line.declared_value, 50.0)
        line.write({"unit_price_kg": 0.0})
        self.assertEqual(line.declared_value, 500.0)
        line.write({"unit_price_kg": 5.0, "product_ref": "PA-001"})
        self.assertEqual(line.declared_value, 50.0)
        line.write({"weight": 0.0})
        self.assertEqual(line.declared_value, 500.0)
        listing.with_user(self.operator).action_requalify_rejected_lines()
        self.assertEqual(line.state, "valid")
        self.assertEqual(line.declared_value, 500.0)

    def test_a_value_typed_without_price_is_the_one_restored(self):
        listing = self._import_rows([
            ["U-T", "PA-404", 10, "PAL-T", 10, 10, "", 500],
        ])
        line = self._line(listing, "U-T").with_user(self.operator)
        line.write({"declared_value": 300.0})
        line.write({"unit_price_kg": 2.0})
        self.assertEqual(line.declared_value, 20.0)
        line.write({"unit_price_kg": 0.0})
        self.assertEqual(line.declared_value, 300.0)

    def test_the_line_form_restores_the_file_declared_value(self):
        listing = self._import_rows([
            ["U-F", "PA-404", 10, "PAL-F", 10, 10, 5, 500],
        ])
        line = self._line(listing, "U-F").with_user(self.operator)
        form = Form(line, view="wms_reception_listing.wms_reception_listing_line_view_form")
        form.unit_price_kg = 0.0
        self.assertEqual(form.declared_value, 500.0)
        form.save()
        self.assertEqual(line.declared_value, 500.0)

    def test_the_line_form_restores_a_value_priced_then_cleared_before_saving(self):
        """Une valeur enregistrée sans prix, remplacée par un prix saisi dans
        le formulaire, revient si le prix est effacé avant d'enregistrer."""
        listing = self._import_rows([
            ["U-FT", "PA-404", 10, "PAL-FT", 10, 10, "", 500],
        ])
        line = self._line(listing, "U-FT").with_user(self.operator)
        self.assertEqual((line.state, line.declared_value), ("rejected", 500.0))
        form = Form(line, view="wms_reception_listing.wms_reception_listing_line_view_form")
        form.unit_price_kg = 2.0
        self.assertEqual(form.declared_value, 20.0)
        form.unit_price_kg = 0.0
        self.assertEqual(form.declared_value, 500.0)
        form.save()
        self.assertEqual((line.unit_price_kg, line.declared_value), (0.0, 500.0))
        # Enregistré avec le prix, la valeur sans prix reste gardée.
        form = Form(line, view="wms_reception_listing.wms_reception_listing_line_view_form")
        form.unit_price_kg = 2.0
        form.save()
        self.assertEqual(line.declared_value, 20.0)
        form = Form(line, view="wms_reception_listing.wms_reception_listing_line_view_form")
        form.unit_price_kg = 0.0
        self.assertEqual(form.declared_value, 500.0)

    def test_the_line_form_keeps_the_value_of_a_line_without_entered_value(self):
        """Une ligne d'avant la mise à jour : corriger son poids dans le
        formulaire ne touche pas sa valeur déclarée."""
        listing = self._import_rows([
            ["U-FO", "PA-404", 10, "PAL-FO", 10, 10, "", 300],
        ])
        line = self._line(listing, "U-FO")
        self.env.cr.execute(
            "UPDATE wms_reception_listing_line SET declared_value_entered = NULL"
            " WHERE id = %s",
            (line.id,),
        )
        line.invalidate_recordset()
        line = line.with_user(self.operator)
        form = Form(line, view="wms_reception_listing.wms_reception_listing_line_view_form")
        form.weight = 20.0
        self.assertEqual(form.declared_value, 300.0)
        form.unit_price_kg = 2.0
        self.assertEqual(form.declared_value, 40.0)
        form.unit_price_kg = 0.0
        self.assertEqual(form.declared_value, 300.0)
        form.save()
        self.assertEqual(line.declared_value, 300.0)

    def test_a_line_without_entered_value_keeps_its_declared_value(self):
        """Une ligne d'avant la mise à jour n'a pas de valeur saisie gardée :
        corriger son poids ne touche pas sa valeur déclarée."""
        listing = self._import_rows([
            ["U-O", "PA-404", 10, "PAL-O", 10, 10, "", 300],
        ])
        line = self._line(listing, "U-O")
        self.env.cr.execute(
            "UPDATE wms_reception_listing_line SET declared_value_entered = NULL"
            " WHERE id = %s",
            (line.id,),
        )
        line.invalidate_recordset()
        line = line.with_user(self.operator)
        line.write({"weight": 20.0})
        self.assertEqual(line.declared_value, 300.0)
        # Le prix la remplace, puis parti, elle revient.
        line.write({"unit_price_kg": 2.0})
        self.assertEqual(line.declared_value, 40.0)
        line.write({"unit_price_kg": 0.0})
        self.assertEqual(line.declared_value, 300.0)

    def test_the_listing_price_keeps_the_pallet_price_precision(self):
        pallet_field = self.env["wms.pallet"]._fields.get("unit_price_kg")
        if pallet_field is None:
            self.skipTest("wms_3pl_billing n'est pas installé : pas de prix au kilo")
        for model in ("wms.reception.listing.line", "wms.reception.listing.line.add"):
            with self.subTest(model=model):
                field = self.env[model]._fields["unit_price_kg"]
                self.assertEqual(field.get_digits(self.env), pallet_field.get_digits(self.env))
                self.assertEqual(field.convert_to_cache(0.125, self.env[model]), 0.125)
        listing = self._import_rows([
            ["U-P", "PA-001", 10, "PAL-P", 10, 100, 0.125, ""],
        ])
        line = self._line(listing, "U-P")
        self.assertEqual((line.unit_price_kg, line.declared_value), (0.125, 12.5))

    def test_line_and_pallet_values_are_equal_once_rounded(self):
        """Le prix s'arrondit à sa précision avant le calcul, et la valeur à
        la devise de la société, comme la valeur déclarée de la palette."""
        listing = self._import_rows([
            ["U-A", "PA-001", 10, "PAL-A", 10, 1000, 0.12345, ""],
            ["U-B", "PA-001", 10, "PAL-B", 10, 3, 0.3333, ""],
            ["U-C", "PA-001", 10, "PAL-C", 10, 1, 0.125, ""],
        ])
        currency = listing.company_id.currency_id
        expected = {
            "U-A": currency.round(1000 * self._stored_price(0.12345)),
            "U-B": currency.round(3 * self._stored_price(0.3333)),
            "U-C": currency.round(self._stored_price(0.125)),
        }
        self.assertEqual(
            self._line(listing, "U-A").unit_price_kg, self._stored_price(0.12345)
        )
        for ref, value in expected.items():
            with self.subTest(ref=ref):
                self.assertEqual(self._line(listing, ref).declared_value, value)
        listing.with_user(self.operator).action_confirm()
        for ref in expected:
            with self.subTest(pallet=ref):
                line = self._line(listing, ref)
                self.assertEqual(line.pallet_id.declared_value, line.declared_value)

    def test_a_pallet_of_several_priced_lines_keeps_its_own_weight_value(self):
        """La palette reçoit la valeur que son mode « Poids » calcule : un
        recalcul ne la change pas. Ses lignes gardent chacune la leur."""
        listing = self._import_rows([
            ["U-G1", "PA-001", 5, "PAL-G", 10, 1, 0.125, ""],
            ["U-G2", "PA-001", 5, "PAL-G", 10, 1, 0.125, ""],
        ])
        currency = listing.company_id.currency_id
        price = self._stored_price(0.125)
        line_value = currency.round(price)
        self.assertEqual(listing.line_ids.mapped("declared_value"), [line_value] * 2)
        listing.with_user(self.operator).action_confirm()
        pallet = self._line(listing, "U-G1").pallet_id
        if "unit_price_kg" not in pallet._fields:
            # Sans prix au kilo, la palette reçoit la somme de ses lignes.
            self.assertEqual(pallet.declared_value, currency.round(2 * line_value))
            self.skipTest("wms_3pl_billing n'est pas installé : pas de prix au kilo")
        self.assertEqual(pallet.declared_value, currency.round(2 * price))
        pallet.write({"unit_price_kg": price})
        pallet.invalidate_recordset()
        self.assertEqual(pallet.declared_value, currency.round(2 * price))

    def test_a_huge_value_that_cannot_be_rounded_is_rejected(self):
        listing = self._import_rows([
            ["U-BIG", "PA-001", 10, "PAL-BIG", 10, 1e308, 1, ""],
            ["U-OK", "PA-001", 10, "PAL-OK", 10, 10, 2, ""],
        ])
        big = self._line(listing, "U-BIG")
        self.assertEqual(big.state, "rejected")
        self.assertEqual(big.rejection_detail["key"], "invalid_numeric")
        self.assertEqual(self._line(listing, "U-OK").state, "valid")
        with self.assertRaises(ValidationError):
            big.with_user(self.operator).write({"unit_price_kg": 1.0})

    def test_a_typed_value_is_compared_at_the_currency_precision(self):
        """Une devise à trois décimales : 0,123 saisi n'est pas 0,124 calculé."""
        currency = self.env.ref("base.TND")
        currency.active = True
        listing = self._import_rows([
            ["U-3D", "PA-404", 10, "PAL-3D", 10, 1, "", 7],
        ])
        self.env["res.company"].browse(listing.company_id.id).currency_id = currency
        line = self._line(listing, "U-3D").with_user(self.operator)
        line.write({"unit_price_kg": 0.1235})
        self.assertEqual(line.declared_value, currency.round(self._stored_price(0.1235)))
        line.write({"declared_value": 0.123})
        line.write({"unit_price_kg": 0.0})
        self.assertEqual(line.declared_value, 0.123)

    def test_a_rejected_line_price_is_rounded_before_the_value(self):
        listing = self._import_rows([
            ["U-W", "PA-404", 10, "PAL-W", 10, 1000, "", 7],
        ])
        line = self._line(listing, "U-W").with_user(self.operator)
        currency = line.company_id.currency_id
        expected = currency.round(1000 * self._stored_price(0.12345))
        form = Form(line, view="wms_reception_listing.wms_reception_listing_line_view_form")
        form.unit_price_kg = 0.12345
        self.assertEqual(form.declared_value, expected)
        line.write({"unit_price_kg": 0.12345})
        self.assertEqual(line.declared_value, expected)

    def test_an_overflowing_value_is_rejected(self):
        listing = self._import_rows([
            ["U-OV", "PA-001", 10, "PAL-OV", 10, 1e200, 1e200, ""],
            ["U-OK", "PA-001", 10, "PAL-OK", 10, 10, 2, ""],
        ])
        overflow = self._line(listing, "U-OV")
        self.assertEqual(overflow.state, "rejected")
        self.assertEqual(overflow.rejection_detail["key"], "invalid_numeric")
        self.assertEqual(self._line(listing, "U-OK").state, "valid")
        with self.assertRaises(ValidationError):
            overflow.with_user(self.operator).write({"unit_price_kg": 1e200})

    def test_a_price_too_large_to_round_is_rejected(self):
        """Un prix fini qui déborde dès son arrondi à sa précision (1e307)."""
        listing = self._import_rows([
            ["U-HP", "PA-001", 10, "PAL-HP", 10, 1, 1e307, ""],
            ["U-OK", "PA-001", 10, "PAL-OK", 10, 10, 2, ""],
        ])
        huge = self._line(listing, "U-HP")
        self.assertEqual(huge.state, "rejected")
        self.assertEqual(huge.rejection_detail["key"], "invalid_numeric")
        self.assertEqual(self._line(listing, "U-OK").state, "valid")
        with self.assertRaises(ValidationError):
            huge.with_user(self.operator).write({"unit_price_kg": 1e307})

    def test_the_pallet_value_follows_its_stored_weight(self):
        """La palette arrondit son poids en l'enregistrant : sa valeur est
        celle que son mode « Poids » en calcule, stable à un recalcul."""
        listing = self._import_rows([
            ["U-SW", "PA-001", 10, "PAL-SW", 10, 0.125, 100, ""],
        ])
        line = self._line(listing, "U-SW")
        currency = listing.company_id.currency_id
        self.assertEqual(line.declared_value, currency.round(0.125 * 100))
        listing.with_user(self.operator).action_confirm()
        pallet = line.pallet_id
        if "unit_price_kg" not in pallet._fields:
            self.assertEqual(pallet.declared_value, line.declared_value)
            self.skipTest("wms_3pl_billing n'est pas installé : pas de prix au kilo")
        weight_digits = pallet._fields["weight"].get_digits(self.env)[1]
        expected = currency.round(
            float_round(0.125, precision_digits=weight_digits) * self._stored_price(100)
        )
        self.assertEqual(pallet.weight, float_round(0.125, precision_digits=weight_digits))
        self.assertEqual(pallet.declared_value, expected)
        pallet.write({"unit_price_kg": pallet.unit_price_kg})
        pallet.invalidate_recordset()
        self.assertEqual(pallet.declared_value, expected)

    def test_a_huge_price_without_weight_is_quarantined(self):
        listing = self._import_rows([
            ["U-HZ", "PA-001", 10, "PAL-HZ", 10, 0, 1e307, ""],
            ["U-OK", "PA-001", 10, "PAL-OK", 10, 10, 2, ""],
        ])
        huge = self._line(listing, "U-HZ")
        self.assertEqual(huge.state, "rejected")
        self.assertEqual(huge.rejection_detail["key"], "invalid_numeric")
        self.assertEqual(self._line(listing, "U-OK").state, "valid")

    def test_a_priced_pallet_is_valued_by_weight_whatever_the_context(self):
        listing = self._import_rows([
            ["U-VM", "PA-001", 10, "PAL-VM", 10, 10, 2, ""],
        ])
        listing.with_user(self.operator).with_context(
            default_valuation_mode="declared_value"
        ).action_confirm()
        line = self._line(listing, "U-VM")
        pallet = line.pallet_id
        self.assertEqual(pallet.declared_value, line.declared_value)
        if "unit_price_kg" not in pallet._fields:
            self.skipTest("wms_3pl_billing n'est pas installé : pas de prix au kilo")
        self.assertEqual((pallet.valuation_mode, pallet.unit_price_kg), ("weight", 2.0))

    def test_an_unpriced_pallet_is_valued_by_its_declared_value_whatever_the_context(self):
        """Deux prix sur une palette : pas de prix commun, la palette garde la
        somme des valeurs de ses lignes, en mode « Valeur déclarée »."""
        listing = self._import_rows([
            ["U-D1", "PA-001", 5, "PAL-D", 10, 10, 2, ""],
            ["U-D2", "PA-001", 5, "PAL-D", 10, 10, 3, ""],
        ])
        listing.with_user(self.operator).with_context(
            default_valuation_mode="weight"
        ).action_confirm()
        lines = listing.line_ids
        pallet = lines.pallet_id
        self.assertEqual(len(pallet), 1)
        total = sum(lines.mapped("declared_value"))
        self.assertEqual(total, 50.0)
        self.assertEqual(pallet.declared_value, total)
        if "valuation_mode" not in pallet._fields:
            self.skipTest("wms_3pl_billing n'est pas installé : pas de mode de valorisation")
        self.assertEqual(pallet.valuation_mode, "declared_value")
        pallet.write({"weight": pallet.weight})
        pallet.invalidate_recordset()
        self.assertEqual(pallet.declared_value, total)

    def test_a_negative_file_value_blocks_requalification_even_when_priced(self):
        """Le fichier annonce -5 : la ligne reste en quarantaine tant que la
        valeur n'est pas corrigée, même si le prix en calcule une autre."""
        listing = self._import_rows([
            ["U-NV", "PA-001", 10, "PAL-NV", 10, 10, 2, -5],
        ])
        line = self._line(listing, "U-NV")
        self.assertEqual(line.state, "rejected")
        self.assertEqual(line.rejection_detail["key"], "negative_value")
        listing.with_user(self.operator).action_requalify_rejected_lines()
        self.assertEqual(line.state, "rejected")
        self.assertEqual(line.rejection_detail["key"], "negative_value")

    def test_a_line_moved_to_another_company_is_rounded_in_its_currency(self):
        """La valeur se calcule dans la devise de la société du listing : la
        ligne qui change de listing, donc de société, se recalcule."""
        tnd = self.env.ref("base.TND")
        usd = self.env.ref("base.USD")
        (tnd | usd).active = True
        listing = self._import_rows([
            ["U-MV", "PA-404", 10, "PAL-MV", 10, 1.5, 0.25, ""],
        ])
        company_a = self.env["res.company"].browse(listing.company_id.id)
        company_a.currency_id = tnd
        line = self.env["wms.reception.listing.line"].browse(self._line(listing, "U-MV").id)
        line.write({"unit_price_kg": 0.0})
        line.write({"unit_price_kg": 0.25})
        self.assertEqual(line.declared_value, 0.375)
        company_b = self.env["res.company"].create({"name": "Société USD", "currency_id": usd.id})
        target = self.env["wms.reception.listing"].with_context(
            allowed_company_ids=[company_b.id],
            **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD},
        ).create({"owner_id": self.owner.id, "company_id": company_b.id, "state": "analyzed"})
        line.with_context(allowed_company_ids=[company_a.id, company_b.id]).write(
            {"listing_id": target.id}
        )
        self.assertEqual(line.company_id, company_b)
        self.assertEqual(line.declared_value, usd.round(0.375))
        self.assertEqual(line.declared_value, 0.38)

    def test_the_line_add_wizard_refuses_a_price_too_large_to_round(self):
        listing = self._import_rows([
            ["U-OK", "PA-001", 10, "PAL-OK", 10, 10, 2, ""],
        ])
        Wizard = self.op_env["wms.reception.listing.line.add"]
        with self.assertRaises(ValidationError):
            Wizard.create({"listing_id": listing.id, "unit_price_kg": 1e307})
        wizard = Wizard.create({"listing_id": listing.id, "unit_price_kg": 2.0})
        with self.assertRaises(ValidationError):
            wizard.write({"unit_price_kg": 1e307})

    def test_the_entered_value_is_server_managed(self):
        listing = self._import_rows([
            ["U-S", "PA-404", 10, "PAL-S", 10, 10, "", 500],
        ])
        line = self._line(listing, "U-S").with_user(self.operator)
        with self.assertRaises(AccessError):
            line.write({"declared_value_entered": 1.0})

    # Une valeur déclarée finie qui déborde dès son arrondi à la devise (1e308)
    # est refusée en clair, sur chaque chemin qui l'accepte.
    def test_a_typed_declared_value_too_large_to_round_is_refused(self):
        listing = self._import_rows([
            ["U-TP", "PA-404", 10, "PAL-TP", 10, 10, 2, ""],
            ["U-TV", "PA-404", 10, "PAL-TV", 10, "", "", 5],
        ])
        priced = self._line(listing, "U-TP").with_user(self.operator)
        typed = self._line(listing, "U-TV").with_user(self.operator)
        self.assertEqual((priced.state, typed.state), ("rejected", "rejected"))
        for line in (priced, typed):
            with self.subTest(line=line.client_ref), self.assertRaises(ValidationError):
                line.write({"declared_value": 1e308})
        self.assertEqual(typed.declared_value, 5.0)
        guarded = typed.sudo().with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD})
        with self.assertRaises(ValidationError):
            guarded.write({"declared_value_entered": 1e308})
        with self.assertRaises(ValidationError):
            guarded.create({
                "listing_id": listing.id, "client_ref": "U-TC", "product_ref": "PA-404",
                "quantity": 1, "declared_value": 1e308,
            })

    def test_a_file_declared_value_too_large_to_round_is_quarantined(self):
        listing = self._import_rows([
            ["U-FV", "PA-001", 10, "PAL-FV", 10, "", "", 1e308],
            ["U-OK", "PA-001", 10, "PAL-OK", 10, 10, 2, ""],
        ])
        big = self._line(listing, "U-FV")
        self.assertEqual(big.state, "rejected")
        self.assertEqual(big.rejection_detail["key"], "invalid_numeric")
        self.assertEqual(self._line(listing, "U-OK").state, "valid")

    def test_the_line_add_wizard_quarantines_a_declared_value_too_large_to_round(self):
        form = Form(self.op_env["wms.reception.listing"])
        form.owner_id = self.owner
        listing = form.save()
        action = listing.action_open_line_add_wizard()
        wizard = Form(listing.env[action["res_model"]].with_context(**action["context"]))
        wizard.client_ref = "M-BIG"
        wizard.product_ref = "PA-001"
        wizard.quantity = 10
        wizard.declared_value = 1e308
        wizard.save().action_add()
        line = listing.line_ids
        self.assertEqual(line.state, "rejected")
        self.assertEqual(line.rejection_detail["key"], "invalid_numeric")
