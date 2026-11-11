# QS Stock Inventory Variance

Analysis of the variances of an inventory campaign (OCA `stock_inventory`): each counted line
is kept when it is applied, with its quantities, its counter and its value; a line beyond a
threshold needs a recount and a validator who did not count it; every variance carries a
reason; the variances of a campaign are printed. The same reasons are required on the
transfers of an operation type that moves goods without an origin document. Depends on
`stock_account` and `stock_inventory`. Moroccan accounting and tax effects stay in `l10n_ma`.

## Campaign lines and their counts

A line is a quant of a campaign in progress (`stock.quant.current_inventory_id`, set by the
campaign's *Begin Adjustments*). The count is the native counted quantity
(`inventory_quantity`), entered in the campaign's *Adjustments* list.

A count entered on a quant that no campaign links yet (a product found where none was
expected, created with its count, or a quant that appeared after *Begin Adjustments*) joins
the in-progress campaign of the quant's company whose scope holds it, the scope being OCA's
own selection of a campaign's quants (`stock.inventory._get_quants`). A count that matches no
campaign stays native. Applying a count left unlinked on a quant inside such a scope is
refused: it is counted in its campaign.

- **Counter.** Every write of the counted quantity of a line, and every write marking the line
  counted with the quantity it holds (`inventory_quantity_set`), is a count entry by the user
  who writes it (`env.uid` on the server, whatever the path: the list, *Set*, *Set to 0*, the
  on-hand quantity applied at once, an import, a barcode scan). The native *Assigned To*
  (`user_id`) is not used: OCA fills it with the campaign's responsible and any stock user can
  write it.
- **Threshold.** *Recount Threshold (%)*, per company (*Inventory > Settings*, block *Stock
  Inventory*), 5 by default. A count is beyond it when its variance, in percent of the on-hand
  quantity, is strictly above the threshold; a count on a zero on-hand quantity differs by
  100 %.
- **Recount.** A count entry beyond the threshold marks the line *Recount Required*. The next
  count entry on that line is its recount, by whoever enters it: a new quantity typed in the
  list, or the line's *Confirm Recount* button when the recount finds the counted quantity
  again (the list saves nothing when the value does not change). A count whose on-hand
  quantity moved since, and now lies beyond the threshold, is recounted the same way.
- **Kept until the line is applied.** The mark, the first count and its counter, the recount
  and its user, and every user who entered a count of the line stay until the line is
  applied. Clearing the count (*Clear*) is not a count entry and erases none of them: the next
  count of a marked line is a recount.
- These fields (`qs_counter_id`, `qs_first_count_qty`, `qs_recount_user_id`,
  `qs_count_user_ids`, `qs_recount_required`) are written by the module only, in sudo: a value,
  a `default_` key in the context or any other key given by a caller is refused
  (`AccessError`), except to the superuser. A personal default (`ir.default`) on them or on
  `current_inventory_id` fills no new quant, even under sudo: they start empty.
- **Campaign link.** `current_inventory_id` changes only through the campaign's own actions
  (*Begin Adjustments*, *Set to Done*, *Back to Draft*, the application), recognised by a
  marker on the database cursor, never by a context key: a line cannot leave its campaign to
  be applied outside it. Leaving the progress (*Set to Done*, *Back to Draft* or any write of
  the state) and deleting the campaign are refused while a line of the campaign carries a
  count that is not applied: apply it or clear it first. A campaign with applied variances is
  never deleted.
- **Empty quants.** Odoo's cleanup of empty quants (`_unlink_zero_quants`, run when the
  inventory lists open) keeps a quant linked to a campaign that carries a count or its
  counting history (counted, marked beyond the threshold, or with users who counted), even at
  zero quantity: its counters stay in the campaign rules.
- **Duplicate quants.** Before Odoo merges duplicate quants (an imported count line, two
  concurrent moves), the quant it keeps (the oldest) takes the campaign and its place among
  the campaign's quants, the users who entered counts and the reason of the quants merged
  into it. When a merged-in quant carries a count, the kept quant is counted (Odoo sums the
  counted quantities) and, if it had no count of its own, takes the first count of the
  oldest merged-in quant; when the merge changes its counted quantity, the line needs a new
  recount.

## Application

Every application of a campaign line ends in `stock.quant._apply_inventory`: the line's
*Apply* button, the *Apply* and *Apply All* wizards, the conflict wizard, an on-hand quantity
applied at once, a direct call. The variance is always the counted quantity against the
on-hand quantity at that moment, never Odoo's stored difference, which depends on the count
only and goes stale after a move: before applying, the stored difference is aligned with it
(as the conflict wizard's *Keep Counted Quantity* does), so the checks, the move and the kept
variance agree. *Confirm Recount* shows as soon as a line needs a recount by that variance.
Before anything moves, for each line:

1. it has a count entered in the campaign (lines counted before the module or outside the
   campaign are counted again);
2. a line with a variance has a reason of the campaign's company;
3. a line beyond the threshold (marked, or with the variance applied now) has a recount.

Then, for each campaign: if it has lines beyond the threshold, applied now, still pending
(a cleared count keeps its mark), or already applied (its variances), the user must be a member of **Inventory: Variance
Validation** and must have entered none of their counts (neither count nor recount). Otherwise anyone who may apply the lines
natively applies them. Refusals are `UserError` (lines not ready) and `AccessError` (user).

## Variances kept

At the application each line becomes an **Inventory Variance** (`qs.stock.inventory.variance`):
campaign, product, its category at that time, lot, location, theoretical (on-hand) quantity,
counted quantity, variance and variance in percent, first count, counter, recounter, users who
entered counts, whether the line was beyond the threshold, reason, user who applied it and
date. Its **value** is the value of the inventory move created for the line (`stock.move.value`
of `stock_account`, negative for a loss): at average cost, the quantity times the average cost
of the day. The move is found by a technical link set while the move is created
(`stock.move.qs_inventory_variance_id`). Variances are created only by the application and are
neither modified nor deleted, except by the superuser; a campaign with variances cannot be
deleted.

- On the campaign form: tab *Variances*, kept once the campaign is done.
- *Inventory > Operations > Adjustments > Inventory Variances*: list and pivot by campaign,
  product, category, location, counter, reason.
- *Print > Inventory Variances* on a campaign: the lines with a variance (product, category,
  location, lot, counter and recounter, quantities, variance in percent, value, reason) and the
  total value. The count sheet stays the native one (*Count Sheet*), blind unless the expected
  quantity is switched on.

## Entries and exits without an origin document

*Reason Required* on an operation type: a transfer of that type is validated only with a
reason (*Reason*, on the transfer) from the variance reasons of its company. Checked by the
*Validate* button and again in `stock.move._action_done`, where every validation ends; a move
or a detailed line created done, or put done or moved onto such a transfer outside that
validation, is checked as well (except in sudo, the validation's own path); a validated
transfer keeps its reason. The approval by the warehouse manager stays with OCA
`stock_picking_tier_validation`, outside this module.

## Rights

- **Inventory variances / Validation** (privilege *Inventory variances*, supply chain category;
  implies Inventory User): applies a campaign with lines beyond the threshold it did not
  count. The inventory administrator does not get it by default.
- Variance reasons (*Inventory > Configuration > Stock Variance Reasons*): one list per
  company, read by inventory users, set by inventory administrators. A reason used by a
  variance or a transfer cannot be deleted, only archived. *Justifies Shortage* marks a
  reason backed by a document (a destruction report, for instance); off by default, it changes
  nothing here and is read by country modules.
- Variances: read by inventory users. A company rule limits reasons and variances to the
  user's companies.
- With the manufacturing cost analysis (`qs_mrp_cost_analysis`), the link module
  `qs_stock_inventory_variance_cost`, installed automatically, puts the variance value under
  its cost protection contract: a member of its marker group reads the variances and their
  quantities, not their value, on screen, through the API, the export or the variance report.

## Limits

- Outside the scope of every campaign in progress, adjustments stay native: any inventory user
  applies them.

## License

LGPL-3.
