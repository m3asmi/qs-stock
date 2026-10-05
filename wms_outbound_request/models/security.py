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
