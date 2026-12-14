# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le bon d'entrée (task reception-slip, 12 octobre 2026).

Le papier « BON D'ENTRÉE » du client porte, en plus de ce que la fiche savait
déjà : la pièce d'identité du chauffeur, le plomb, la température du
véhicule, l'état du véhicule et celui de la marchandise. Décision du
12 octobre 2026 : le numéro de pièce d'identité n'est lu que par la
réception et les responsables.
"""

from datetime import date
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import Form, TransactionCase, tagged

REPORT = "wms_reception_control.action_report_wms_reception_slip"


@tagged("post_install", "-at_install")
class TestReceptionSlip(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.in_type = cls.env.ref("stock.warehouse0").in_type_id
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "Slip Client"})
        cls.carrier = cls.env["res.partner"].create({"name": "Slip Carrier"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Slip Category", "code": "SLIP_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Slip Sardines",
                "default_code": "SLIP-SARD",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.chamber = cls.env["stock.location"].create(
            {
                "name": "Slip Chamber 7",
                "location_id": cls.stock_location.id,
                "usage": "internal",
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.reception_user = cls.env["res.users"].create(
            {
                "name": "Slip Receptionist",
                "login": "slip_receptionist",
                "group_ids": [(6, 0, cls.env.ref("stock.group_stock_user").ids)],
            }
        )
        cls.finance_user = cls.env["res.users"].create(
            {
                "name": "Slip Finance",
                "login": "slip_finance",
                "group_ids": [
                    (6, 0, cls.env.ref("wms_security.group_finance").ids)
                ],
            }
        )

    def _picking(self):
        return self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
                "owner_id": self.owner.id,
            }
        )

    def _control(self):
        control = self.env["wms.reception.control"].create(
            {
                "picking_id": self._picking().id,
                "owner_id": self.owner.id,
                "truck_plate": "12345-A-6",
                "carrier_id": self.carrier.id,
                "driver_name": "Karim Bennani",
                "driver_identity_number": "BK123456",
                "client_bl_number": "BL-778",
                "client_order_number": "CMD-4410",
                "seal_number": "PLOMB-0091",
                "vehicle_temperature": -18.5,
                "vehicle_condition": "good",
                "pallet_condition": "acceptable",
                "arrangement_condition": "good",
                "temperature_condition": "not_acceptable",
            }
        )
        for index, cartons in enumerate((40, 25), start=1):
            pallet = self.env["wms.pallet"].create(
                {
                    "owner_id": self.owner.id,
                    "product_id": self.product.id,
                    "sanitary_category_id": self.category.id,
                    "dimension_id": self.dimension.id,
                    "carton_qty": cartons,
                    "declared_value": 100.0,
                }
            )
            lot = self.env["stock.lot"].create(
                {"name": "SLIP-LOT-%s" % index, "product_id": self.product.id}
            )
            self.env["wms.reception.control.line"].create(
                {
                    "control_id": control.id,
                    "pallet_id": pallet.id,
                    "product_id": self.product.id,
                    "quantity": cartons,
                    "uom_id": self.product.uom_id.id,
                    "carton_qty": cartons,
                    "lot_id": lot.id,
                    "expiry_date": date(2027, 12, 31),
                    "validated_location_id": self.chamber.id,
                }
            )
        return control

    def _render(self, control, user):
        html, _type = (
            self.env["ir.actions.report"]
            .with_user(user)
            .with_context(lang="en_US")
            ._render_qweb_html(REPORT, control.ids)
        )
        return html.decode() if isinstance(html, bytes) else html

    # ------------------------------------------------------------------
    # Accès au numéro de pièce d'identité
    # ------------------------------------------------------------------

    def test_identity_number_restricted_to_reception_and_managers(self):
        control = self._control()
        field = control._fields["driver_identity_number"]
        self.assertEqual(field.groups, "stock.group_stock_user")
        self.assertFalse(field.copy, "jamais recopié")
        self.assertFalse(
            getattr(field, "tracking", False), "jamais dans le suivi du chatter"
        )
        as_reception = control.with_user(self.reception_user)
        self.assertEqual(as_reception.driver_identity_number, "BK123456")
        as_finance = control.with_user(self.finance_user)
        # Finance lit la fiche, jamais la pièce d'identité.
        self.assertEqual(as_finance.read(["truck_plate"])[0]["truck_plate"], "12345-A-6")
        with self.assertRaises(AccessError):
            as_finance.read(["driver_identity_number"])
        with self.assertRaises(AccessError):
            as_finance.driver_identity_number  # noqa: B018
        self.assertNotIn(
            "driver_identity_number",
            self.env["wms.reception.control"].with_user(self.finance_user).fields_get(),
        )

    # ------------------------------------------------------------------
    # Le bon d'entrée
    # ------------------------------------------------------------------

    def test_slip_computed_values(self):
        control = self._control()
        self.assertEqual(control.total_carton_qty, 65)
        self.assertEqual(control.received_pallet_qty, 2)
        chamber = (
            self.chamber.wms_chamber_id or self.chamber
            if "wms_chamber_id" in self.chamber._fields
            else self.chamber
        )
        self.assertEqual(control.chamber_location_ids, chamber)

    def test_slip_renders_for_reception_with_identity_number(self):
        control = self._control()
        html = self._render(control, self.reception_user)
        for expected in (
            control.name,
            "Slip Client",
            "Slip Carrier",
            "12345-A-6",
            "Karim Bennani",
            "BK123456",
            "BL-778",
            "CMD-4410",
            "PLOMB-0091",
            # Le convertisseur de flottants glisse une espace insécable de
            # largeur nulle après le signe moins.
            "-\N{ZERO WIDTH NO-BREAK SPACE}18.5",
            "[SLIP-SARD] Slip Sardines",
            "SLIP-LOT-1",
            "SLIP-LOT-2",
            "12/31/2027",
            control.chamber_location_ids[:1].name,
            "65",
            "Vehicle condition",
            "Pallets",
            "Arrangement",
            "Not acceptable",
            "Acceptable",
            "Good",
            "Client signature",
            control.company_id.name,
        ):
            self.assertIn(expected, html, expected)

    def test_slip_renders_in_french(self):
        """Le bon d'entrée du client s'imprime en français, par le fr.po."""
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["wms_reception_control"], ["fr_FR"], overwrite=True
        )
        control = self._control()
        html, _type = (
            self.env["ir.actions.report"]
            .with_user(self.reception_user)
            .with_context(lang="fr_FR")
            ._render_qweb_html(REPORT, control.ids)
        )
        html = html.decode()
        for expected in (
            "Bon d'entrée",
            "N° de plomb :",
            "N° CIN :",
            "État du véhicule",
            "État de la marchandise : palettes",
            "Non acceptable",
            "Visa client",
        ):
            self.assertIn(expected, html, expected)
        self.assertNotIn("Vehicle condition", html)

    def test_slip_temperature_line_only_when_entered(self):
        """Une température jamais saisie ne s'imprime pas « 0,0 °C ».

        Même règle que le bon de livraison : un Float ne distingue pas 0 °C
        d'une mesure absente, la ligne est masquée à 0.
        """
        control = self._control()
        html = self._render(control, self.reception_user)
        self.assertIn("Vehicle temperature:", html)
        self.assertIn("-\N{ZERO WIDTH NO-BREAK SPACE}18.5", html)

        control.vehicle_temperature = 0.0
        html = self._render(control, self.reception_user)
        self.assertNotIn("Vehicle temperature:", html)
        self.assertNotIn("°C", html)

    def test_slip_hides_identity_number_without_access(self):
        control = self._control()
        html = self._render(control, self.finance_user)
        self.assertIn("Karim Bennani", html, "le nom du chauffeur reste imprimé")
        self.assertNotIn("BK123456", html)

    # ------------------------------------------------------------------
    # L'arrivée du camion porte les nouveaux champs
    # ------------------------------------------------------------------

    def test_arrival_wizard_carries_new_fields(self):
        picking = self._picking()
        arrival = Form(
            self.env["wms.reception.arrival"]
            .with_user(self.reception_user)
            .with_context(default_picking_id=picking.id)
        )
        arrival.truck_plate = "99999-B-1"
        arrival.carrier_id = self.carrier
        arrival.driver_name = "Said Alaoui"
        arrival.driver_identity_number = "CD654321"
        arrival.seal_number = "PLOMB-7"
        arrival.vehicle_temperature = 3.5
        arrival.vehicle_condition = "acceptable"
        arrival.save().action_register()
        control = picking.wms_reception_control_ids
        self.assertEqual(len(control), 1)
        self.assertEqual(control.driver_identity_number, "CD654321")
        self.assertEqual(control.seal_number, "PLOMB-7")
        self.assertEqual(control.vehicle_temperature, 3.5)
        self.assertEqual(control.vehicle_condition, "acceptable")

    # ------------------------------------------------------------------
    # Une seule immatriculation, un seul chauffeur
    # ------------------------------------------------------------------

    def test_picking_follows_control_plate_and_driver(self):
        picking_model = self.env["stock.picking"]
        if "wms_vehicle_plate" not in picking_model._fields:
            self.skipTest("wms_reports is not installed")
        control = self._control()
        picking = control.picking_id
        self.assertEqual(picking.wms_vehicle_plate, "12345-A-6")
        self.assertEqual(picking.wms_driver_name, "Karim Bennani")
        self.assertEqual(picking.wms_temperature, -18.5)
        control.write({"truck_plate": "55555-C-2", "driver_name": "Omar"})
        self.assertEqual(picking.wms_vehicle_plate, "55555-C-2")
        self.assertEqual(picking.wms_driver_name, "Omar")
        # Corrigée depuis la réception, la fiche suit.
        picking.write({"wms_vehicle_plate": "77777-D-3"})
        self.assertEqual(control.truck_plate, "77777-D-3")
        # La recherche du tableau de bord par immatriculation d'entrée.
        found = picking_model.search(
            [
                ("wms_vehicle_plate", "ilike", "77777-D-3"),
                ("picking_type_code", "=", "incoming"),
            ]
        )
        self.assertEqual(found, picking)

    def test_mirror_has_no_bypass_context(self):
        """Aucun contexte passé par un appel RPC ne fait diverger les deux."""
        if "wms_vehicle_plate" not in self.env["stock.picking"]._fields:
            self.skipTest("wms_reports is not installed")
        control = self._control()
        picking = control.picking_id
        bypass = {"wms_reception_control_mirror": True}
        control.with_context(**bypass).write({"truck_plate": "22222-F-5"})
        self.assertEqual(picking.wms_vehicle_plate, "22222-F-5")
        picking.with_context(**bypass).write({"wms_driver_name": "Hamid"})
        self.assertEqual(control.driver_name, "Hamid")

    def test_same_plate_on_picking_keeps_approvals(self):
        """Réécrire la même immatriculation ne remet pas les approbations à zéro."""
        if "wms_vehicle_plate" not in self.env["stock.picking"]._fields:
            self.skipTest("wms_reports is not installed")
        control = self._control()
        picking = control.picking_id
        with patch.object(
            type(control), "_invalidate_tier_approvals", autospec=True
        ) as reset:
            picking.write(
                {
                    "wms_vehicle_plate": control.truck_plate,
                    "wms_driver_name": control.driver_name,
                }
            )
        reset.assert_not_called()

    def test_create_keeps_explicit_zero_temperature(self):
        """0 °C saisi à la création n'est pas remplacé par la réception."""
        if "wms_temperature" not in self.env["stock.picking"]._fields:
            self.skipTest("wms_reports is not installed")
        picking = self._picking()
        picking.write({"wms_temperature": -18.0, "wms_driver_name": "Ali"})
        control = self.env["wms.reception.control"].create(
            {
                "picking_id": picking.id,
                "owner_id": self.owner.id,
                "vehicle_temperature": 0.0,
            }
        )
        self.assertEqual(control.vehicle_temperature, 0.0)
        self.assertEqual(picking.wms_temperature, 0.0, "la réception suit la fiche")
        self.assertEqual(control.driver_name, "Ali", "clé absente : reprise")

    def test_arrival_left_blank_keeps_picking_values(self):
        """L'arrivée sans température ni chauffeur garde ceux de la réception."""
        if "wms_temperature" not in self.env["stock.picking"]._fields:
            self.skipTest("wms_reports is not installed")
        picking = self._picking()
        picking.write({"wms_temperature": -18.0, "wms_driver_name": "Ali"})
        arrival = Form(
            self.env["wms.reception.arrival"]
            .with_user(self.reception_user)
            .with_context(default_picking_id=picking.id)
        )
        arrival.truck_plate = "99999-B-2"
        arrival.carrier_id = self.carrier
        arrival.save().action_register()
        control = picking.wms_reception_control_ids
        self.assertEqual(control.vehicle_temperature, -18.0)
        self.assertEqual(control.driver_name, "Ali")
        self.assertEqual(picking.wms_temperature, -18.0)

    def test_arrival_explicit_zero_temperature_is_kept(self):
        if "wms_temperature" not in self.env["stock.picking"]._fields:
            self.skipTest("wms_reports is not installed")
        picking = self._picking()
        picking.write({"wms_temperature": -18.0})
        arrival = Form(
            self.env["wms.reception.arrival"]
            .with_user(self.reception_user)
            .with_context(default_picking_id=picking.id)
        )
        self.assertEqual(arrival.vehicle_temperature, -18.0)
        arrival.truck_plate = "99999-B-3"
        arrival.carrier_id = self.carrier
        arrival.vehicle_temperature = 0.0
        arrival.save().action_register()
        self.assertEqual(picking.wms_reception_control_ids.vehicle_temperature, 0.0)
        self.assertEqual(picking.wms_temperature, 0.0)

    def test_control_takes_plate_already_typed_on_picking(self):
        picking_model = self.env["stock.picking"]
        if "wms_vehicle_plate" not in picking_model._fields:
            self.skipTest("wms_reports is not installed")
        picking = self._picking()
        picking.write({"wms_vehicle_plate": "11111-E-4", "wms_driver_name": "Ali"})
        control = self.env["wms.reception.control"].create(
            {"picking_id": picking.id, "owner_id": self.owner.id}
        )
        self.assertEqual(control.truck_plate, "11111-E-4")
        self.assertEqual(control.driver_name, "Ali")
