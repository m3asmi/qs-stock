# QS Stock Commitments

Contract of the stock commitment: a document that commits a product and, optionally, its lots to
an order, a file or a study, weeks before the manufacturing order (or any stock move) that takes it
over on the same lots. Committing reserves the stock (`stock.reservation` of OCA `stock_reserve`,
lot restriction of `stock_restrict_lot`), releasing and cancelling free it, the alert date asks
for a review without releasing anything, and a view gives the physical, committed, otherwise
reserved and available quantities. The handover to a manufacturing order comes with a separate
module.

## Models

- `qs.stock.commitment`: reference from a sequence (`COMMIT/<year>/…`), company, author, optional
  partner, generic source document (`res_model`, `res_id`) and its displayed reference
  (`origin`), alert date (never releases anything by itself), state and lines. Messages are
  tracked.
- `qs.stock.commitment.line`: storable product, optional lot of that product (without a lot, the
  line commits a quantity), internal stock location (required, never filled
  in for the user), positive quantity and unit, the `stock.reservation` and
  the handover stock move, and a state. Product, lot and location are checked on the server, not
  only by the form's domains. The reservation and the handover move are set only by code running
  as superuser (next versions), and must belong to the line's company.
- The reference and state of a commitment, and the state, reservation and handover move of a line,
  never come from a `default_*` context key or a personal default of the user: a commitment and
  its lines are always created in draft, with a reference from the sequence.

## States

Draft, Committed, Handed Over, Released, Cancelled. Allowed changes: draft to committed or
cancelled; committed to handed over, released or cancelled. Nothing goes back to draft, by button
or by direct write.

## Stock

- Committing, by button or by direct write, creates one `stock.reservation` per line (product,
  quantity, unit, the line's location as source, the line's lot as `restrict_lot_id`) and reserves
  it. Every line must be reserved in full: otherwise the commit fails with a message naming the
  product, the lot, the requested and the available quantity, nothing is reserved and the
  commitment stays a draft. The first committed is the first served: a later move does not get
  the committed quantity. The reservation has no validity date, so the OCA cron never releases it.
- Releasing or cancelling a committed commitment releases its reservations (`release_reserve()`).
  A handed-over commitment is never released. The reservation of a commitment line, and its move,
  change only through the commitment: releasing, reserving, deleting it or changing its quantity,
  product, lot or locations directly is refused, except to the superuser.
- Odoo itself frees part of a commitment's reservation when another operation is validated
  beyond the free stock (a forced quantity) or an inventory count finds less stock
  (`stock.move.line._free_reservation`), then reserves again what it can. A commitment still
  short of its quantity afterwards stays committed, but says so: a message in its chatter
  listing each short line (product, lot, reserved and committed quantities), and one "Commitment
  short of stock" activity for its author (its own type, not scheduled again while one is open).
  The lines show the quantity their reservation holds now ("Reserved", red below the committed
  quantity). Releasing it, or committing again, stays the author's decision.
- When an incoming or internal transfer, an inventory count or a manufacturing order is validated
  later, Odoo reserves the waiting moves again (`stock.move._trigger_assign`), whoever validates
  it: a commitment's reservation is one of them and gets back what it can, never more than its
  committed quantity. Only these paths of Odoo and its freeing pass the guard; the marker that
  lets them through lives on the database cursor, out of reach of a caller's context.
- The alert date defaults, at commit, to today plus the company's delay (Inventory settings,
  "Stock Commitment Alert", 90 days by default). A daily cron gives the author of every committed
  commitment past its alert date one "Commitment to review" activity (its own type, so another
  to-do never hides it), while it stays open; it never releases anything.
- Inventory, Products, "Committed Stock Availability" (`qs.stock.commitment.availability`, SQL
  view): per company, product, lot and internal location, the quantity on hand (quants), the
  quantity reserved by committed commitments, the quantity reserved otherwise, the quantity held
  and the available quantity (on hand minus all reserved and held), in the product's unit. Held
  is zero here: a module that keeps stock from use returns it by `_held_qty_sql()`, as
  `qs_stock_reservation_lot_hold` does for a lot on hold.

The lines follow their commitment: committing, releasing or cancelling it changes every line the
same way, and is refused, with nothing written, when a line cannot make that change (a line
already handed over cannot be released or cancelled). A line's state cannot be written apart from
its commitment's, except the handover of one line, by code running as superuser and only with the stock move that
took it over (`handover_move_id`); the commitment
is handed over, also by such code, once all its lines are.

Once a commitment leaves draft, its lines cannot be added, removed, moved to another commitment,
nor change product, lot, location, quantity or unit: release it and commit again. Its header is
frozen too, for every user but the superuser: only the state (through the changes above), the
alert date and the chatter change. A commitment without lines cannot be committed, by button or by
direct write. Changing the company of a draft commitment is refused when a line's lot or location
belongs to another company. Only a draft or
cancelled commitment can be deleted.

## Rights

- Stock commitments / User (privilege "Stock commitments", supply chain category; implies
  Inventory User): creates, reads and modifies commitments, commits them, deletes a draft or cancelled one,
  and releases or cancels those it is the author of.
- The author is the user who creates the commitment, whatever author is sent, given by a
  `default_user_id` key or a personal default; a duplicate's author is the user who copies it.
  It never changes afterwards, in any state. Only server code running as the superuser names
  another author (the user it acts for).
- Inventory User: reads commitments and the availability view.
- Inventory Administrator: reads, releases and cancels any commitment. Without the Stock
  Commitments privilege, the server refuses any other change he writes on a commitment or a line
  (a draft's quantity, origin or alert date included); the chatter stays open to him.
- A company rule limits commitments, their lines and the availability view to the user's
  companies.

## License

AGPL-3: it depends on the OCA module `stock_reserve`, which is AGPL-3 (licence rule of 2026-10-22).
