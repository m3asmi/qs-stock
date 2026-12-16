# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""wms_reports must not pull the Sales application.

A 3PL warehouse sells nothing: its delivery notes are printed by wms_reports
itself. The OCA valued delivery slip depends on sale_stock, so declaring it
installed the whole Sales application for no reader.

The test walks the declared dependency closure, so it holds whether or not
another module of the database installs Sales on its own.
"""
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install", "wms_reports")
class TestNoSalesDependency(TransactionCase):
    def _dependency_closure(self, module_name):
        Module = self.env["ir.module.module"]
        seen = set()
        todo = [module_name]
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            module = Module.search([("name", "=", name)], limit=1)
            todo.extend(module.dependencies_id.mapped("name"))
        return seen

    def test_reports_do_not_depend_on_sales(self):
        closure = self._dependency_closure("wms_reports")
        self.assertIn("stock", closure)
        self.assertFalse(
            {"sale", "sale_stock", "stock_picking_report_valued"} & closure,
            "wms_reports must not install the Sales application",
        )
