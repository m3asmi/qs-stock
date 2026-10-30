# QS Stock per Lot and Location in Secondary Units

Complement of the OCA `stock_secondary_unit` for a secondary unit kept beside the stock unit
without conversion (dependency type « Independent »), for example bobbins of yarn beside its
kilograms. It adds only what the OCA module does not give (row CM-12 of the common purchase and
logistics cahier):

- on the stock move, the sum of the secondary quantities of its lines;
- the stock of each lot per location in its secondary unit, counted from the done move lines.

Neither figure is ever computed from the stock unit, and no total adds two units.

## Move total

`stock.move.qs_secondary_quantity` (*Quantity in Second Unit*) is the sum of the
`secondary_uom_qty` of the move's lines whose second unit is the move's; 0 for a move without
second unit. On a done move its lines are its done lines. Before validation it is the same sum
over the lines entered so far, as the native *Quantity* sums the quantities of the lines. A line
in another second unit than its move's is left out. The OCA `secondary_uom_qty` of the move stays
its secondary demand. The column shows in the operations of a transfer, before *Quantity*, for
the units of measure group, as the OCA columns.

## Stock in Secondary Units

`qs.stock.secondary.quantity`, a read-only SQL view, under *Inventory > Products > Stock in
Secondary Units* (units of measure group). One row per company of the location, product, lot
(empty for a product without lots), location and second unit:

- *On Hand* is the secondary quantity of the done move lines entering the location minus those
  leaving it. A line counts only with a second unit and a nonzero secondary quantity.
- Internal and transit locations only, as the native stock report; a row at zero is not shown.
- The row's company is its location's, as for the quants, with the same company rule.
- *On Hand* has no aggregator and the list no sum: bobbins and cones of one lot are two rows,
  never added together.
- A row keeps its id while its lines stand (the smallest of twice the id of its entering lines
  and twice the id plus one of its leaving lines).

Stock users read it; nobody creates, writes or deletes a row.

## Limits

- Native inventory adjustments and scraps make lines without a second unit: they do not change
  the stock in secondary units.
- Nothing refuses a negative stock in a secondary unit.
- The ordered and received secondary quantity of a purchase line belongs to the OCA
  `purchase_order_secondary_unit`, not to this module. A backorder keeps no secondary demand
  (OCA `copy=False`).
- The OCA *Quantity On Hand (2Unit)* of the product divides the stock by the unit's factor: it
  has no meaning for an independent unit.
