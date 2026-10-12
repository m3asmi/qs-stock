# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Réception : réservation refusée, capacité avertie (décision du 11 octobre 2026).

Une palette contrôlée vers l'emplacement réservé à un autre client ne peut pas
être reçue ; un emplacement retenu au-delà de sa capacité avertit l'opérateur
sans empêcher la réception.
"""

from datetime import date
from unittest import SkipTest

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestReceptionReservationGuard(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if "wms.location.engine" not in cls.env:
            raise SkipTest("Reservation and capacity rules need wms_location_engine")
        cls.in_type = cls.env.ref("stock.warehouse0").in_type_id
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "Guarded Client"})
        cls.other = cls.env["res.partner"].create({"name": "Reserving Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Guard Category", "code": "GUARD_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Guarded Product",
                "is_storable": True,
                "tracking": "lot",
                "weight": 10.0,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")

    def _chamber(self, name, **values):
        vals = {
            "name": name,
            "location_id": self.stock_location.id,
            "usage": "internal",
            "wms_zone_category_id": self.category.id,
        }
        vals.update(values)
        return self.env["stock.location"].create(vals)

    def _reception(self, location):
        """Réception non annoncée d'une palette de 10 contrôlée vers ``location``."""
        vals = {
            "picking_type_id": self.in_type.id,
            "location_id": self.supplier.id,
            "location_dest_id": self.stock_location.id,
            "owner_id": self.owner.id,
        }
        if "wms_valeur_declaree" in self.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 100.0
        picking = self.env["stock.picking"].create(vals)
        if not picking._has_reception_tier_process():
            self.skipTest("Validating a reception requires the tier workflow")
        control = self.env["wms.reception.control"].create(
            {"picking_id": picking.id, "owner_id": self.owner.id}
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": self.dimension.id,
                "carton_qty": 10,
                "declared_value": 100.0,
            }
        )
        lot = self.env["stock.lot"].create(
            {"name": "%s-1" % picking.name, "product_id": self.product.id}
        )
        line = self.env["wms.reception.control.line"].create(
            {
                "control_id": control.id,
                "pallet_id": pallet.id,
                "product_id": self.product.id,
                "quantity": 10,
                "uom_id": self.product.uom_id.id,
                "carton_qty": 10,
                "lot_id": lot.id,
                "expiry_date": date(2027, 12, 31),
                "validated_location_id": location.id,
            }
        )
        return picking, line

    def _approve_tiers(self, picking):
        """Le circuit N1/N2/N3 est joué, pas neutralisé."""
        reviewers = []
        for level, tier_group, stock_group in (
            ("n1", "group_n1_magasinier", "stock.group_stock_user"),
            ("n2", "group_n2_chef_entrepot", "stock.group_stock_user"),
            ("n3", "group_n3_resp_logistique", "stock.group_stock_manager"),
        ):
            groups = self.env.ref(stock_group) | self.env.ref(
                "wms_picking_workflow.%s" % tier_group
            )
            reviewers.append(
                self.env["res.users"].create(
                    {
                        "name": "Guard reviewer %s" % level,
                        "login": "guard_reviewer_%s" % level,
                        "group_ids": [(6, 0, groups.ids)],
                    }
                )
            )
        picking.with_user(reviewers[0]).request_validation()
        for reviewer in reviewers:
            picking.with_user(reviewer).validate_tier()
        picking.invalidate_recordset(["validation_status", "validated"])

    def test_reception_into_a_bin_reserved_for_another_client_is_refused(self):
        chamber = self._chamber("Reserved Chamber", wms_reserved_owner_id=self.other.id)
        picking, _line = self._reception(chamber)
        self._approve_tiers(picking)

        with self.assertRaises(ValidationError) as caught:
            picking.button_validate()

        self.assertIn(chamber.display_name, str(caught.exception))
        self.assertIn(self.other.display_name, str(caught.exception))
        self.assertNotEqual(picking.state, "done")

    def test_location_over_capacity_warns_and_reception_passes(self):
        storage = self.env["stock.storage.category"].create(
            {"name": "Guard 1 kg", "max_weight": 1.0}
        )
        chamber = self._chamber("Small Chamber", storage_category_id=storage.id)
        picking, line = self._reception(chamber)

        result = line._onchange_wms_capacity_warning()

        self.assertIn("warning", result or {})
        self.assertIn(chamber.display_name, result["warning"]["message"])
        self._approve_tiers(picking)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(line.pallet_id.location_id, chamber)
