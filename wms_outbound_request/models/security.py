# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Private, non-serializable capability for outbound-request mutations.

Même forme que ``wms_reception_listing.models.security`` — un jeton propre
au module plutôt qu'un jeton partagé : une capacité empruntée à un autre
module ferait qu'une faille de l'un ouvrirait l'autre. Un contexte RPC ne
peut pas forger l'identité de cet objet.
"""

SERVER_GUARD = object()
SERVER_GUARD_CONTEXT_KEY = "_wms_outbound_request_server_guard"


def has_server_guard(recordset):
    """An RPC context cannot forge this identity-only server capability."""
    return recordset.env.context.get(SERVER_GUARD_CONTEXT_KEY) is SERVER_GUARD


def with_server_guard(recordset):
    """Return the recordset carrying the server capability."""
    return recordset.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD})


def without_defaults(recordset, field_names):
    """The recordset, without the context defaults of these fields.

    At creation Odoo fills the missing values from the context's
    ``default_<field>`` keys (``_add_missing_default_values``): a caller would
    set a server-owned field without naming it in the values, past the guard
    that reads them. Same shape as ``wms_initial_stock.models.security``.
    """
    keys = {"default_" + name for name in field_names}
    # The dictionary replaces the context, so these keys go: kwargs would keep them.
    # pylint: disable-next=context-overridden
    return recordset.with_context(
        {key: value for key, value in recordset.env.context.items() if key not in keys}
    )
