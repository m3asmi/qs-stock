# QS Lot Recall

Traceability of a lot for a recall: the traceability dossier of a lot assembled on the server
and kept, the lots of a transfer, the lots exposed in a location over a period (put on hold at
once through `qs_lot_hold`), lots with done moves and done moves protected from deletion, the
alert on a risk with its notification, before or without any recall (CM-13, MA-4), and the
recall itself: its lots blocked, returns, destructions at customers, unrecovered quantities,
costs and closing (CM-13, MA-3).

Depends on `qs_lot_hold` only (so on `stock`, `mail` and `product_expiry`): no `mrp`, `sale`
nor `account`. Out of this module: manufacturing orders, work orders and work centres in the
dossier (`qs_lot_recall_mrp`), operations, teams, quality controls and documents (lot 2). The
Moroccan recipient, form and content of a notification (DPCSMQ, ONSSA) belong to `l10n_ma`
(`l10n_ma_qs_product_safety`, `l10n_ma_qs_onssa_recall`): nothing of a country here.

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

## Lots and done moves kept (CM-15, MA-2)

Until the retention engine (`qs_dms_retention`, lot 2) brings dated durations, a validated
record is never deleted, whoever asks, the stock manager, the administrator and the superuser
included: so nothing under the five years of MA-2 is. Archiving stays allowed.

- **Lot.** A lot carrying a done move line is never deleted. Odoo refuses only while a quant
  holds the lot; once a lot received and entirely returned to its supplier has its zero quants
  cleaned (`stock.quant._unlink_zero_quants`), Odoo would delete it and its done lines would
  lose their lot. A lot created by mistake, without a done move, is deleted as before, with its
  dossiers.
- **Done move.** A done move is never deleted. Odoo held it only while it kept a done line or a
  chained move: the move of a done line can be changed, after which the move could be deleted.
  A deletion holding a done move is refused before anything is deleted, the lines of its other
  moves included, and after the user's own rights.
- **Done move line.** Odoo already refuses it.
- **Product.** Odoo deletes a product's moves and move lines with it (`ondelete="cascade"`),
  in the database, past every check above: an input without lot whose quants are back to zero
  and cleaned lost its receipts that way. Here the database refuses to delete a product that
  any move or move line points to, draft or cancelled too (`ondelete="restrict"`): archive it
  instead, as Odoo's message says. A variant dropped by an attribute change is archived.

Manufacturing orders are kept by `qs_lot_recall_mrp`. Modifying a validated record (undoing a
done manufacturing order, writing a done move's state) is not covered here.

## Alert (`qs.lot.recall.alert`, CM-13)

Every recall starts from an alert, one ordered by the authorities included. *Inventory >
Products > Alerts*, or *Raise Alert* in the header of a lot: the company, one or more lots of
that company, the time the risk became known (now by default, never in the future), the author
(always the user who records it) and the description of the risk. Its source is the lot,
external information (where it came from, required), or a document of another module through a
reference whose models come from `_qs_source_models()`, empty here: `qs_quality_helpdesk` and
`qs_quality_nonconformity` add theirs by extending it, without this module depending on them.
The document must be readable by the user (checked with the user's rights at create and
write) and belong to the company of the alert. An alert has at least one lot, also when
created without any.

*Assemble Dossiers* assembles the traceability dossier of each lot of the alert now, with the
rights of the user, in the company of the alert, and links it. The alert then gives the
affected lots, suppliers and customers. The dossiers, the author, the reference, the deputy
flag and the *Notified* flag are written by the server only (checked on the records created
too, so a context `default_*` key changes nothing), and the company of an alert never
changes. *Notified* is set by the sending of a notification only, with the date of the first
sending, and is never reset, the superuser included.

## Notification (`qs.lot.recall.notification`, CM-13, MA-4)

*Notify* on the alert prepares a notification, before or without any recall: nothing in it
needs a recall. Four rubrics: identification of the product or lot, description of the risk,
traceability information (prefilled from the alert and its dossiers: quantities received,
delivered net of returns and in stock, lots consumed and produced, suppliers, customers by
address) and measures taken or planned. Complementary fields are properties whose definition
is a setting of the company. The recipients start from the company's *Default Notification
Recipients*; the channel is email, registered letter, hand delivery, portal or other.

*Send* is refused without a recipient, without one of the four rubrics, by email to a
recipient without email address, or by another channel without its *Proof of Dispatch* (the
registered letter receipt, the hand delivery slip...), which is posted with the printed
notification and frozen with it. By email, only an email that left is a proof: when none
leaves (mail server unreachable, addresses refused), the sending is refused and nothing is
recorded, the notification stays a draft and the alert not notified, so the deputies are
still alerted; when some leave, the notification is sent to the recipients reached (*Mailed
To*), the failure is posted on it, a new draft with the same content is prepared for the
others and the sender gets an activity on the alert to send it. It assembles the
traceability dossier of each lot of the alert again, at that time, and links these
*Dossiers Sent* to the notification: the dossiers built when the notification was prepared
are a preview only; the traceability rubric follows them, and the identification rubric
follows the alert's lots at that time, unless the user rewrote it, in which case his text
leaves. It freezes the proof: the time
the risk became known (from the alert), the time of sending (the server's clock, never
entered), the sender, and a snapshot of the complementary fields (definition and values), so
that a later change of the company's definition leaves the notification and its print as
sent. The printed notification is posted on the record as a note; by email, each recipient
gets an email of its own at its own address (`mail.mail`, sent at once, then deleted: an
outgoing copy would be readable by any administrator of any company, whereas the message and
its attachments stay on the notification), and the proof keeps the recipients mailed and
their addresses. The acknowledgement (date, document) is
added afterwards with *Record Acknowledgement*, once, dated after the sending and not in the
future. A notification is always created as a draft without proof.

A sent notification is evidence: nobody but the superuser modifies or deletes it, the
administrator included; its attachments cannot be changed either (an `ir.access` restriction
opens write and delete on drafts only). Its messages, the one that carried it included, are
neither changed nor deleted by anyone, the superuser included, save the fields mail itself
updates (`message_id`, `notification_ids`, `pinned_at`); they follow the notification only
when the superuser deletes it. A notified alert is never deleted, whoever asks, and the time
its risk became known no longer changes.

The notification prints (*Notification of a Risk*: the four rubrics, the complementary fields,
the recipients, the channel and the proof); alerts and notifications export to a spreadsheet
(Odoo's export, group *Access to export feature*).

Extension points for a localization, without any country value here: `_qs_default_recipients`,
`_qs_prefill_values`, `_qs_check_before_send` and `_qs_check_after_assembly(dossiers, values)`
on the notification. The prefill and the sending compose the rubrics the same way
(`_qs_prepared_rubrics`: the socle texts, then the open recalls' `_qs_notification_values`):
a traceability or identification rubric the user left as prepared is regenerated at the
sending, the open recalls' values included, from the dossiers assembled then.
`_qs_check_after_assembly` is called once per sending, after these dossiers are assembled and
before anything of the sending is written, with the dossiers and the values about to be
written (read-only); a localization raises there to refuse what is really sent, and the whole
sending rolls back, the new dossiers included.

## Recall (`qs.lot.recall`, CM-13, MA-3)

*Open a Recall* in the header of an alert (*Recalls: Manager*) opens a recall from it; the
opening sets everything, a client gives the alert only (`_qs_open_fields`, the superuser
included). Its lots are those of the alert that are neither in a recall of this alert nor in an
open recall of its company; the lots left out are named in the recall's journal, and the opening
is refused when none is left. The server assembles the traceability dossier of each lot now,
writes one line per lot with its dossier, and blocks the lots not blocked yet
(`qs_lot_hold`, reason *Recall … opened.*). *Inventory > Products > Recalls*, or *Recalls* on
the alert.

The lots and their figures at the opening are frozen: a line is created by the opening and
written by the closing only, which records the figures it closes on; nobody, the superuser
included, adds or removes a line or changes anything else on it; the alert, reference, company,
dates and authors of a recall are never written either, the superuser writing its state only,
and alone: a write of the state with any other value is refused before anything is written;
the company, users, lots, dossiers and customers a recall and its records point to cannot be
deleted while they do; and the database holds one open recall per lot and company. A line keeps the date and the
figures of its dossier, whatever happens to the dossier later. Each line gives, for its lot:

- *Distributed*: delivered to customers net of their returns, at the opening (the dossier).
- *Returned*: the done moves of the lot from a customer location into a warehouse of the
  company dated after the dossier, whatever made them (a return of a delivery, a receipt from
  the customer...).
- *Destroyed*: the scrap moves of the recall's destructions. *Record a Destruction*
  (*Recalls: Manager*) destroys a quantity of a lot at a customer the dossier names, with its
  attestation, never more than is left to account for: a native scrap move from the
  customer's location to the company's scrap location, and the destruction that points to it.
  Nobody, the superuser included, records a destruction otherwise, changes or deletes one;
  its attestation is kept in the destruction itself, not as an attachment that could be
  deleted apart.
- *Unrecovered*: the quantities a manager records as not recovered, each with its
  justification.
- *Left to Account For*: distributed less the three, compared at the decimal precision
  *Product Unit*: a gap of one unit of that precision (0.01 by default) is a gap.

Nothing else counts a quantity: the figures are read from the moves and records now, with the
company of the recall, the same for every reader. Limit: within one transaction, the figures
shown can stay those read before a return done in it; the closing reads them again.

*Close the Recall* (*Recalls: Executive*) closes it. The rule sits in `write`, the one point
every change of the state passes, the superuser's included: a recall goes from open to closed
only, once, by *Recalls: Executive* (the superuser aside), and only when each lot has nothing
left to account for, the superuser included. A localization adds its own conditions by
extending `_qs_check_closing`. The figures at the closing are recorded on the lines and posted
to the journal with the date and who closed; a closed recall reads them, whatever moves later,
and no longer changes: its unrecovered quantities, costs and destructions neither, the
superuser included. Each of their changes, each change of its lines, *Record a Destruction*
and the closing check the recall open in the database and update its row before they write
anything (*Record a Destruction* before its scrap move), so a refusal leaves nothing behind,
and a closing and such a change made at the same time never both commit: the later fails and
is retried, then sees the other. A user without the right is refused for it before a closed
recall is refused for its state. A destruction, an unrecovered quantity or a cost never
changes its recall. A recall is never deleted, and an alert with a recall neither.

The costs (transport, storage, analyses, destruction, other) are read by
the recall groups only, never posted to the journal. *Lots at the Same Risk* shows the lots
made from the recalled lots or from the materials they consumed, as the moves the user reads
show them, in the company of the recall only, for the superuser too; to recall them, add them
to the alert and open a recall from it again.

Extension point for a localization: `_qs_notification_values` on the recalls gives the values a
notification prepared from an alert starts with. It is called once, on all the open recalls of
the alert (possibly none), so the localization combines their content; none here. It is asked
again at the sending, when a traceability or identification rubric was left as prepared: that
rubric is regenerated with the open recalls' values, from the dossiers assembled then; a rubric
the user rewrote leaves as written.

## Internal delay and deputies

*Inventory > Configuration > Settings > Traceability > Notification of a Risk*: the internal
delay in hours (0 for none) and the named deputies, users of the group *Recalls:
Notification* and of the company. Every quarter of an hour a scheduled action gives each
deputy a to-do activity on every alert not notified whose delay, counted from the time the risk
became known, is over; once per alert. It never replaces the duty to notify at once.

## Rights

- Inventory users (storekeepers) assemble and read the dossiers of their companies and read the
  exposed lots; a company rule limits dossiers and lines to the user's companies.
- Putting the exposed lots on hold needs *Lots: Hold* (`qs_lot_hold.group_lot_hold`).
- Any inventory user records an alert; only *Recalls: Manager* and *Recalls: Executive* delete
  an alert not notified.
- Three groups, privilege *Lot recall* (supply chain, as `qs_lot_hold`): *Recalls:
  Notification* (the deputy; implies Inventory user), *Recalls: Manager* (implies Notification
  and *Lots: Hold*) and *Recalls: Executive* (implies Notification, not Manager). Notifying,
  reading notifications and recording an acknowledgement need *Recalls: Notification*: a
  storekeeper or a quality controller alone is refused on the server.
- Recalls: inventory users read the recalls of their companies, their lots, destructions and
  unrecovered quantities, not their costs. *Recalls: Manager* opens a recall, records the
  destructions, the unrecovered quantities and the costs; *Recalls: Executive* closes it and
  reads the costs; *Recalls: Notification* (the deputy) reads the costs too. Nobody changes a
  cost or an unrecovered quantity of a closed recall. Every recall model, the *Record a
  Destruction* wizard and its attestation included, is limited to the companies the user works
  in.
- A quality controller (*Lots: Hold*, without inventory rights) has the same rights on recalls,
  directly: records and reads alerts, runs the exposed lots screen, reads the recalls, their
  lots, destructions and unrecovered quantities, not their costs; not the dossiers.
- Alerts and notifications belong to a company and a company rule limits them to the user's
  companies; a user open to two companies cannot put a lot or a document of one in an alert of
  the other.

## License

LGPL-3.
