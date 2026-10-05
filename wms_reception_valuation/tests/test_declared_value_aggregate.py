# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""TASK-055 — wms_valeur_declaree devient un agrégat calculé des palettes.

INV-034 : la valeur déclarée d'une réception est exactement la somme des
``declared_value`` de ses palettes. Les réceptions sans palette liée
conservent leur valeur historique telle quelle (migration conservatrice,
pas de perte de donnée).
"""
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase


def _wms_category_vals(env):
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(
        "wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False
    )
    return {"wms_zone_category_id": category.id} if category else {}


class TestDeclaredValueAggregate(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.wms_taux_assurance = 0.17
        cls.owner = cls.env["res.partner"].create({"name": "Client Agrégat"})
        category_vals = {"name": "PEC agrégat"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_AGG"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Produit agrégat",
                "type": "consu",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.picking_type_in = cls.env["stock.picking.type"].search(
            [("warehouse_id", "=", cls.warehouse.id), ("code", "=", "incoming")],
            limit=1,
        )
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")

    def _picking(self, valeur_declaree=None):
        vals = {
            "picking_type_id": self.picking_type_in.id,
            "location_id": self.supplier_location.id,
            "location_dest_id": self.stock_location.id,
        }
        if valeur_declaree is not None:
            vals["wms_valeur_declaree"] = valeur_declaree
        return self.env["stock.picking"].create(vals)

    def _pallet(self, picking, declared_value, weight=0.0, unit_price_kg=0.0):
        vals = {
            "owner_id": self.owner.id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "carton_qty": 1,
            "dimension_id": self.dimension.id,
        }
        if "picking_id" in self.env["wms.pallet"]._fields:
            vals["picking_id"] = picking.id
        if "valuation_mode" in self.env["wms.pallet"]._fields:
            vals["valuation_mode"] = "declared_value"
            vals["declared_value"] = declared_value
        else:
            vals["declared_value"] = declared_value
        return self.env["wms.pallet"].create(vals)

    # ── INV-034 ──────────────────────────────────────────────────────────

    def test_aggregate_equals_sum_of_pallets(self):
        picking = self._picking()
        self._pallet(picking, 850.0)
        self._pallet(picking, 720.0)
        picking.invalidate_recordset()
        self.assertAlmostEqual(picking.wms_valeur_declaree, 1570.0, places=2)

    def test_aggregate_updates_when_pallet_value_changes(self):
        picking = self._picking()
        pallet = self._pallet(picking, 850.0)
        pallet.declared_value = 900.0
        picking.invalidate_recordset()
        self.assertAlmostEqual(picking.wms_valeur_declaree, 900.0, places=2)

    # ── Migration conservatrice : pas de palette ⇒ valeur préservée ───────

    def test_reception_without_pallets_preserves_legacy_value(self):
        """Une réception historique sans palette garde sa valeur saisie."""
        picking = self._picking(valeur_declaree=1234.56)
        self.assertAlmostEqual(picking.wms_valeur_declaree, 1234.56, places=2)
        picking.invalidate_recordset()
        self.assertAlmostEqual(picking.wms_valeur_declaree, 1234.56, places=2)

    # ── TASK-038 : le contrôle à la validation reste actif ─────────────────

    def test_button_validate_still_blocks_zero_declared_value(self):
        picking = self._picking(valeur_declaree=0.0)
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom": self.product.uom_id.id,
                "product_uom_qty": 1.0,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        with self.assertRaises(ValidationError):
            picking.action_confirm()
