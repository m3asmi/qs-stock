# QS Lot Hold

Hold state of a lot: available, pending or blocked. A pending or blocked lot is neither reserved
nor moved by the ordinary flows, wherever it is; only a dedicated operation and inventory
adjustments move it. Every change of state is a decision, kept with its reason, author and date.

Out of this version: release evidence (quality control), the history report, write-downs, the
link with stock commitments (`qs_stock_reservation`), recalls.

## States and decisions

- `stock.lot.qs_hold_state`: Available, Pending, Blocked; tracked in the chatter. Written only
  by the module's own methods: refused in `create` and `write`, a `default_qs_hold_state` in the
  context included, for everyone but the superuser. A default value (`ir.default`, personal or
  not) is ignored: a lot is born available, then held by its decisions.
- `qs.stock.lot.hold.decision`: lot, state before and after, type (hold, block, release,
  derogation), reason (required), author, date, company (the lot's at the decision, or the
  deciding company for a lot shared by all companies; it does not follow a later change of the
  lot). Neither modified nor deleted,
  nor created by hand, except by the superuser. A lot with decisions cannot be deleted.
- Decisions, from the lot form (reason asked by a wizard):
  - Hold: available to pending; Block: available or pending to blocked;
  - Release or Derogation: pending or blocked to available.

## Rights

- Lot hold / Hold (privilege "Lot hold", « Blocage des lots » in French, supply chain category;
  an internal user, without inventory rights): holds and blocks a lot; moves a held lot to
  quarantine, a sample or a destructive analysis, within internal stock.
- A quality user (Hold or Release without Inventory User) reads lots, quants, moves, transfers
  and decisions, and validates no transfer nor receipt. Their decisions and dedicated operations
  run Odoo's stock writes in sudo, on exactly the records concerned, once their own rights cover
  them (their companies); their dedicated operation moves only a held lot. A user with inventory
  rights keeps them.
- A quality user opens a lot in a form of its own (`stock_lot_view_form_hold_quality`, chosen by
  `stock.lot.get_view` in place of the standard lot form): state, decision buttons, quantities,
  decisions and chatter, without the sales, purchase or repair counts that other modules add to
  the standard form and that read orders outside their rights.
- Upgrade to 20.0.1.3.0: Hold no longer implies Inventory User. A user without a role who had it
  only through Hold or Release gets it directly (`migrations/20.0.1.3.0/pre-migrate.py`); a
  user managed by roles (OCA `base_user_role`) keeps it only if one of their enabled roles (within its dates) gives it, and
  the upgrade log names, in one warning each, those who lose it.
- Lot hold / Release (implies Lot hold / Hold): also releases, grants a derogation, and sends a held lot
  out of internal stock (return to the supplier, destruction, any other non-internal
  destination).
- The inventory administrator gets neither: a storekeeper does not release a lot.
- Inventory users read the decisions; a company rule limits them to the user's companies.

## Automatic decisions (reason written by the module)

- A lot created for a product with *Lot Release Required* (`qs_lot_release_required`, product
  form, Inventory tab) is born pending, by any route: receipt, production, import, entry.
- A line done from a customer location to an internal location blocks its lot (the whole lot).
  Like the hold on done below, the block deletes only the open lines of the companies the
  validating user works in; those of another company (a lot without company) stay, refused by the
  guard.
- An operation type with *Hold Lots on Done* (`stock.picking.type.qs_hold_done_lots`, operation
  type form, beside *Create Backorder*, shown to every inventory administrator) puts back to
  pending the available lot of each of its lines done with a quantity (a return to inspect:
  rental, loan, equipment back from a site), whatever the source location. The flag is read on
  the move's own operation type; the reason names the transfer; the author is the validating
  user, who needs no hold right. The hold comes once the moves are done (after
  `stock.move._action_done`), so the transfer is validated and its done lines are kept; like any
  hold, it deletes the lot's open lines elsewhere, a chained move's included, but only those of
  the companies the validating user works in, with his rights. The open lines of another company
  (a lot without company) stay; the guard refuses them while the lot is held. A done line
  created later on such an operation, or a done line whose lot is changed, holds its lot too; a
  line with no quantity holds nothing. A pending or blocked lot keeps its state; a lot also
  returned from a customer is blocked, not held. Release as for any held lot.
- A daily cron blocks a lot in stock whose removal date (`product_expiry`) has passed, once: a
  lot blocked after its removal date and released since is not blocked again. It blocks lot
  by lot: a lot whose block another module refuses is left alone and logged as a warning,
  the others are blocked.

## Guard on a pending or blocked lot

- Left out of every move's reservation (`stock.quant._get_gather_domain` and `_gather`, while a
  move reserves through `_update_reserved_quantity_vals` or `_get_available_quantity`, chained
  moves included), wherever the lot is; its quants show an available quantity of zero.
- Left out too when a quantity is typed on a move without its lots (a delivery, the components
  of a manufacturing order: `stock.move._set_quantity_done_prepare_vals`): Odoo takes a free lot
  in its place instead of picking the held lot and refusing it afterwards. A held lot chosen by
  hand on a line stays refused.
- Refused on the server, at create, write and validation (`_action_done`): any line not done
  that carries such a lot and leaves a location that does not bypass the reservation (internal,
  transit), whatever the context. Lines leaving a vendor, customer, production or inventory
  location are allowed (receipts, returns, production output), and so is an inventory count
  applied by Odoo (`stock.quant._apply_inventory`, recognised by a marker on the database
  cursor, its `is_inventory` moves toward an inventory location). A move merely flagged
  `is_inventory` by hand is refused.
- Done lines update the quants at once, so the same refusal applies to a line created done and
  to a change of quantity, lot, locations, packages, owner or unit on a done line, before and
  after the change. A change of the locations of a done line is refused too, before the write,
  when its lot (the one it carries or the one written with the change) is pending or blocked and
  its destination, old or new, does not bypass the reservation: Odoo undoes the line at its old
  destination and redoes it at the new one (a receipt redirected to a customer, a customer
  return or a receipt redirected elsewhere in stock).
- Holding or blocking a lot deletes those lines, picked ones included, without reserving again,
  with the user's rights: if another module refuses a deletion, the whole decision fails (a lot
  held by a stock commitment is blocked after the commitment is released). Open deliveries and
  transfers lose their line; open receipt lines are kept (they leave a vendor, customer,
  production or inventory location): they bring the lot into stock, where it arrives held.

## Dedicated operation

From the lot form (*Hold Operation*): quantity, internal source location, purpose and
destination; it creates and validates the move without reservation. Purposes: quarantine (to an
internal location), sample and destructive analysis (any location but a view), return to the
supplier (a vendor location) and destruction (an inventory location, a scrap move). Any
destination that is not internal needs Lot hold / Release, whatever the purpose. The lot is taken
wherever it lies in the source location, in a package or owned by a third party: one line per
quant, the company's unpacked stock first, then the oldest. Each line keeps the quant's package
as its source and its owner, who stays the owner at the destination; the package goes along
(destination package) when the line takes all its content, otherwise the quantity leaves it. The
move is
recognised by its id in a marker on the database cursor, never by a context key nor a writable
field: only its own lines are exempt, and a move chained to it by a push rule neither reserves
nor takes the held lot. The lot keeps its state; the operation is posted in its chatter.

## License

LGPL-3.
