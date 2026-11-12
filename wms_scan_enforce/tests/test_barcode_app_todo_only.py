# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'application Code-barres n'ouvre l'écran de scan que sur une opération.

Recette MKZ du 29 octobre 2026 (copie rq_mkz_maj) : l'icône code-barres de la
carte du type « Réceptions » ouvrait un écran de scan rattaché à aucune
réception, sans ligne attendue ; les gardes du scan bloquant lisent le bon de
l'écran et n'y voient rien. Sur un type armé d'une société 3PL, la carte ouvre
la liste des opérations prêtes du type, dont chaque carte ouvre l'écran de scan
de son bon. Il en va de même d'un type interne ou de réception d'une société
3PL dont le groupe d'options est guidé (``barcode_guided_mode``), armé ou non ;
le bouton « Nouveau » de sa carte est caché. L'icône du bandeau de cette liste,
qui appelle le scan sans bon, renvoie à la liste. Ailleurs, et pour
l'inventaire, l'écran d'OCA reste.
"""

from lxml import etree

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
        # Le groupe OCA des réceptions n'est pas guidé : une copie guidée.
        in_group = cls.env.ref("stock_barcodes.stock_barcodes_option_group_picking_in")
        cls.in_type = warehouse.in_type_id
        cls.in_type.write(
            {
                "wms_scan_required": False,
                "barcode_option_group_id": in_group.copy(
                    {"barcode_guided_mode": "guided"}
                ).id,
            }
        )
        # Un type interne non armé, au groupe OCA non guidé (« relocation »).
        cls.int_type_unguided = cls.int_type.copy(
            {
                "name": "Interne non guidé",
                "sequence_code": "INTNG",
                "wms_scan_required": False,
                "barcode_option_group_id": cls.env.ref(
                    "stock_barcodes.stock_barcodes_option_group_picking_relocation"
                ).id,
            }
        )
        # Une sortie non armée au groupe OCA des sorties, guidé.
        cls.out_type_unarmed = cls.out_type.copy(
            {
                "name": "Sortie non armée",
                "sequence_code": "OUTNA",
                "wms_scan_required": False,
                "barcode_option_group_id": out_group.id,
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
        cls.other_int_type = cls._warehouse(cls.company_other).int_type_id
        cls.other_int_type.write(
            {
                "active": True,
                "wms_scan_required": False,
                "barcode_option_group_id": int_group.id,
            }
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

    def _assert_ready_list(self, picking_type):
        before = self._wizard_count()
        action = picking_type.action_barcode_scan()
        self.assertEqual(self._wizard_count(), before, "no scan screen without a picking")
        self.assertEqual(action["id"], self.env.ref(READY_LIST).id)
        self.assertEqual(action["domain"], [("picking_type_id", "=", picking_type.id)])
        self.assertEqual(action["context"]["search_default_available"], 1)
        self.assertEqual(
            action["context"]["search_default_picking_type_id"], [picking_type.id]
        )

    def _assert_oca_scan_screen(self, picking_type):
        before = self._wizard_count()
        action = picking_type.action_barcode_scan()
        self.assertEqual(action["res_model"], SCAN_WIZARD)
        self.assertEqual(self._wizard_count(), before + 1)

    def test_unarmed_guided_internal_type_opens_its_ready_operations(self):
        self.assertFalse(self.int_type._wms_scan_enforced())
        self._assert_ready_list(self.int_type)

    def test_unarmed_guided_receipt_type_opens_its_ready_operations(self):
        self.assertFalse(self.in_type._wms_scan_enforced())
        self._assert_ready_list(self.in_type)

    def test_unarmed_type_without_guided_group_keeps_the_oca_scan_screen(self):
        self._assert_oca_scan_screen(self.int_type_unguided)
        self.in_type.barcode_option_group_id = self.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_in"
        )
        self._assert_oca_scan_screen(self.in_type)

    def test_unarmed_guided_outgoing_type_keeps_the_oca_scan_screen(self):
        self._assert_oca_scan_screen(self.out_type_unarmed)

    def test_guided_internal_type_outside_3pl_keeps_the_oca_scan_screen(self):
        self._assert_oca_scan_screen(
            self.other_int_type.with_company(self.company_other)
        )

    def test_inventory_keeps_the_oca_screen(self):
        inventory = self.env.ref("stock_barcodes.stock_barcodes_action_inventory")
        action = inventory.open_action()
        self.assertEqual(action["res_model"], "wiz.stock.barcodes.read.inventory")
        self.assertTrue(action["res_id"])

    def test_ready_list_flag(self):
        self.assertTrue(self.int_type.wms_barcode_ready_list)
        self.assertTrue(self.in_type.wms_barcode_ready_list)
        self.assertFalse(self.int_type_unguided.wms_barcode_ready_list)
        self.assertFalse(self.out_type_unarmed.wms_barcode_ready_list)
        self.assertFalse(self.out_type.wms_barcode_ready_list, "armed exit keeps New")
        self.assertFalse(self.other_int_type.wms_barcode_ready_list)

    def test_new_button_hidden_on_guided_cards(self):
        kanban = self.env.ref("stock.stock_picking_type_kanban")
        arch = self.env["stock.picking.type"].get_view(kanban.id, "kanban")["arch"]
        buttons = etree.fromstring(arch).xpath(
            "//button[@name='action_barcode_new_picking']"
        )
        self.assertEqual(len(buttons), 1)
        self.assertEqual(
            buttons[0].getparent().get("invisible"), "wms_barcode_ready_list"
        )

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
