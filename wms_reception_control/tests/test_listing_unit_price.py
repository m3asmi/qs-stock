# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La colonne « PU/kg » de la fiche de contrôle (tâche client 69, point 1).

Choix de Rachid du 17 novembre 2026 : la colonne se montre par défaut, et la
fiche reprend le prix unitaire au kilo que le listing annonce, comme son poids.
"""

from datetime import date

from lxml import etree

from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_reception_listing.models.security import (
    SERVER_GUARD as LISTING_SERVER_GUARD,
    SERVER_GUARD_CONTEXT_KEY as LISTING_SERVER_GUARD_CONTEXT_KEY,
)
from odoo.addons.wms_reception_listing.tests.common import make_xlsx


@tagged("post_install", "-at_install")
class TestControlUnitPrice(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client prix"})
        category = cls.env["wms.zone.category"].create(
            {"name": "Unit Price Category", "code": "UNIT_PRICE_CAT"}
        )
        cls.product = cls.env["product.product"].create({
            "name": "Produit prix",
            "default_code": "UNIT-PRICE-001",
            "is_storable": True,
            "wms_zone_category_id": category.id,
        })
        cls.category = category
        cls.dimension = cls.env.ref(
            "wms_pallet.pallet_dimension_euro", raise_if_not_found=False
        ) or cls.env["wms.pallet.dimension"].search([], limit=1)

    def _pallet(self):
        return self.env["wms.pallet"].create({
            "owner_id": self.owner.id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "dimension_id": self.dimension.id,
            "carton_qty": 10,
            "company_id": self.env.company.id,
        })

    def _listing(self, lines, weight=100.0, declared_value=0.0):
        listing = self.env["wms.reception.listing"].create(
            {"owner_id": self.owner.id, "company_id": self.env.company.id}
        )
        self.env["wms.reception.listing.line"].with_context(
            **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
        ).create([
            {
                "listing_id": listing.id,
                "client_ref": "UP-%s" % index,
                "product_id": self.product.id,
                "quantity": 10,
                "pallet_ref": pallet.name,
                "pallet_id": pallet.id,
                "weight": weight,
                "unit_price_kg": price,
                "declared_value": declared_value,
                "state": "imported",
            }
            for index, (pallet, price) in enumerate(lines)
        ])
        return listing

    def test_the_unit_price_column_is_shown_by_default(self):
        arch = etree.fromstring(
            self.env["wms.reception.control"].get_view(
                self.env.ref("wms_reception_control.wms_reception_control_form").id,
                "form",
            )["arch"]
        )
        fields = arch.xpath("//field[@name='line_ids']/list/field[@name='unit_price_kg']")
        self.assertEqual(len(fields), 1)
        self.assertNotEqual(fields[0].get("optional"), "hide")

    def test_the_control_sheet_takes_the_listing_unit_price(self):
        priced, mixed = self._pallet(), self._pallet()
        listing = self._listing([(priced, 2.5), (mixed, 2.0), (mixed, 3.0)])
        control = self.env["wms.reception.control"].new({"listing_id": listing.id})
        values = {
            command[2]["pallet_id"]: command[2]
            for command in control._wms_prefill_line_commands(listing)
        }
        self.assertEqual(values[priced.id]["unit_price_kg"], 2.5)
        # Deux prix annoncés pour une palette : aucun n'est proposé.
        self.assertFalse(values[mixed.id].get("unit_price_kg"))

    def test_the_control_sheet_shows_the_announced_price_without_weight(self):
        """Sans poids, la valeur est saisie et le prix ne la calcule pas : la
        fiche affiche quand même le prix que le listing annonce."""
        pallet = self._pallet()
        listing = self._listing([(pallet, 5.0)], weight=0.0, declared_value=300.0)
        self.assertEqual(listing.line_ids.declared_value, 300.0)
        control = self.env["wms.reception.control"].new({"listing_id": listing.id})
        values = {
            command[2]["pallet_id"]: command[2]
            for command in control._wms_prefill_line_commands(listing)
        }
        self.assertEqual(values[pallet.id]["unit_price_kg"], 5.0)

    def test_each_lot_of_a_multi_lot_pallet_shows_its_own_price(self):
        """Décision du lead (tâche client 69, point 1b) : une ligne de fiche par
        lot, avec le prix commun aux lignes du listing de ce lot ; la palette,
        à deux prix, n'en reçoit aucun et se valorise par sa valeur déclarée."""
        self.env.company.wms_accept_multi_lot_pallet = True
        header = [
            "client_ref", "product_ref", "quantity", "pallet_ref", "cartons/palette",
            "lot", "dlc", "poids", "prix unitaire (kg)",
        ]
        rows = [
            ["ML-1", "UNIT-PRICE-001", 6, "PAL-ML", 10, "ML-LOT-1", date(2027, 1, 31), 10, 2],
            ["ML-2", "UNIT-PRICE-001", 4, "PAL-ML", 10, "ML-LOT-2", date(2027, 2, 28), 10, 3],
        ]
        wizard = self.env["wms.reception.listing.import"].create({
            "owner_id": self.owner.id,
            "file": make_xlsx([header] + rows),
            "filename": "listing.xlsx",
        })
        wizard.action_import()
        listing = wizard.listing_id
        self.assertEqual(listing.line_ids.mapped("state"), ["valid", "valid"])
        listing.action_confirm()
        pallet = listing.line_ids.pallet_id
        self.assertEqual(len(pallet), 1)
        self.assertEqual(len(pallet.lot_line_ids), 2)
        control = self.env["wms.reception.control"].new({"listing_id": listing.id})
        prices = {
            self.env["wms.pallet.lot"].browse(command[2]["pallet_lot_id"]).lot_id.name:
                command[2]["unit_price_kg"]
            for command in control._wms_prefill_line_commands(listing)
        }
        self.assertEqual(prices, {"ML-LOT-1": 2.0, "ML-LOT-2": 3.0})
        if "unit_price_kg" not in pallet._fields:
            self.skipTest("wms_3pl_billing n'est pas installé : pas de prix au kilo")
        self.assertEqual(
            (pallet.unit_price_kg, pallet.valuation_mode, pallet.declared_value),
            (0.0, "declared_value", 50.0),
        )

    def test_the_unit_price_column_is_display_only(self):
        arch = etree.fromstring(
            self.env["wms.reception.control"].get_view(
                self.env.ref("wms_reception_control.wms_reception_control_form").id,
                "form",
            )["arch"]
        )
        fields = arch.xpath("//field[@name='line_ids']//field[@name='unit_price_kg']")
        self.assertTrue(fields)
        for field in fields:
            # Prérempli par l'onchange : gardé à l'enregistrement.
            self.assertEqual(
                (field.get("readonly"), field.get("force_save")), ("1", "1")
            )

    def test_the_control_line_keeps_the_pallet_price_precision(self):
        line_field = self.env["wms.reception.control.line"]._fields["unit_price_kg"]
        pallet_field = self.env["wms.pallet"]._fields.get("unit_price_kg")
        if pallet_field is None:
            self.skipTest("wms_3pl_billing n'est pas installé : pas de prix au kilo")
        self.assertEqual(line_field.get_digits(self.env), pallet_field.get_digits(self.env))
        line = self.env["wms.reception.control.line"]
        self.assertEqual(line_field.convert_to_cache(0.125, line), 0.125)
