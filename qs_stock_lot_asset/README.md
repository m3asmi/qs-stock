# QS Stock Lot Asset

Link between the serial number of a machine and its fixed assets (`account_asset_management`,
OCA), for any company that capitalises serial-numbered goods (rental fleet, production
equipment). Decision of Rachid of 14 October 2026: the machine, serial number and asset links
belong to the socle (equipment and serial number: `qs_maintenance_lot_hold`). Depends on
`stock` and `account_asset_management` only; adds no group.

## The link

- `account.asset.qs_lot_id` (*Serial Number*, asset form, list and search): optional, a lot of
  the asset's company or shared by all companies (`check_company`), not copied. Only the lot of
  a product tracked by serial number is accepted, checked on the saved asset whatever wrote it
  and whatever the rights of the user. Several assets may share a serial number (a later
  capitalised overhaul); a leased or non-owned machine has none.
- The linked lot keeps these rules when it is edited, by anyone: a change of its product to one
  not tracked by serial number, or of its company to one an asset does not accept, is refused
  (shared by all companies stays allowed); so is a change of the tracking of a product with a
  linked serial number. Archived assets count.
- Access: accountants (`account.group_account_invoice`, `account.group_account_readonly`) read
  lots, to pick the serial number of an asset without stock rights (`security/ir.access.csv`);
  they create, change and delete none. Lots stay limited to the user's companies.
- `stock.lot.qs_asset_ids` (*Assets*, lot form): the assets of the lot, archived ones included,
  computed with the user's
  rights (record rules and allowed companies: a lot shared by all companies shows only the
  assets of the user's companies; cached per user and allowed companies, dropped from the cache
  when an asset is created, linked, unlinked, archived, moved to another company or deleted),
  and loaded only for accounting users who may read assets
  (`account.group_account_invoice`, `account.group_account_readonly`). A stock user without
  accounting rights opens, creates and moves lots as before.

## Sold serial numbers

`account.asset.qs_lot_sold` (*Serial Number Sold*, not stored, searchable) is true when the last
done move line of the serial number with a positive quantity (rounded to its unit), by date then
id, ends at a location of usage `customer`
(`_qs_sold_location_usages`). A machine at an internal location (a rental-out location
included), in transit, returned by a customer or never received is not sold. The move lines are
read as superuser, so an accountant needs no stock right; only lot ids come out. The search
reads the assets with the user's rights: record rules and companies apply. The value follows
the moves within a transaction: it is dropped from the cache when moves are done
(`stock.move._action_done`), when a done move has its date or destination changed, and when a
done move line is created, deleted, or has its lot, destination, quantity or date changed.

The asset search view has the filter *Serial Number Sold* (sold and not removed): the
accountant's list of assets to dispose of. This module posts nothing: the accountant disposes
of each asset with the existing *Remove* wizard, which records the sale value.

## Tests

`tests/test_lot_asset.py`: both sides show the link, several assets on one serial number, none
on a leased machine, not copied; a lot tracked by lot is refused (also when written by an
accountant), a lot of another company refused, a shared lot accepted; a linked lot cannot move
to a lot-tracked product or to another company (archived asset included), and its product
stays tracked by serial number; sold after a delivery to a
customer, not sold without moves, at an internal or rental-out location, in transit, or after a
return from a customer; the last line is chosen by date, then id; the filter of the search view
returns what the compute says, removed assets left out, and only the assets of the user's
companies; an accountant without stock rights reads, searches, edits and links, finds in the
dropdown only the serial numbers of his companies, and changes or creates no lot; a stock user
without accounting rights opens, edits, creates and moves lots without the assets field; a user
with both rights sees the assets on the lot, only those of his companies on a shared lot.

## License

AGPL-3: it depends, directly or not, on an AGPL-3 OCA module.
