# QS Stock Commitments - Lot Hold

A lot reserved by a stock commitment can still be put on hold, blocked or recalled.
Installed by itself with `qs_stock_reservation` and `qs_lot_hold`.

## Why

`qs_lot_hold` deletes the open move lines of a lot it holds, with the user's rights;
`qs_stock_reservation` refuses any change to a reservation of a stock commitment. Without
this module, the quality team could not isolate a committed lot, nor a recall hold it.

## What it does

- A hold or block decision on a lot (from the lot, or the "hold all" of a recall) frees
  what a committed stock commitment reserved of that lot, the way Odoo frees a reservation
  the stock no longer covers.
- The commitment stays committed and records it: a message names the decision, its reason
  and what each line still holds, and its author gets the "Short of stock" activity.
  Releasing or committing again stays the author's decision.
- The daily removal-date job of `qs_lot_hold` does not free commitments: it leaves a
  committed lot unblocked and reports it in the server log, and still blocks the others.

No data, view or access right.
