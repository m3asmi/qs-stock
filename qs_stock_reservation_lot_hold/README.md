# QS Stock Commitments - Lot Hold

A lot reserved by a stock commitment can still be put on hold, blocked or recalled.
Installed by itself with `qs_stock_reservation` and `qs_lot_hold`.

## Why

`qs_lot_hold` deletes the open move lines of a lot it holds, with the user's rights;
`qs_stock_reservation` refuses any change to a reservation of a stock commitment. Without
this module, the quality team could not isolate a committed lot, nor a recall hold it.

## What it does

- A hold or block decision on a lot frees what a committed stock commitment reserved of
  that lot, the way Odoo frees a reservation the stock no longer covers. This holds for a
  user's decision (from the lot, or the "hold all" of a recall) and for the automatic
  ones: customer return, operation type that holds its lots, missing certificates.
- The commitment stays committed and records it: a message names the decision, its reason
  and what each line still holds, and its author gets the "Short of stock" activity.
  Releasing or committing again stays the author's decision.
- The daily removal-date job of `qs_lot_hold` does not free commitments: it leaves a
  committed lot unblocked and reports it in the server log, and still blocks the others.
  It runs as the superuser, past the commitment's guard: without this module it would
  free the commitment without a word.
- The "Committed Stock Availability" view counts what a lot on hold (pending or blocked) has
  on hand and not reserved as held, in its own "Held" column, and leaves it out of the
  available quantity: available = on hand - reserved - held.

No data or access right; one view extension.
