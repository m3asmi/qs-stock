# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""One pallet-format rule for the proposal filter and the reason.

Review of task 369 (28 October 2026): a storage category without declared
capacities passed the filter while the reason refused it, so the scan screen
could propose a position ``explain`` called refused. The scan's capacity
warning accepts every format there; the filter and the reason now agree.
"""

from types import SimpleNamespace

from odoo.tests.common import TransactionCase, tagged


@tagged("-at_install", "post_install")
class TestDimensionRule(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.engine = cls.env["wms.location.engine"]
        Location = cls.env["stock.location"]
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        zone = Location.create(
            {
                "name": "Zone format (tests)",
                "usage": "internal",
                "location_id": warehouse.lot_stock_id.id,
                "is_zone": True,
            }
        )
        pallet_type = cls.env["stock.package.type"].create({"name": "Format A"})
        other_type = cls.env["stock.package.type"].create({"name": "Format B"})
        cls.dimension = cls.env["wms.pallet.dimension"].create(
            {
                "name": "Format A (test)",
                "length_mm": 1200,
                "width_mm": 800,
                "height_mm": 1800,
                "wms_package_type_id": pallet_type.id,
            }
        )

        def category(name, package_type=None):
            record = cls.env["stock.storage.category"].create({"name": name})
            if package_type:
                cls.env["stock.storage.category.capacity"].create(
                    {
                        "storage_category_id": record.id,
                        "package_type_id": package_type.id,
                        "quantity": 1,
                    }
                )
            return record

        cls.locations = {}
        for name, storage_category in (
            ("same format", category("Format A", pallet_type)),
            ("other format", category("Format B", other_type)),
            ("no capacity", category("Sans capacité")),
            ("no category", None),
        ):
            cls.locations[name] = Location.create(
                {
                    "name": name,
                    "usage": "internal",
                    "location_id": zone.id,
                    "storage_category_id": storage_category and storage_category.id,
                }
            )

    def test_a_location_passes_the_filter_iff_it_has_no_format_reason(self):
        pallet = SimpleNamespace(dimension_id=self.dimension)
        ids = [location.id for location in self.locations.values()]
        domain = self.engine._wms_dimension_domain(pallet) or []
        kept = self.env["stock.location"].search(domain + [("id", "in", ids)])
        for name, location in self.locations.items():
            reason = self.engine._wms_dimension_rejection_reason(pallet, location)
            self.assertEqual(location in kept, not reason, name)
        # The rule itself, as the scan's capacity warning applies it.
        self.assertEqual(
            kept,
            self.locations["same format"]
            | self.locations["no capacity"]
            | self.locations["no category"],
        )
