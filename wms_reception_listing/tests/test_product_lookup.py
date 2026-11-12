# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La recherche d'article partagée par les imports et la requalification :
code interne ou code-barres, jamais la désignation, et la société du
document quand l'appelant la donne."""

from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestProductLookup(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Product = cls.env["product.product"]
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B lookup"})
        cls.product = cls.Product.create(
            {
                "name": "Article lookup",
                "default_code": "LKP-REF-1",
                "barcode": "LKP-BC-1",
            }
        )
        cls.product_b = cls.Product.create(
            {
                "name": "Article lookup B",
                "default_code": "LKP-REF-B",
                "company_id": cls.company_b.id,
            }
        )

    def test_match_by_internal_reference(self):
        self.assertEqual(self.Product._wms_find_by_reference("LKP-REF-1"), self.product)

    def test_match_by_barcode(self):
        self.assertEqual(self.Product._wms_find_by_reference("LKP-BC-1"), self.product)

    def test_no_match(self):
        self.assertFalse(self.Product._wms_find_by_reference("LKP-UNKNOWN"))
        # Jamais par désignation.
        self.assertFalse(self.Product._wms_find_by_reference("Article lookup"))

    def test_company_filter(self):
        self.assertFalse(
            self.Product._wms_find_by_reference("LKP-REF-B", company=self.company_a)
        )
        self.assertEqual(
            self.Product._wms_find_by_reference("LKP-REF-B", company=self.company_b),
            self.product_b,
        )
        # Un article partagé (sans société) reste trouvé pour une société.
        self.assertEqual(
            self.Product._wms_find_by_reference("LKP-REF-1", company=self.company_a),
            self.product,
        )
        self.assertEqual(self.Product._wms_find_by_reference("LKP-REF-B"), self.product_b)
