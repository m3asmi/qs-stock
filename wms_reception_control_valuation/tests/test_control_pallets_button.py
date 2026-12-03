# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Le bouton « Palettes » d'une réception montre aussi les palettes de sa fiche.

Une palette ajoutée par l'opérateur sur la fiche de contrôle n'est liée à la
réception qu'à la validation. Le refus de validation pour valeur déclarée nulle
renvoie pourtant à ce bouton : elle doit y être, sans que le lien soit posé plus
tôt. Une palette déjà liée à une autre réception reste sous la sienne seulement.
"""

from odoo.fields import Command
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestControlPalletsButton(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.in_type = cls.env.ref("stock.warehouse0").in_type_id
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "Client Fiche"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Catégorie fiche", "code": "CTRL_VAL_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Produit fiche",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")

    def _reception(self):
        return self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
                "owner_id": self.owner.id,
            }
        )

    def _pallet(self, picking=None):
        vals = {
            "owner_id": self.owner.id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "dimension_id": self.dimension.id,
            "carton_qty": 4,
        }
        if picking:
            vals["picking_id"] = picking.id
        return self.env["wms.pallet"].create(vals)

    def _control(self, picking, pallets):
        control = self.env["wms.reception.control"].create(
            {"picking_id": picking.id, "owner_id": self.owner.id}
        )
        for pallet in pallets:
            self.env["wms.reception.control.line"].create(
                {
                    "control_id": control.id,
                    "pallet_id": pallet.id,
                    "product_id": self.product.id,
                    "quantity": 4,
                    "uom_id": self.product.uom_id.id,
                    "carton_qty": 4,
                }
            )
        return control

    def _button_pallets(self, picking):
        action = picking.action_view_wms_pallets()
        self.assertEqual(action["context"].get("default_picking_id"), picking.id)
        return self.env["wms.pallet"].search(action["domain"])

    def test_added_pallet_shown_without_link(self):
        """La palette ajoutée sur la fiche est sous le bouton et dans son
        compte, et reste sans réception jusqu'à la validation."""
        picking = self._reception()
        linked = self._pallet(picking)
        added = self._pallet()
        self._control(picking, linked | added)
        self.assertEqual(self._button_pallets(picking), linked | added)
        self.assertEqual(picking.wms_pallet_count, 2)
        self.assertFalse(added.picking_id)

    def test_control_warns_for_unlinked_pallet_without_value(self):
        self.env.company.wms_3pl = True
        picking = self._reception()
        linked = self._pallet(picking)
        linked.declared_value = 1000
        added = self._pallet()
        control = self._control(picking, linked | added)

        self.assertTrue(picking.wms_valeur_declaree > 0)
        self.assertFalse(picking.wms_reception_ready_blocker)
        self.assertIn(added.name, control.pallet_value_blocker)
        self.assertNotIn(linked.name, control.pallet_value_blocker)
        self.assertIn(added, self._button_pallets(picking))

        added.declared_value = 500
        self.assertFalse(control.pallet_value_blocker)

    def test_mobile_control_offers_value_correction(self):
        view = self.env.ref("wms_reception_control.wms_reception_control_mobile_form")
        arch = view.arch_db
        self.assertIn('name="pallet_value_blocker"', arch)
        self.assertIn('name="action_open_reception_pallets"', arch)

    def test_new_control_without_reception_has_no_value_warning(self):
        control = self.env["wms.reception.control"].new({})
        self.assertFalse(control.pallet_value_blocker)

    def test_confirmed_reception_warns_for_unlinked_pallet(self):
        self.env.company.wms_3pl = True
        picking = self._reception()
        linked = self._pallet(picking)
        linked.declared_value = 1000
        picking.move_ids = [
            Command.create(
                {
                    "product_id": self.product.id,
                    "product_uom_qty": 4,
                    "uom_id": self.product.uom_id.id,
                    "location_id": self.supplier.id,
                    "location_dest_id": self.stock_location.id,
                }
            )
        ]
        picking.action_confirm()
        self.assertNotEqual(picking.state, "draft")

        added = self._pallet()
        control = self._control(picking, linked | added)
        self.assertIn(added.name, control.pallet_value_blocker)
        added.declared_value = 500
        self.assertFalse(control.pallet_value_blocker)

    def test_confirmed_reception_warns_for_linked_pallet_without_value(self):
        """Une palette déjà liée remise à zéro après confirmation est nommée,
        même quand le total des autres palettes reste positif : la validation
        la refuse pourtant une par une (revue du 2 décembre 2026)."""
        self.env.company.wms_3pl = True
        picking = self._reception()
        valued = self._pallet(picking)
        valued.declared_value = 1000
        emptied = self._pallet(picking)
        emptied.declared_value = 500
        picking.move_ids = [
            Command.create(
                {
                    "product_id": self.product.id,
                    "product_uom_qty": 8,
                    "uom_id": self.product.uom_id.id,
                    "location_id": self.supplier.id,
                    "location_dest_id": self.stock_location.id,
                }
            )
        ]
        picking.action_confirm()
        self.assertNotEqual(picking.state, "draft")
        control = self._control(picking, valued | emptied)
        self.assertFalse(control.pallet_value_blocker)

        emptied.declared_value = 0
        self.assertTrue(picking.wms_valeur_declaree > 0)
        self.assertIn(emptied.name, control.pallet_value_blocker)
        self.assertNotIn(valued.name, control.pallet_value_blocker)
        self.assertIn(emptied, self._button_pallets(picking))

        emptied.declared_value = 500
        self.assertFalse(control.pallet_value_blocker)

    def test_pallet_of_another_reception_stays_there(self):
        """Une palette liée à une autre réception n'apparaît que sous la
        sienne, même posée sur la fiche de celle-ci.

        La fiche refuse une palette déjà liée ailleurs : le lien est posé ici
        après la saisie sur la fiche."""
        picking = self._reception()
        other = self._reception()
        foreign = self._pallet()
        self._control(picking, foreign)
        foreign.picking_id = other
        self.assertFalse(self._button_pallets(picking))
        self.assertEqual(picking.wms_pallet_count, 0)
        self.assertEqual(self._button_pallets(other), foreign)
        self.assertEqual(other.wms_pallet_count, 1)

    def test_reception_without_control(self):
        """Sans fiche, le bouton garde les palettes liées à la réception."""
        picking = self._reception()
        linked = self._pallet(picking)
        self.assertEqual(self._button_pallets(picking), linked)
        self.assertEqual(picking.wms_pallet_count, 1)
