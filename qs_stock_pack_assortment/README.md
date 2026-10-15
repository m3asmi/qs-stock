# QS Stock Pack Assortment

Assortment cartons (prepacks, CM-8): cartons formed on a transfer by an assortment, one native
package (`stock.package`) per carton, a carton label and a packing list per carton. Depends on
`stock` only. Order entry by grid (native `sale_product_matrix`) and leather packed in hides by
area (`leather` repository) are out of this module.

## Assortment

*Inventory > Configuration > Products > Carton Assortments* (inventory administrators):

- a code (printed on the labels, unique per company), a name, a product (template), an optional
  customer or principal, a carton type: a native package type, whose dimensions and own weight
  (tare) go on the label and the packing list;
- lines: attribute values of the product and a quantity per carton, in the product unit; the
  pieces per carton are their sum. Every line gives one value of the same attributes, never the
  same values twice, only of attributes that create variants;
- an attribute of the product that the lines leave out is *repeated*: the assortment is formed
  for each of its values. Lines that give only sizes on a product in sizes and colors make
  cartons color by color, never mixed. A single line without values makes cartons of one
  variant, repeated for each variant.

## Putting a transfer in assortment cartons

*Assortment Cartons* on a transfer that is waiting, ready or in progress (inventory users with
the packages option): a delivery, or the transfer that stores a production output. Choose the
assortment; when the transfer's products have a single assortment, or a single one of the
transfer's customer, it is proposed.

- **Available quantity.** The quantity of the transfer's open lines of the assortment's variants
  that are not in a package yet, in the product unit: in Odoo 20 a line holds one quantity, the
  reserved one for a delivery, the one to receive for an incoming transfer; it is the quantity
  validation moves. Once any open line of the transfer is picked, packed or not, only the
  picked lines count, as the native *Put in Pack* does
  (`stock.move.line._get_lines_and_packages_to_pack`): validation leaves unpicked lines out.
  The demand that is not reserved never counts.
- **Full cartons.** Per group of values of the repeated attributes, the number of full cartons
  is the minimum, over the lines, of the available quantity of the line's variant divided by
  the quantity per carton, rounded down. A line whose variant is missing or unavailable gives
  none.
- **One native package per carton**, of the assortment's carton type, named by the native
  package sequence. The transfer's move lines are split natively (the native `_split` of
  *Put in Pack*: the line keeps a part, a copy takes each other part, its *picked* state kept);
  each part goes in its carton as its destination package.
- **One destination per carton.** Cartons are formed per default destination of the lines (the
  move's), and all the lines of a carton get one destination: that default one through the
  putaway strategy with the carton, as the native `_put_in_pack` does, so a putaway rule on the
  carton type applies. The rule is evaluated for each variant of the carton; when the variants'
  rules disagree, the default destination stays, since one package cannot go to two bins.
- **Company.** A package only takes an assortment of one of the user's companies, and of its own
  company once its content gives it one.
- **Lots.** A variant's lines are taken in their order on the transfer, which is the order the
  reservation took the quants in (removal strategy). A carton takes its quantity from the
  current line and goes on with the next one when it runs out: a carton holds two lots of a
  variant only where a lot ends inside it. Each lot of a carton is its own move line, so lots
  are traced per carton natively.
- **The rest.** What is left of the group after the full cartons goes into one incomplete
  carton. It is shown incomplete on the label, the packing list, the carton list and the
  package, the transfer carries a warning, and the action ends on a warning notification.
- **Left out.** Variants of the product that no line names, other products and quantities
  already in a package stay as they are.

### Running it again, and changes to the transfer afterwards

The cartons are native packages on the transfer's move lines: every native change applies to
them. A quantity changed or removed inside a carton stays in, or leaves, that carton;
unreserving the transfer empties its cartons; new reserved quantities arrive on new unpacked
lines.

A carton is *complete* when it holds exactly one assortment: each line's quantity of its
variant, all of one group, nothing else. Completeness is read from the carton's content at
each display, so a carton changed after it was formed shows incomplete at once.

Running the action again for the same assortment:

- the complete cartons stay as they are;
- the cartons of the assortment formed on the transfer that are not complete (the rest of the
  previous run, or a carton changed since) are reopened: their lines leave the package, and
  their pieces are formed again with the unpacked quantities;
- a reopened package is reused for the new cartons of its group, so a carton formed again with
  the same content keeps its name and its label; a reopened package left empty loses its
  assortment and is no carton any more;
- a carton already in stock (formed on an earlier transfer) is never reopened.

So a second run doubles nothing: with nothing new it leaves the same cartons and the same lines.

## Numbering, carton label

A carton is numbered *n of total* among the assortment cartons of its transfer, by the order
they were formed; the transfer is the open one that packs the carton when there is one, else
the last done one. The number is read at each print: a label printed before a change is
printed again.

Report *Carton Label* on packages, A6, neutral layout: sender, assortment code and name,
*Carton n of total*, the incomplete mark, customer (of the transfer, else of the assortment),
order (the transfer's source document) and transfer, content per variant with its lots, net
and gross weight, dimensions, the carton's name. Inherit
`qs_stock_pack_assortment.report_carton_label_document` for another layout, extend
`stock.package._qs_carton_label_values()` for other values.

## Packing list and export

Report *Carton Packing List* on transfers: per carton, its number, name, assortment, content
per variant (lots, quantity), net weight (quantity times the product weight), gross weight (net
plus the carton type's weight), dimensions; then the totals of cartons, pieces and weights. On a done transfer, a line
counts in the package it had at validation (its package history), as the native delivery slip.

The *Cartons* button of the transfer opens its cartons, one row per carton with the same
columns and totals. The native export (select the rows, *Export*, or *Export All*) writes these
columns to a spreadsheet for the customer and the forwarder; it needs the native export right
(*Export: Allowed*), as any export.

## Rights

- Assortments and their lines: read by inventory users, created and changed by inventory
  administrators only; one company each, seen only in the user's companies.
- Forming cartons: inventory users, through the wizard (its own access right); the packages
  and move lines are written with the native rights.
- The transfer and the assortment must belong to the same company.

## Not in this version

- No order entry by grid, no leather hides by area (see above).
- No pallet: the cartons of a transfer are palletised with `qs_stock_pallet` when it is
  installed, which this module does not need.
- No SSCC or GS1-128 symbol on the carton label: the carton is named by the native package
  sequence.
