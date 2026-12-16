# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le lot tapé sur une ligne de contrôle est enregistré.

Constat sur la base de recette le 2026-09-23 : taper un lot dans « Lot / DLC » puis
« Créer » laissait la ligne « À compléter », sans lot. Le client web crée le
lot par ``name_create`` avec le seul contexte du champ
(web/static/src/model/relational_model/record.js, _completeMany2OneValue) ;
``stock.lot.product_id`` est obligatoire, et rien ne le fournissait : la
création échouait et la saisie était perdue. Chaque vue qui expose le lot
d'une ligne lui passe désormais l'article de la ligne.
"""

from datetime import date

from lxml import etree

from odoo.tests import TransactionCase
from odoo.tools import mute_logger
from odoo.tools.safe_eval import safe_eval

VIEWS = (
    ("wms.reception.control.line", "wms_reception_control.wms_reception_control_line_form"),
    ("wms.reception.control", "wms_reception_control.wms_reception_control_form"),
    ("wms.reception.control", "wms_reception_control.wms_reception_control_mobile_form"),
)


class TestLotQuickCreate(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        warehouse = cls.env.ref("stock.warehouse0")
        cls.owner = cls.env["res.partner"].create({"name": "Lot UI Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Lot UI Category", "code": "LOT_UI_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Lot UI Product",
                "default_code": "LOT-UI-001",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        picking = cls.env["stock.picking"].create(
            {
                "picking_type_id": warehouse.in_type_id.id,
                "location_id": cls.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": cls.env.ref("stock.stock_location_stock").id,
                "owner_id": cls.owner.id,
            }
        )
        cls.control = cls.env["wms.reception.control"].create(
            {
                "picking_id": picking.id,
                "owner_id": cls.owner.id,
                "company_id": cls.env.company.id,
            }
        )
        pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.category.id,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": 10,
                "declared_value": 500.0,
                "company_id": cls.env.company.id,
            }
        )
        cls.line = cls.env["wms.reception.control.line"].create(
            {
                "control_id": cls.control.id,
                "pallet_id": pallet.id,
                "product_id": cls.product.id,
                "quantity": 10.0,
                "uom_id": cls.product.uom_id.id,
                "carton_qty": 10,
                "expiry_date": date(2027, 12, 31),
            }
        )

    def _lot_fields(self, model, xmlid):
        view = self.env.ref(xmlid)
        arch = self.env[model].get_view(view.id, "form")["arch"]
        root = etree.fromstring(arch)
        return root, root.xpath("//field[@name='lot_id']")

    def test_every_view_passes_the_line_product_to_the_lot(self):
        for model, xmlid in VIEWS:
            _root, fields = self._lot_fields(model, xmlid)
            self.assertTrue(fields, xmlid)
            for field in fields:
                context = safe_eval(field.get("context"), {"product_id": self.product.id})
                domain = safe_eval(field.get("domain"), {"product_id": self.product.id})
                self.assertEqual(context.get("default_product_id"), self.product.id, xmlid)
                self.assertIn(("product_id", "=", self.product.id), domain, xmlid)

    def test_quick_create_without_the_product_fails(self):
        # La cause du constat : sans article, le lot ne peut pas naître.
        with (
            mute_logger("odoo.sql_db"),
            self.assertRaises(Exception),
            self.env.cr.savepoint(),
        ):
            self.env["stock.lot"].name_create("LOT-SANS-ARTICLE")

    def test_typed_lot_is_created_and_completes_the_line(self):
        self.assertEqual(self.line.line_status, "to_complete")
        _root, fields = self._lot_fields(
            "wms.reception.control.line",
            "wms_reception_control.wms_reception_control_line_form",
        )
        context = safe_eval(fields[0].get("context"), {"product_id": self.product.id})
        lot_id, _name = self.env["stock.lot"].with_context(**context).name_create(
            "LOT-TAPE-1"
        )
        lot = self.env["stock.lot"].browse(lot_id)
        self.assertEqual(lot.product_id, self.product)
        self.line.write({"lot_id": lot_id})
        self.assertEqual(self.line.lot_id, lot)
        self.assertEqual(self.line.line_status, "conform")

    def test_reason_of_to_complete_is_shown(self):
        root, _fields = self._lot_fields(
            "wms.reception.control.line",
            "wms_reception_control.wms_reception_control_line_form",
        )
        reasons = root.xpath("//div[@role='status'][span]")
        self.assertEqual(len(reasons), 1)
        self.assertEqual(reasons[0].get("invisible"), "line_status != 'to_complete'")
        texts = {
            span.text.strip(): span.get("invisible") for span in reasons[0].iter("span")
        }
        self.assertEqual(texts["Lot manquant."], "not missing_lot")
        self.assertEqual(texts["DLC manquante."], "not missing_dlc")

    def test_reason_of_to_complete_follows_the_status_in_the_line_lists(self):
        """PDA et bureau : la raison suit le statut dans la liste des lignes."""
        for model, xmlid in VIEWS[1:]:
            root, _fields = self._lot_fields(model, xmlid)
            columns = root.xpath("//field[@name='line_ids']/list/field")
            names = [column.get("name") for column in columns]
            self.assertIn("missing_reason", names, xmlid)
            position = names.index("missing_reason")
            self.assertEqual(names[position - 1], "line_status", xmlid)
            reason = columns[position]
            self.assertEqual(
                reason.get("invisible"), "line_status != 'to_complete'", xmlid
            )
            self.assertFalse(reason.get("optional"), xmlid)

    def test_reason_names_what_is_missing_in_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["wms_reception_control"], ["fr_FR"], overwrite=True
        )
        french = self.line.with_context(lang="fr_FR")
        self.assertEqual(self.line.line_status, "to_complete")
        self.assertEqual(french.missing_reason, "Lot manquant.")
        self.line.write({"expiry_date": False})
        self.assertEqual(french.missing_reason, "Lot manquant. DLC manquante.")
        lot = self.env["stock.lot"].create(
            {"name": "LOT-RAISON", "product_id": self.product.id}
        )
        self.line.write({"lot_id": lot.id})
        self.assertEqual(french.missing_reason, "DLC manquante.")
        self.line.write({"expiry_date": date(2027, 12, 31)})
        self.assertFalse(french.missing_reason)
