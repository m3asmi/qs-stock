# QS Stock Barcodes GS1

Reading of GS1-128 labels in the barcode screens of the OCA module `stock_barcodes` (common
cahier « Achats, stocks et logistique », its row CM-6; Agro `GPA-7.1.1`, lot 2): one scan of a
supplier label fills the product, the lot, the expiry date and the quantity of the reception
line. An ordinary code is read as before.

`stock_barcodes` 20.0 reads each code as one product, lot, location or package and never calls
the barcode nomenclature; Odoo's own GS1 reading app (`stock_barcode`) is Enterprise. This module
links the two: the decomposition is the native one of `barcodes_gs1_nomenclature`, the reading
of each element is the one of `stock_barcodes`. Depends on `stock_barcodes`,
`barcodes_gs1_nomenclature` and `product_expiry` (the expiry date of a lot).

## Settings

- **GS1 nomenclature** on the company (*Inventory > Configuration > Settings*, *Barcode*,
  *Barcode Nomenclature*: *Default GS1 Nomenclature*). Odoo Community shows this company setting
  nowhere (it belongs to the Enterprise barcode app): this module adds it. With another
  nomenclature nothing changes.
- **Create lots if not match** on the barcode option group of the reception (*Inventory >
  Configuration > Barcode Options*): a lot unknown to the company is created from the label, as
  for an ordinary lot scan. Without it, an unknown lot is refused.
- **Expiration date** on the product (*Inventory* tab): the label's expiry date goes to the lot
  only for a product that uses expiration dates.

## Reading

- **Which codes.** A code is a GS1 label when the native GS1 nomenclature decomposes all of it
  into a product (01 or 02), or into two elements or more, one of them a product, a lot (10 or
  21), a quantity (30, 37 or a measure such as 3102) or an expiry date (17). A single element
  other than a product stays an ordinary code: an EAN-13 that starts with 10 is the product it
  names, not a lot. A code with an impossible date (a 13th month, with day 00 or not) also stays
  an ordinary code, which the screen refuses with its message.
- **Screens.** Every barcode screen of `stock_barcodes` reads the labels: reception (the case of
  CM-6), delivery and inventory. Each element goes through the checks of the screen in use (a
  delivery still checks the quantity available). The product and the lot of a label pass the
  options of the screen as a single scan of that field does: a field the screen does not scan,
  or a required field that has a value when the screen ignores filled fields, stops the label
  with the message of `stock_barcodes`. The step of a guided screen is not checked: a label
  fills the fields of several steps at once; its quantity and expiry date come with its
  product.
- **Order.** The elements are read in the order product, lot, quantity, expiry date, whatever
  their order on the label, each as if it had been scanned alone in the screen: same checks,
  same messages, same lot creation. Then the screen confirms as after an ordinary scan, or waits
  for its confirmation when the option group asks for it.
- **Repeated elements.** Two values of one identifier, or two products or two expiry dates,
  that differ stop the read with a message, the screen left in manual entry without a
  quantity: the label is wrong.
- **Product.** Found by its barcode: the GTIN-14 of the label, or the same number without its
  leading zeros (EAN-13, UPC-A, EAN-8).
- **Lot.** Read as a scanned lot. The lot of a product kept without lots is not kept either. Of
  a batch (10) and a serial number (21) on one label, a product tracked by serial number takes
  the serial number, any other product the batch. The label's lot wins: another lot on the
  screen is removed, and the confirmation creates the label's lot or takes the existing one,
  whether the product uses expiration dates or not.
- **Quantity.** Converted from the unit of the label (units, kilograms, litres…) to the unit of
  the product when the two convert (12.50 kg gives 12,500 g). Several quantities on one label
  must be in one unit and agree exactly as written, digits and decimal position, with no
  tolerance and no conversion between them: 1.0000 kg and 1.00 kg agree, 1.0000 kg and
  1.00001 kg differ. Quantities in two units (kilograms and pounds, a count and a weight), a
  quantity that does not convert (a rule without a unit, possible on a rule added by hand,
  converts to nothing), quantities that differ, or a zero quantity (the screen would confirm
  one unit) stop the read with a message; the quantity is entered by hand.
- **Expiry date.** Shown on the screen (*Label Expiry Date*) and given to the lot that the
  confirmation creates, at the start of the label day in the user's timezone; a label day 00
  is the last day of its month (GS1: 260200 is 28 February 2026); the reception
  line shows it. The label never changes an existing lot: one whose expiry date is another day,
  or that has none for a product using expiration dates, stops the read with a message, and
  keeps its date. The date and lot of the label leave the screen with each confirmation, also
  when the option group keeps the screen values for a line still pending, and as soon as the
  product on the screen changes (another scan, a product chosen by hand, at once in the form,
  the Clean product button), with the lot the label put on the screen.
- **Refused label.** A label refused on its product (none found, several, or a gate of the
  screen) changes nothing on the screen: its product, lot and quantity stay, and so do the date
  and lot of the label before, which still guard the confirmation. A label refused after its
  product (lot, quantity or expiry date), or for two values of one element, leaves the screen
  in manual entry and without a quantity, with what the label gave before its refusal:
  stock_barcodes would otherwise confirm one unit. Refused for two values, it leaves the date
  and lot of the label before in place too. A reception or a delivery receives nothing until a
  quantity is typed in; an inventory screen, where zero is a count, records the quantity shown.
- **At confirmation.** Whatever was scanned or chosen after the label, the lot on the screen
  is still the label's own lot when the label named one, whether the product uses expiration
  dates or not. For a product that uses them, the lot the confirmation keeps also expires on
  the label day, however it came: chosen, scanned, or typed by its name and found by
  stock_barcodes. Otherwise the confirmation is refused with a message (scan the right label,
  or clear the screen).
- **Other elements** (package 00, best-before date 15, locations, dates of packing…) are not
  read by this module.

## Limits

- The best-before date (15, « DDM ») is not read: the row CM-6 names the expiry date only.
- The expiry date of a label read before its product is dropped when the product is then
  scanned: scan the product first, or read a label that carries it.
- Repeated values of one element are compared as written on the label: a count of 12 and one
  of 012, or the dates 260200 and 260228, differ, so such a label is refused and its quantity
  entered by hand. A wrong label is never accepted.
- Quantities are compared only in one unit, never converted to each other: a label giving its
  net weight in kilograms and in pounds (4.54 kg and 10.00 lb, or 45,674.9 kg and 100,696 lb)
  is refused, whatever its values, and its quantity entered by hand.
