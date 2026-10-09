# QS Stock Commitments

Contract of the stock commitment: a document that commits a product and, optionally, its lots to
an order, a file or a study, weeks before the manufacturing order (or any stock move) that takes it
over on the same lots. This version delivers the models, states and rights; the effective
reservation (`stock.reservation` of OCA `stock_reserve`, lot restriction of `stock_restrict_lot`),
the handover, the alert and the availability views come with the next version.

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

## States

Draft, Committed, Handed Over, Released, Cancelled. Allowed changes: draft to committed or
cancelled; committed to handed over, released or cancelled. Nothing goes back to draft, by button
or by direct write. In this version, releasing and cancelling only change the state, with no
effect on stock.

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

- Stock Commitments (privilege "Stock commitments", supply chain category; implies Inventory
  User): creates, reads and modifies commitments, and commits them.
- Inventory User: reads.
- Inventory Administrator: reads, releases and cancels.
- A company rule limits commitments and their lines to the user's companies.

## License

LGPL-3 (decision of 2026-10-06: LGPL-3 everywhere; the whole runs under AGPL-3 with OCA `stock_reserve`).
module depends on.
