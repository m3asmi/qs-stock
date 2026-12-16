# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import Command
from odoo.tests import TransactionCase


class SecondaryStockCommon(TransactionCase):
    """A cotton yarn kept in kilograms, with bobbins and cones entered beside
    them (independent secondary units). The factor 3 would show any
    computation of one quantity from the other in the asserts."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.uom_kg = cls.env.ref("uom.product_uom_kgm")
        cls.uom_unit = cls.env.ref("uom.product_uom_unit")
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.stock_location = cls.warehouse.lot_stock_id
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        cls.yarn, cls.bobbin, cls.cone = cls._secondary_product("Cotton yarn", "lot")

    @classmethod
    def _secondary_product(cls, name, tracking):
        template = cls.env["product.template"].create(
            {
                "name": name,
                "type": "consu",
                "is_storable": True,
                "tracking": tracking,
                "uom_id": cls.uom_kg.id,
                "secondary_uom_ids": [
                    Command.create(
                        {
                            "name": unit_name,
                            "uom_id": cls.uom_unit.id,
                            "factor": 3.0,
                            "dependency_type": "independent",
                        }
                    )
                    for unit_name in ("Bobbin", "Cone")
                ],
            }
        )
        bobbin, cone = template.secondary_uom_ids.sorted("id")
        return template.product_variant_id, bobbin, cone

    # helpers

    def _picking(self, picking_type, src, dest, kg, secondary, unit=None, product=None):
        """A confirmed picking of one move; `unit` defaults to the product's
        bobbin, an empty recordset leaves the move without secondary unit."""
        product = product or self.yarn
        if unit is None:
            unit = product.product_tmpl_id.secondary_uom_ids.sorted("id")[:1]
        picking = self.env["stock.picking"].with_company(picking_type.company_id).create(
            {
                "picking_type_id": picking_type.id,
                "location_id": src.id,
                "location_dest_id": dest.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "uom_id": product.uom_id.id,
                            "product_uom_qty": kg,
                            "secondary_uom_id": unit.id,
                            "secondary_uom_qty": secondary,
                            "location_id": src.id,
                            "location_dest_id": dest.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        return picking

    def _set_lines(self, move, lines):
        """Replace the lines of a move. Each line is a dict: `kg`,
        `secondary`, and optionally `lot` (a record), `lot_name`, `unit` and
        `dest` (a location)."""
        move.move_line_ids.unlink()
        created = self.env["stock.move.line"]
        for line in lines:
            vals = {
                "move_id": move.id,
                "picking_id": move.picking_id.id,
                "product_id": move.product_id.id,
                "uom_id": move.uom_id.id,
                "location_id": move.location_id.id,
                "location_dest_id": line.get("dest", move.location_dest_id).id,
                "quantity": line["kg"],
            }
            if line.get("lot"):
                vals["lot_id"] = line["lot"].id
            if line.get("lot_name"):
                vals["lot_name"] = line["lot_name"]
            move_line = self.env["stock.move.line"].create(vals)
            # The OCA gives a new line its move's unit: another unit is set
            # after the creation, then the secondary quantity.
            if "unit" in line:
                move_line.secondary_uom_id = line["unit"]
            move_line.secondary_uom_qty = line["secondary"]
            created |= move_line
        return created

    def _validate(self, picking):
        picking.move_ids.picked = True
        picking.with_context(
            skip_backorder=True, picking_ids_not_to_backorder=picking.ids
        ).button_validate()
        self.assertEqual(picking.state, "done")

    def _receive(self, lines, kg=None, secondary=0.0, product=None, warehouse=None):
        """A validated receipt into the stock of `warehouse`, with the given
        lines (see `_set_lines`)."""
        warehouse = warehouse or self.warehouse
        kg = kg if kg is not None else sum(line["kg"] for line in lines)
        receipt = self._picking(
            warehouse.in_type_id,
            self.supplier_location,
            warehouse.lot_stock_id,
            kg,
            secondary,
            product=product,
        )
        self._set_lines(receipt.move_ids, lines)
        self._validate(receipt)
        return receipt

    def _deliver(self, lines, product=None):
        """A validated delivery from the stock to a customer."""
        kg = sum(line["kg"] for line in lines)
        delivery = self._picking(
            self.warehouse.out_type_id,
            self.stock_location,
            self.customer_location,
            kg,
            sum(line["secondary"] for line in lines),
            product=product,
        )
        self._set_lines(delivery.move_ids, lines)
        self._validate(delivery)
        return delivery

    def _return(self, delivery, lines):
        """A validated return of a delivery, with the given lines."""
        return_picking = delivery._create_return()
        move = return_picking.move_ids
        move.write(
            {
                "product_uom_qty": sum(line["kg"] for line in lines),
                "secondary_uom_qty": sum(line["secondary"] for line in lines),
            }
        )
        return_picking.action_confirm()
        self._set_lines(move, lines)
        self._validate(return_picking)
        return return_picking

    def _stock(self, **criteria):
        """The rows of the secondary stock report, filtered by the given field
        values (records or False)."""
        domain = [
            (name, "=", value.id if hasattr(value, "_name") else value)
            for name, value in criteria.items()
        ]
        Stock = self.env["qs.stock.secondary.quantity"]
        # The rows keep their ids while their lines stand: drop the values
        # read earlier in the transaction, as a new request would.
        Stock.invalidate_model()
        return Stock.search(domain)

    def _figures(self, rows):
        """{(lot name or False, location, unit name): quantity} of report rows."""
        return {
            (row.lot_id.name or False, row.location_id, row.secondary_uom_id.name): (
                row.quantity
            )
            for row in rows
        }
