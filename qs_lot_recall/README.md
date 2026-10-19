# QS Lot Recall

Traceability of a lot for a recall, first part: the traceability dossier of a lot assembled on
the server and kept, the lots of a transfer, the lots exposed in a location over a period (put
on hold at once through `qs_lot_hold`), and lots with done moves protected from deletion.

Depends on `qs_lot_hold` only (so on `stock` and `product_expiry`): no `mrp`, `sale` nor
`account`. Out of this version: alert, notification and recall (task `lot-recall-alert`, same
module), manufacturing orders, work orders and work centres in the dossier
(`qs_lot_recall_mrp`), operations, teams, quality controls and documents (lot 2).

## Traceability dossier (`qs.lot.recall.dossier`)

From a lot (*Traceability Dossier* in the header of the lot form), the server assembles the
dossier now and records it: origin lot, date, author, company, the reference and properties of
the lot, the quantity received or produced, delivered net of returns and in stock at the date
of the dossier, and the lines. Lines and figures take the done moves dated up to the date of
the dossier only, and never change afterwards: a move done later, even dated earlier, leaves
the dossier as it is. The *Dossiers* smart button of the lot lists those already assembled;
*Inventory > Products > Traceability Dossiers* lists them all.

- **The lot itself**: one line per transfer of the lot (receipts, internal transfers,
  deliveries, returns), with its quantity, partner (the commercial entity), delivery address
  (when a customer location is on either side) and date.
- **Upstream**: the lots consumed to produce the lot, step by step down to the materials. Each
  consumed lot has a line without transfer, with the quantity consumed and the date of its
  first consumption, and one line per receipt of it from a supplier location, with the
  supplier, the receipt, its date and the quantity received: a lot received from two suppliers
  shows both.
- **Downstream**: the lots produced from the lot, step by step, with the quantity produced and
  the production date.
- **Customers**: for the lot and every lot produced from it, one line per delivery address (the
  partner of the delivery): the customer, the address and the quantity delivered net of
  returns, dated by the last delivery. A return nets against the delivery it returns (Odoo's
  link from the return to the returned move), whatever the partner of its transfer; only a
  return without that link nets against the partner of its transfer, or else the first address
  of the same commercial partner that received the lot. An address only appears once it
  received a delivery.
- **Supplier's data** (ST-2.1.3.b): the dossier and every line keep the reference (`ref`) and
  the properties of their lot (country of origin, production date, any property the product
  defines), as displayed when the dossier was assembled; the PDF prints those.

The links followed are `consume_line_ids` / `produce_line_ids` of the done move lines (stock
fields, filled by `mrp` only): without `mrp` the dossier has receipts, transfers and deliveries
only. The walk reads them level by level, two searches per level whatever the number of lots,
each lot followed once, so that a cycle in the links ends it; from the exposed lots, a lot met
again through an earlier production is followed again from that earlier date.

Everything is read with the rights of the user who assembles, limited to the company of the
dossier (the lot's, or the current company for a lot shared by all companies): a record he
cannot read stays out, and a dossier never mixes two companies. The quantity in stock at the
date of the dossier is computed as Odoo computes a past date (the quants less what entered
after that date plus what left after it); the quantity delivered is the sum of the lot's
customer lines.

Each lot of a dossier opens its own dossier (*Dossier* button of each line). The dossier prints
in one edition (*Print*, report *Traceability Dossier*), every line included; the *Lines* smart
button lists its lines for an export to a spreadsheet (Odoo's export, which needs the native
group *Access to export feature*).

A dossier is evidence (a recall will keep one): only its assembly creates it and its lines,
under a marker on the database cursor, and nobody but the superuser changes or deletes it. Its
lot cannot be deleted once it carries a done move (below); a lot created by mistake, without a
done move, is deleted with the dossiers assembled on it.

## Lots of a transfer

The *Lots* smart button of a transfer lists each lot of its done lines with its quantity in the
transfer; each opens its dossier (ST-2.2.5).

## Exposed lots (CM-14)

*Inventory > Products > Exposed Lots*: from a location and a period, the lots exposed and what
became of them:

- in the location: in the location or one of its children at the start of the period (what
  entered it less what left it before), or moved into, out of or within it during the period;
  with the quantity there at the start plus what entered during the period;
- then, each lot from its own first presence in the location within the period (the start of
  the period for a lot already there, its entry otherwise): moved to another internal
  location, consumed, produced from an exposed lot (step by step, each produced lot from its
  production, these lots being exposed too), delivered with the customer and the quantity net
  of returns. A consumption before the lot entered the location exposes nothing.

*Put All on Hold* (group *Lots: Hold* of `qs_lot_hold`) puts every exposed lot on hold at once,
wherever it is, by a hold decision of `qs_lot_hold` with the reason given and the location and
period added to it; a lot already pending or blocked keeps its state. A business module (cold
chain readings) calls the same method, `stock.location._qs_hold_exposed_lots(date_from,
date_to, reason)`. A storekeeper reads the list but cannot hold.

A search and its results are its author's alone, and only while he works in the company the
search ran in: the location's, or the current one for a location without company (record
rules in `security/ir.access.csv`: Odoo keeps transient records for every user until they are
vacuumed). Searching again, putting all on hold and opening a lot's dossier act in that
company, whatever company the user works in first then; it changes only with the location or
the period, which also drops the results. The location must be readable by the author. The
results are written by the search only, without the caller's `default_*` context keys: any
other creation or change of a line is refused, a line's links showing the names of the records
it points to.

## Lots with done moves (CM-15)

A lot carrying a done move line is never deleted, whoever asks, the stock manager, the
administrator and the superuser included. Odoo refuses only while a quant holds the lot; once a
lot received and entirely returned to its supplier has its zero quants cleaned
(`stock.quant._unlink_zero_quants`), Odoo would delete it and its done lines would lose their
lot. A lot created by mistake, without a done move, is deleted as before, with its dossiers.

## Rights

- Inventory users (storekeepers) assemble and read the dossiers of their companies and read the
  exposed lots; a company rule limits dossiers and lines to the user's companies.
- Putting the exposed lots on hold needs *Lots: Hold* (`qs_lot_hold.group_lot_hold`).

## License

LGPL-3.
