# QS Stock Pallet

Pallets on native packages (`stock.package`): named by an SSCC, filled by palletising a transfer
by capacity, labelled with a neutral GS1-128 logistic label, listed by a packing list per pallet.
Depends on `stock` only. A client's own label layout goes into its `biz-*` module.

## SSCC

- A package type (`stock.package.type`) carries a *Pallet* box (`qs_is_pallet`) and a number of
  *Packages per Pallet* (`qs_packages_per_pallet`).
- A package of a pallet type created without a name is named by an 18-digit SSCC: the company's
  extension digit (0 by default), its GS1 company prefix (4 to 12 digits), a serial number from
  the company's own sequence (`ir.sequence` code `qs_stock_pallet.sscc`, one per company, created
  on first use), and the GS1 modulo 10 check digit (`odoo.tools.barcode.get_barcode_check_digit`).
  The native `valid_sscc` then holds, and the native package labels print the `00` code.
- The company is the package type's, or the current company. An explicit name wins, as in the
  native create.
- Without a GS1 company prefix the pallet keeps the native name; the package form and the
  palletisation wizard show a warning.
- An SSCC is unique per company (`qs_sscc_company_id`, the company that numbered it). The server
  alone sets that field, at creation as on write: only a pallet whose name is a valid SSCC
  carries it; a value given by the caller is ignored, and every other package has none.
- *Inventory > Configuration > SSCC Settings* (inventory administrators) sets the prefix and the
  extension digit of a company of the user.

## Palletisation (WMS-2.3)

*Palletize* on an ongoing transfer (with packages enabled) opens a wizard: pallet type, mode,
selection.

- *Packages per pallet*: the selected packages of the transfer go onto new pallets, so many per
  pallet, the last one partial. Each pallet is the destination container of its packages
  (native put in pack); at validation they are nested in it (`parent_package_id`).
- *Product quantity per pallet*: the selected unpacked quantities are split onto new pallets by
  the native capacity of the pallet type, the unit of measure (packaging) linked to it
  (`uom.uom.package_type_id`), the product's packaging first; native split
  (`stock.move.line._split_in_chunk`). No pallet holds more than its capacity in the product's
  unit: what a pallet takes from a line in another unit is rounded down to that unit's precision
  (*Product Unit*), and the next pallet starts once less than one step of it is left. A pallet
  holding less than one step of the line's unit is refused.
- No stock move is added: only native packing.

## Pallet label (WMS-3.3, CM-5)

Report *Pallet Label (GS1-128)* on packages, A6, neutral layout:

- delivery address, transfer, carrier (when `stock_delivery` is installed), package count and
  numbers, content;
- GS1-128 symbols: `02` GTIN with `37` count and `10` lot when the pallet holds one product (one
  lot for `10`) whose barcode is a GTIN; `13` packing date and `310n` net weight in kg; `00` SSCC.
  GS1 requires `37` beside `02`, so it is printed with it.
- The content is the pallet's quants once in stock, else the open move lines packed on it.
- Inherit `qs_stock_pallet.report_pallet_label_document` for another layout, extend
  `stock.package._qs_pallet_label_values()` for other values.

## Packing list per pallet

Report *Packing List per Pallet* on transfers: one page per pallet of the transfer, with its
packages, their products, lots and quantities, the weight of each package and the pallet's total
weight. A weight entered on the package (`shipping_weight`) wins over the weight computed from the
products and the package type's own weight.

A package is listed on the outermost pallet holding it. On an ongoing transfer, that is the
planned container, else the current one. On a done transfer, it is the container at
validation, from the package history of its lines (`stock.move.line.package_history_id`,
followed through the transfer's own histories), as the native delivery slip does: a package
put on another pallet afterwards stays listed on the pallet it left on. A done line is also
listed in the package of that history, even when its result package is changed or cleared
afterwards. A done line without a package history (validated without destination packages)
follows its current result package and container.

## Rights

Native rights on packages and transfers: inventory users palletise. The SSCC settings of a company
are changed by inventory administrators only, through their own form (the company record itself
stays writable by administrators only).

## Not in this version

- No dependency on the OCA `barcodes_generator_abstract`: its single sequence per barcode rule,
  its check digits (python-barcode, none for an SSCC) and its `barcode` field do not fit a
  per-company SSCC on `stock.package`, and it is AGPL-3.
- No barcode nomenclature rule: the package name is the SSCC itself.
- Net weight in pounds (`3202`) is not printed: the weight is converted to kilograms.
