# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).


def next_company_number(env, code, company):
    """Next number of the sequence `code` for `company`, whatever company is active.

    A company numbers with its own sequence, copied on its first number from the
    shared one (no company) and going on from the shared counter, so that the numbers
    the shared sequence already gave the company never come again. Without a company,
    the shared sequence.
    """
    # sudo: whoever numbers a record may not read or create sequences.
    sequences = env["ir.sequence"].sudo()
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
            own = shared.copy(
                {
                    "name": f"{shared.name} - {company.name}",
                    "company_id": company.id,
                    "number_next": shared.number_next_actual,
                }
            )
            # The date ranges are not copied with their sequence: their counters go on too.
            for date_range in shared.date_range_ids:
                date_range.copy(
                    {"sequence_id": own.id, "number_next": date_range.number_next_actual}
                )
    return own._next() if own else False
