# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo.tools.misc import clean_context


def with_defaults(model, vals, fnames):
    """``vals`` completed with the defaults of those of ``fnames`` it lacks (context
    and personal defaults included), as the creation will fill them."""
    missing = [fname for fname in fnames if fname not in vals]
    return {**model.default_get(missing), **vals} if missing else vals


def next_company_number(env, code, company):
    """Next number of the sequence `code` for `company`, whatever company is active.

    A company numbers with its own sequence, copied on its first number from the
    shared one (no company) and going on from the shared counter, so that the numbers
    the shared sequence already gave the company never come again. Without a company,
    the shared sequence.
    """
    # sudo: whoever numbers a record may not read or create sequences. Without the
    # caller's default_* keys, which would set the copied counters.
    # A dict replaces the context: `**` would keep the keys clean_context removes.
    # pylint: disable-next=context-overridden
    sequences = env["ir.sequence"].sudo().with_context(clean_context(env.context))
    shared = sequences.search([("code", "=", code), ("company_id", "=", False)], limit=1)
    if not company:
        return shared._next() if shared else False
    own_domain = [("code", "=", code), ("company_id", "=", company.id)]
    own = sequences.search(own_domain, limit=1)
    if not own and shared:
        # Write the shared row first: a concurrent first number of the company waits,
        # then fails to serialize and is retried, finding the copy made here.
        env.cr.execute(
            "UPDATE ir_sequence SET write_date = write_date WHERE id = %s", [shared.id]
        )
        own = sequences.search(own_domain, limit=1)
        if not own:
            # The counters as PostgreSQL has them now, not as cached before a shared number.
            shared.invalidate_recordset(["number_next_actual"])
            shared.date_range_ids.invalidate_recordset(["number_next_actual"])
            # number_next_actual, whose inverse sets the counter, else its default 1 would.
            own = shared.copy(
                {
                    "name": f"{shared.name} - {company.name}",
                    "company_id": company.id,
                    "number_next": shared.number_next_actual,
                    "number_next_actual": shared.number_next_actual,
                }
            )
            # The date ranges are not copied with their sequence: their counters go on too.
            for date_range in shared.date_range_ids:
                date_range.copy(
                    {
                        "sequence_id": own.id,
                        "number_next": date_range.number_next_actual,
                        "number_next_actual": date_range.number_next_actual,
                    }
                )
    return own._next() if own else False
