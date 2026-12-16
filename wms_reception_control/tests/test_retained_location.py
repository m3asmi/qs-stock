# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'emplacement retenu à la fiche de contrôle.

Une position « vide seulement » retenue pour une palette sur une fiche encore
ouverte est occupée pour les autres : la fiche avertit, sans bloquer, qui la
retient une seconde fois (décision du 11 octobre 2026). Et la réception donne
à l'écran de scan l'emplacement que la fiche retient pour une palette, seule
destination que sa validation accepte.
"""

from datetime import date
from unittest import SkipTest

from odoo.tests import TransactionCase, tagged

AWAITED_REASON = "another pallet is on its way to it"
RETAINED_REASON = "Emplacement retenu à la fiche de contrôle."


@tagged("post_install", "-at_install")
class TestRetainedLocation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if "wms.location.engine" not in cls.env:
            raise SkipTest("An empty-only position needs wms_location_engine")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "Retaining Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Retained Category", "code": "RETAINED_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Retained Product",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        empty_only = cls.env["stock.storage.category"].create(
            {"name": "Retained empty only", "allow_new_product": "empty"}
        )
        cls.position = cls.env["stock.location"].create(
            {
                "name": "Retained Position",
                "location_id": cls.stock_location.id,
                "usage": "internal",
                "wms_zone_category_id": cls.category.id,
                "storage_category_id": empty_only.id,
            }
        )
        vals = {
            "picking_type_id": cls.env.ref("stock.warehouse0").in_type_id.id,
            "location_id": cls.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": cls.stock_location.id,
            "owner_id": cls.owner.id,
        }
        if "wms_valeur_declaree" in cls.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 100.0
        cls.picking = cls.env["stock.picking"].create(vals)
        cls.control = cls.env["wms.reception.control"].create(
            {"picking_id": cls.picking.id, "owner_id": cls.owner.id}
        )
        cls.Engine = cls.env["wms.location.engine"]

    def _pallet(self):
        vals = {
            "owner_id": self.owner.id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
            "carton_qty": 10,
        }
        if "declared_value" in self.env["wms.pallet"]._fields:
            vals["declared_value"] = 100.0
        return self.env["wms.pallet"].create(vals)

    def _line(self, location=None):
        return self.env["wms.reception.control.line"].create(
            {
                "control_id": self.control.id,
                "pallet_id": self._pallet().id,
                "product_id": self.product.id,
                "quantity": 10,
                "uom_id": self.product.uom_id.id,
                "carton_qty": 10,
                "validated_location_id": location.id if location else False,
            }
        )

    def _warning(self, line):
        result = line._onchange_wms_capacity_warning() or {}
        return result.get("warning", {}).get("message", "")

    def test_a_line_alone_on_its_position_is_not_warned(self):
        """La ligne ne retient pas la position contre sa propre palette."""
        line = self._line(self.position)
        self.assertNotIn(AWAITED_REASON, self._warning(line))
        self.assertTrue(self.Engine._wms_capacity_allows(line.pallet_id, self.position))

    def test_a_second_pallet_on_a_retained_position_warns(self):
        """PAL-00012 et PAL-00013 retenues sur la même position : avertie."""
        first = self._line(self.position)
        second = self._line()
        second.validated_location_id = self.position
        self.assertIn(AWAITED_REASON, self._warning(second))
        self.assertIn(AWAITED_REASON, self._warning(first))
        # Ni proposée à une autre palette, ni admise sans motif.
        other = self._pallet()
        self.assertFalse(self.Engine._wms_capacity_allows(other, self.position))
        self.assertIn(AWAITED_REASON, self.Engine.explain(other, self.position))

    def test_a_non_conform_line_retains_nothing(self):
        """Sa palette entre en quarantaine, quel que soit l'emplacement retenu."""
        first = self._line(self.position)
        first.write({"line_status": "non_conform", "observation": "Cassée"})
        self.assertEqual(first.line_status, "non_conform")
        second = self._line(self.position)
        self.assertNotIn(AWAITED_REASON, self._warning(second))

    def test_a_multi_lot_pallet_with_one_non_conform_lot_retains_nothing(self):
        """Un seul lot non conforme envoie toute la palette en quarantaine :
        sa ligne conforme ne retient pas non plus la position."""
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._pallet()
        allocations = self.env["wms.pallet.lot"].create(
            [
                {"pallet_id": pallet.id, "carton_qty": cartons, "expiry_date": expiry}
                for cartons, expiry in ((4, date(2027, 6, 30)), (6, date(2027, 9, 30)))
            ]
        )
        conform, broken = self.env["wms.reception.control.line"].create(
            [
                {
                    "control_id": self.control.id,
                    "pallet_id": pallet.id,
                    "pallet_lot_id": allocation.id,
                    "product_id": self.product.id,
                    "quantity": allocation.carton_qty,
                    "uom_id": self.product.uom_id.id,
                    "carton_qty": allocation.carton_qty,
                    "validated_location_id": self.position.id,
                }
                for allocation in allocations
            ]
        )
        second = self._line(self.position)
        self.assertIn(AWAITED_REASON, self._warning(second))
        broken.write({"line_status": "non_conform", "observation": "Lot cassé"})
        self.assertNotEqual(conform.line_status, "non_conform")
        self.assertNotIn(AWAITED_REASON, self._warning(second))

    def test_the_reception_gives_the_scan_screen_the_retained_location(self):
        line = self._line(self.position)
        location, reason = self.picking._wms_retained_destination(line.pallet_id)
        self.assertEqual(location, self.position)
        self.assertEqual(reason, RETAINED_REASON)
        # Sans emplacement retenu, ou palette hors fiche : rien n'est imposé.
        bare = self._line()
        self.assertFalse(self.picking._wms_retained_destination(bare.pallet_id)[0])
        self.assertFalse(self.picking._wms_retained_destination(self._pallet())[0])
