# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'application Code-barres n'ouvre l'écran de scan que sur une opération.

Recette MKZ du 29 octobre 2026 (copie rq_mkz_maj) : l'icône code-barres de la
carte du type « Réceptions » ouvrait un écran de scan rattaché à aucune
réception, sans ligne attendue ; les gardes du scan bloquant lisent le bon de
l'écran et n'y voient rien. Sur un type armé d'une société 3PL, la carte ouvre
la liste des opérations prêtes du type, dont chaque carte ouvre l'écran de scan
de son bon. L'icône du bandeau de cette liste, qui appelle le scan sans bon,
renvoie à la liste. Ailleurs, l'écran d'OCA reste.
"""

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

READY_LIST = "stock_barcodes.stock_barcodes_action_picking_tree_ready"
SCAN_WIZARD = "wiz.stock.barcodes.read.picking"


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestBarcodeAppTodoOnly(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        out_group = cls.env.ref("stock_barcodes.stock_barcodes_option_group_picking_out")
        int_group = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_internal"
        )
        cls.company_3pl = cls.env.company
        cls.company_3pl.wms_3pl = True
        warehouse = cls._warehouse(cls.company_3pl)
        cls.out_type = warehouse.out_type_id
        cls.out_type.write(
            {"wms_scan_required": True, "barcode_option_group_id": out_group.id}
        )
        cls.int_type = warehouse.int_type_id
        cls.int_type.write(
            {
                "active": True,
                "wms_scan_required": False,
                "barcode_option_group_id": int_group.id,
            }
        )
        # Une société créée ici n'est pas 3PL : le scan bloquant y est sans effet.
        cls.company_other = cls.env["res.company"].create(
            {"name": "Société hors 3PL (Codes-barres)"}
        )
        cls.other_out_type = cls._warehouse(cls.company_other).out_type_id
        cls.other_out_type.write(
            {"wms_scan_required": True, "barcode_option_group_id": out_group.id}
        )

    @classmethod
    def _warehouse(cls, company):
        return cls.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )

    def _wizard_count(self):
        return self.env[SCAN_WIZARD].search_count([])

    def test_armed_type_card_opens_its_ready_operations(self):
        before = self._wizard_count()
        action = self.out_type.action_barcode_scan()
        self.assertEqual(self._wizard_count(), before, "no scan screen without a picking")
        self.assertEqual(action["id"], self.env.ref(READY_LIST).id)
        self.assertEqual(action["res_model"], "stock.picking")
        self.assertEqual(action["view_mode"], "kanban")
        self.assertEqual(action["domain"], [("picking_type_id", "=", self.out_type.id)])
        self.assertEqual(action["context"]["search_default_available"], 1)
        self.assertEqual(
            action["context"]["search_default_picking_type_id"], [self.out_type.id]
        )

    def test_unarmed_type_keeps_the_oca_scan_screen(self):
        before = self._wizard_count()
        action = self.int_type.action_barcode_scan()
        self.assertEqual(action["res_model"], SCAN_WIZARD)
        self.assertEqual(self._wizard_count(), before + 1)

    def test_armed_type_outside_3pl_keeps_the_oca_scan_screen(self):
        before = self._wizard_count()
        action = self.other_out_type.with_company(
            self.company_other
        ).action_barcode_scan()
        self.assertEqual(action["res_model"], SCAN_WIZARD)
        self.assertEqual(self._wizard_count(), before + 1)

    def test_list_banner_without_operation_gives_a_notice(self):
        """Le bandeau de la liste appelle le scan sur un ensemble vide de bons."""
        before = self._wizard_count()
        action = self.env["stock.picking"].action_barcode_scan()
        self.assertEqual(self._wizard_count(), before, "no scan screen without a picking")
        self.assertEqual(action["type"], "ir.actions.client")
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(action["params"]["type"], "warning")
        self.assertEqual(
            action["params"]["message"], "Open an operation from the list to scan it."
        )

    def test_list_banner_outside_3pl_keeps_the_oca_scan_screen(self):
        before = self._wizard_count()
        action = (
            self.env["stock.picking"].with_company(self.company_other).action_barcode_scan()
        )
        self.assertEqual(action["res_model"], SCAN_WIZARD)
        self.assertEqual(self._wizard_count(), before + 1)

    def test_banner_notice_reads_in_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        action = self.env["stock.picking"].with_context(lang="fr_FR").action_barcode_scan()
        self.assertEqual(
            action["params"]["message"], "Ouvrez une opération de la liste pour la scanner."
        )
