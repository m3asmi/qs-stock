# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La fiche de contrôle reprend le tableau papier du contrôle à quai.

Tâche 69, point 3 (17 novembre 2026) : une ligne par palette avec la
référence de l'article, la date du contrôle, la température relevée, le
statut qualité, l'observation, le statut de préparation et le statut de
contrôle ; un bouton « Valider le contrôle » qui fige les lignes pour les
non-responsables, rouvert par un responsable seulement. La machine à états de
la fiche et la validation de la réception ne changent pas.
"""

from datetime import date

from lxml import etree

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestControlSheetTable(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env.ref("stock.warehouse0")
        cls.owner = cls.env["res.partner"].create({"name": "Table Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Table Category", "code": "TABLE_CONTROL_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Table Product",
                "default_code": "TABLE-001",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        stock_user = cls.env.ref("stock.group_stock_user")
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier tableau de contrôle",
                "login": "magasinier.tableau.controle",
                "group_ids": [(6, 0, stock_user.ids)],
            }
        )
        cls.manager = cls.env["res.users"].create(
            {
                "name": "Responsable tableau de contrôle",
                "login": "responsable.tableau.controle",
                "group_ids": [
                    (6, 0, cls.env.ref("stock.group_stock_manager").ids)
                ],
            }
        )
        cls.finance = cls.env["res.users"].create(
            {
                "name": "Finance tableau de contrôle",
                "login": "finance.tableau.controle",
                "group_ids": [
                    (6, 0, cls.env.ref("wms_security.group_finance").ids)
                ],
            }
        )

    def _make_control(self):
        vals = {
            "picking_type_id": self.warehouse.in_type_id.id,
            "location_id": self.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": self.env.ref("stock.stock_location_stock").id,
            "owner_id": self.owner.id,
        }
        if "wms_valeur_declaree" in self.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 100.0
        picking = self.env["stock.picking"].create(vals)
        return self.env["wms.reception.control"].create(
            {"picking_id": picking.id, "owner_id": self.owner.id}
        )

    def _pallet(self):
        return self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": 10,
                "declared_value": 100.0,
            }
        )

    def _line_vals(self, control, **values):
        pallet = self._pallet()
        lot = self.env["stock.lot"]
        if values.pop("with_lot", True):
            lot = lot.create(
                {"name": "LOT-%s" % pallet.name, "product_id": self.product.id}
            )
        return dict(
            {
                "control_id": control.id,
                "pallet_id": pallet.id,
                "product_id": self.product.id,
                "quantity": 10.0,
                "uom_id": self.product.uom_id.id,
                "carton_qty": 10,
                "lot_id": lot.id,
                "expiry_date": date(2027, 12, 31),
            },
            **values,
        )

    def _line(self, control, user=None, **values):
        model = self.env["wms.reception.control.line"]
        if user:
            model = model.with_user(user)
        return model.create(self._line_vals(control, **values))

    # I1, I5
    def test_new_columns_have_their_defaults(self):
        line = self._line(self._make_control())
        self.assertEqual(line.product_default_code, "TABLE-001")
        self.assertEqual(line.quality_status, "conform")
        self.assertEqual(line.preparation_status, "conform")
        self.assertEqual(line.control_date, fields.Date.context_today(line))
        self.assertEqual(line.temperature, 0.0)
        self.assertEqual(line.line_status, "conform")
        line.with_user(self.picker).write(
            {"temperature": 3.5, "control_date": date(2026, 11, 30)}
        )
        self.assertEqual(line.temperature, 3.5)
        self.assertEqual(line.control_date, date(2026, 11, 30))

    # I1
    def test_sheet_list_and_line_forms_show_the_paper_columns(self):
        new_columns = {
            "product_default_code",
            "control_date",
            "temperature",
            "quality_status",
            "observation",
            "preparation_status",
            "line_status",
        }
        control_view = self.env["wms.reception.control"].get_view(
            self.env.ref("wms_reception_control.wms_reception_control_form").id,
            "form",
        )
        arch = etree.fromstring(control_view["arch"])
        lines = arch.xpath("//field[@name='line_ids']")[0]
        listed = {node.get("name") for node in lines.xpath("./list/field")}
        self.assertLessEqual(new_columns, listed)
        status = lines.xpath("./list/field[@name='line_status']")[0]
        self.assertEqual(status.get("string"), "Statut de contrôle")
        inline_form = {node.get("name") for node in lines.xpath("./form//field")}
        self.assertLessEqual(new_columns, inline_form)
        line_view = self.env["wms.reception.control.line"].get_view(
            self.env.ref("wms_reception_control.wms_reception_control_line_form").id,
            "form",
        )
        standalone = {
            node.get("name")
            for node in etree.fromstring(line_view["arch"]).xpath("//field")
        }
        self.assertLessEqual(new_columns, standalone)

    # I2
    def test_preparation_to_redo_requires_an_observation(self):
        control = self._make_control()
        with self.assertRaises(ValidationError):
            self._line(control, user=self.picker, preparation_status="to_redo")
        line = self._line(
            control,
            user=self.picker,
            preparation_status="to_redo",
            observation="Filmage à refaire",
        )
        self.assertEqual(line.line_status, "conform")
        other = self._line(control, user=self.picker)
        with self.assertRaises(ValidationError):
            other.with_user(self.picker).write({"preparation_status": "to_redo"})

    # I2
    def test_quality_issue_requires_an_observation(self):
        control = self._make_control()
        with self.assertRaises(ValidationError):
            self._line(
                control,
                user=self.picker,
                quality_status="damaged_packaging",
                line_status="with_reserve",
                observation=" ",
            )

    # I2
    def test_quality_issue_refuses_a_conform_line(self):
        control = self._make_control()
        with self.assertRaises(ValidationError):
            self._line(
                control,
                user=self.picker,
                quality_status="out_of_temperature",
                observation="Relevé à 9 °C",
            )
        line = self._line(control, user=self.picker)
        with self.assertRaises(ValidationError):
            line.with_user(self.picker).write(
                {"quality_status": "other", "observation": "Odeur suspecte"}
            )
        line.with_user(self.picker).write(
            {
                "quality_status": "other",
                "observation": "Odeur suspecte",
                "line_status": "with_reserve",
            }
        )
        self.assertEqual(control.state, "with_reserves")
        line.with_user(self.picker).write({"line_status": "non_conform"})
        self.assertEqual(line.line_status, "non_conform")

    # I2
    def test_quality_issue_proposes_with_reserve(self):
        line = self._line(self._make_control())
        with Form(
            line.with_user(self.picker),
            view="wms_reception_control.wms_reception_control_line_form",
        ) as form:
            form.quality_status = "damaged_packaging"
            self.assertEqual(form.line_status, "with_reserve")
            form.observation = "Carton écrasé"
        self.assertEqual(line.line_status, "with_reserve")

    # I3, I4
    def test_validate_control_records_who_and_when_and_locks_lines(self):
        control = self._make_control()
        line = self._line(control)
        state = control.state
        self.assertFalse(control.with_user(self.picker).lines_locked)
        control.with_user(self.picker).action_validate_control()
        self.assertEqual(control.control_validated_by, self.picker)
        self.assertTrue(control.control_validated_date)
        self.assertEqual(control.state, state, "the sheet state machine is unchanged")
        self.assertTrue(control.with_user(self.picker).lines_locked)
        self.assertFalse(control.with_user(self.manager).lines_locked)
        with self.assertRaises(AccessError):
            line.with_user(self.picker).write({"temperature": 4.0})
        with self.assertRaises(AccessError):
            self._line(control, user=self.picker)
        line.with_user(self.manager).write({"temperature": 4.0})
        self.assertEqual(line.temperature, 4.0)
        action = control.with_user(self.picker).action_print_pallet_labels()
        self.assertEqual(action["type"], "ir.actions.report")
        # La validation de la réception n'est pas bloquée par ce bouton.
        control._mark_validated()
        self.assertEqual(control.state, "validated")

    # I3
    def test_validate_control_is_refused_while_a_line_is_to_complete(self):
        control = self._make_control()
        line = self._line(control, with_lot=False)
        self.assertEqual(line.line_status, "to_complete")
        with self.assertRaises(UserError):
            control.with_user(self.picker).action_validate_control()
        self.assertFalse(control.control_validated_date)
        self.assertFalse(control.control_validated_by)

    # I3, I6
    def test_only_a_manager_reopens_the_control(self):
        control = self._make_control()
        line = self._line(control)
        control.with_user(self.picker).action_validate_control()
        with self.assertRaises(AccessError):
            control.with_user(self.picker).action_reopen_control()
        self.assertTrue(control.control_validated_date)
        control.with_user(self.manager).action_reopen_control()
        self.assertFalse(control.control_validated_date)
        self.assertFalse(control.control_validated_by)
        line.with_user(self.picker).write({"temperature": 2.0})
        self.assertEqual(line.temperature, 2.0)

    def test_reception_administrator_validates_control_in_own_name(self):
        group = self.env.ref(
            "wms_picking_workflow.group_reception_admin", raise_if_not_found=False
        )
        if not group:
            self.skipTest("The picking workflow is optional for this module")
        administrator = self.env["res.users"].create(
            {
                "name": "Responsable réception",
                "login": "responsable.reception.controle",
                "group_ids": [(6, 0, (self.env.ref("stock.group_stock_user") | group).ids)],
            }
        )
        control = self._make_control()
        self._line(control)
        control.with_user(administrator).action_validate_control()
        self.assertEqual(control.control_validated_by, administrator)
        self.assertTrue(control.control_validated_date)
        self.assertNotIn(
            self.env.ref("stock.group_stock_manager"), administrator.all_group_ids
        )

    # I6
    def test_validation_stamp_is_server_managed(self):
        control = self._make_control()
        self._line(control)
        for user in (self.picker, self.manager):
            with self.assertRaises(AccessError):
                control.with_user(user).write(
                    {"control_validated_date": fields.Datetime.now()}
                )
            with self.assertRaises(AccessError):
                control.with_user(user).write({"control_validated_by": user.id})
        with self.assertRaises(AccessError):
            control.with_user(self.finance).action_validate_control()
        self.assertFalse(control.control_validated_date)
